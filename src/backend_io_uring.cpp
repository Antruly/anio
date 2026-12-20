#include "backend.hpp"

#if defined(__linux__)
#include <sys/syscall.h>
#endif

#if defined(__linux__) && defined(__has_include)
#if __has_include(<linux/io_uring.h>)
#define ANIO_HAVE_IO_URING_HEADER 1
#endif
#endif

#if defined(ANIO_HAVE_IO_URING_HEADER) && defined(SYS_io_uring_setup) && \
    defined(SYS_io_uring_enter)

#include <errno.h>
#include <fcntl.h>
#include <linux/io_uring.h>
#include <poll.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <unistd.h>

#include <atomic>
#include <cstdint>
#include <cstring>
#include <new>
#include <vector>

// The public header keeps anio_handle_t opaque; the core defines its layout as
// a single void* slot. Reproduce that identical definition here so the backend
// can allocate timer handles without changing the shared C ABI files.
struct anio_handle {
  void *impl = nullptr;
};

namespace anio {
namespace {

// Raw Linux io_uring backend (no liburing dependency).
//
// Design overview:
//  - The ring is created with the raw io_uring_setup(2) syscall and its SQ/CQ
//    rings and SQE array are mmap()ed using the offsets returned in struct
//    io_uring_params. IORING_FEAT_SINGLE_MMAP is handled by mapping the SQ and
//    CQ rings through one mapping. Submission and waiting use
//    io_uring_enter(2) directly.
//  - Every timer is a kernel IORING_OP_TIMEOUT request (count = 0, relative
//    clock) whose user_data token is the timer handle address. Kernel timeout
//    expiry completes the request with -ETIME.
//  - Cross-thread stop uses an eventfd that is armed in the ring with
//    IORING_OP_POLL_ADD. stop() stores an atomic flag and writes the eventfd;
//    the kernel completion wakes a blocked io_uring_enter(GETEVENTS).
//  - poll(timeout_ms > 0) submits a temporary IORING_OP_TIMEOUT with a
//    distinct user_data tag so that the caller timeout is also implemented by
//    the kernel rather than by a side poll/epoll wait. The temporary timeout
//    CQE is ignored (and its storage freed) when it arrives.
//  - Timer lifetime: each timer owns a pending counter for its in-flight kernel
//    timeout. timer_stop() only marks the timer inactive; the Timer object is
//    kept in the loop's timer list and freed only after its pending CQE has
//    been reaped (or when the loop is destroyed). This avoids use-after-free
//    of both the Timer token and its __kernel_timespec storage without needing
//    async cancellation. Stopped timers are excluded from active_count().
//  - Repeating timers are resubmitted with a fresh relative IORING_OP_TIMEOUT
//    after their callback returns, unless the callback stopped the timer.
//  - All state is per-instance (per loop); the only cross-thread mutable state
//    is the atomic stop flag plus the thread-safe eventfd write.

#if defined(IORING_SETUP_CLOEXEC)
constexpr unsigned kSetupFlags = IORING_SETUP_CLOEXEC;
#else
constexpr unsigned kSetupFlags = 0;
#endif

constexpr unsigned kRingEntries = 1024;
constexpr uint64_t kTokenTempFlag = 1ULL;
constexpr uint64_t kTokenWakeup = 2ULL;

inline uint32_t load_acquire(const uint32_t *p) {
  return __atomic_load_n(p, __ATOMIC_ACQUIRE);
}

inline void store_release(uint32_t *p, uint32_t v) {
  __atomic_store_n(p, v, __ATOMIC_RELEASE);
}

void to_timespec(uint64_t ms, __kernel_timespec *ts) {
  ts->tv_sec = static_cast<__s64>(ms / 1000ULL);
  ts->tv_nsec = static_cast<__s64>((ms % 1000ULL) * 1000000ULL);
}

struct io_uring_sqe make_timeout_sqe(__kernel_timespec *ts, uint64_t token) {
  struct io_uring_sqe sqe;
  std::memset(&sqe, 0, sizeof(sqe));
  sqe.opcode = IORING_OP_TIMEOUT;
  sqe.fd = -1;
  sqe.addr = reinterpret_cast<uint64_t>(ts);
  sqe.len = 1;
  sqe.off = 0;  // count = 0: pure timeout timer, completes with -ETIME.
  sqe.timeout_flags = 0;
  sqe.user_data = token;
  return sqe;
}

class IoUringBackend final : public Backend {
 public:
  IoUringBackend() = default;
  IoUringBackend(const IoUringBackend &) = delete;
  IoUringBackend &operator=(const IoUringBackend &) = delete;

  ~IoUringBackend() override {
    if (ring_fd_ >= 0) {
      // Drop pending kernel requests before releasing user-side storage.
      // The kernel copies timeout timespecs at issue time, but closing the
      // ring and unmapping first is the conventional safe teardown order.
      munmap_all();
      ::close(ring_fd_);
      ring_fd_ = -1;
    } else {
      munmap_all();
    }
    if (wake_fd_ >= 0) {
      ::close(wake_fd_);
      wake_fd_ = -1;
    }
    for (Timer *t : timers_) delete t;
    timers_.clear();
    for (TempOp *t : temps_) delete t;
    temps_.clear();
  }

  bool init() {
    struct io_uring_params params;
    std::memset(&params, 0, sizeof(params));
    params.flags = kSetupFlags;

    long fd = ::syscall(SYS_io_uring_setup, kRingEntries, &params);
    if (fd < 0) return false;
    ring_fd_ = static_cast<int>(fd);

    const bool single_mmap = (params.features & IORING_FEAT_SINGLE_MMAP) != 0;
    size_t sq_sz = params.sq_off.array +
                   static_cast<size_t>(params.sq_entries) * sizeof(uint32_t);
    size_t cq_sz = params.cq_off.cqes +
                   static_cast<size_t>(params.cq_entries) *
                       sizeof(struct io_uring_cqe);
    if (single_mmap) {
      if (cq_sz > sq_sz) sq_sz = cq_sz;
      cq_sz = sq_sz;
    }

    const long page_size = ::sysconf(_SC_PAGESIZE);
    const size_t page = page_size > 0 ? static_cast<size_t>(page_size) : 4096;
    auto round_up = [page](size_t n) { return (n + page - 1) & ~(page - 1); };
    sq_sz = round_up(sq_sz);
    cq_sz = round_up(cq_sz);

    int mmap_flags = MAP_SHARED;
#if defined(MAP_POPULATE)
    mmap_flags |= MAP_POPULATE;
#endif
    void *sq = ::mmap(nullptr, sq_sz, PROT_READ | PROT_WRITE, mmap_flags,
                      ring_fd_, IORING_OFF_SQ_RING);
    if (sq == MAP_FAILED) return false;
    sq_ring_raw_ = sq;
    sq_ring_sz_ = sq_sz;

    if (single_mmap) {
      cq_ring_raw_ = sq_ring_raw_;
      cq_ring_sz_ = 0;
    } else {
      void *cq = ::mmap(nullptr, cq_sz, PROT_READ | PROT_WRITE, mmap_flags,
                        ring_fd_, IORING_OFF_CQ_RING);
      if (cq == MAP_FAILED) return false;
      cq_ring_raw_ = cq;
      cq_ring_sz_ = cq_sz;
    }

    const size_t sqes_sz =
        round_up(static_cast<size_t>(params.sq_entries) *
                 sizeof(struct io_uring_sqe));
    void *sqes = ::mmap(nullptr, sqes_sz, PROT_READ | PROT_WRITE, mmap_flags,
                        ring_fd_, IORING_OFF_SQES);
    if (sqes == MAP_FAILED) return false;
    sqes_raw_ = sqes;
    sqes_sz_ = sqes_sz;
    sqes_ = static_cast<struct io_uring_sqe *>(sqes);

    char *sq_base = static_cast<char *>(sq_ring_raw_);
    char *cq_base = static_cast<char *>(cq_ring_raw_);
    sq_head_ = reinterpret_cast<uint32_t *>(sq_base + params.sq_off.head);
    sq_tail_shared_ =
        reinterpret_cast<uint32_t *>(sq_base + params.sq_off.tail);
    sq_flags_ = reinterpret_cast<uint32_t *>(sq_base + params.sq_off.flags);
    sq_array_ = reinterpret_cast<uint32_t *>(sq_base + params.sq_off.array);
    sq_mask_ = *reinterpret_cast<uint32_t *>(sq_base +
                                             params.sq_off.ring_mask);
    sq_entries_ = *reinterpret_cast<uint32_t *>(
        sq_base + params.sq_off.ring_entries);

    cq_head_ = reinterpret_cast<uint32_t *>(cq_base + params.cq_off.head);
    cq_tail_shared_ =
        reinterpret_cast<uint32_t *>(cq_base + params.cq_off.tail);
    cq_mask_ = *reinterpret_cast<uint32_t *>(cq_base +
                                             params.cq_off.ring_mask);
    cq_entries_ = *reinterpret_cast<uint32_t *>(
        cq_base + params.cq_off.ring_entries);
    cqes_ = reinterpret_cast<struct io_uring_cqe *>(cq_base + params.cq_off.cqes);

    sq_tail_local_ = load_acquire(sq_tail_shared_);
    cq_head_local_ = load_acquire(cq_head_);

    if (sq_entries_ == 0 || cq_entries_ == 0) return false;
    if (params.sq_entries != params.cq_entries) {
      // Rings may be rounded differently; the masks above are authoritative.
    }

    wake_fd_ = ::eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (wake_fd_ < 0) return false;

    if (!arm_wakeup()) return false;
    initialized_ = true;
    return true;
  }

  const char *name() const override { return "io_uring"; }
  anio_backend_t kind() const override { return ANIO_BACKEND_IO_URING; }

  int poll(int timeout_ms) override {
    if (!initialized_) return ANIO_ERR;
    events_ = 0;

    int reaped = reap_completions();
    if (reaped < 0) {
      reap_dead_timers();
      return ANIO_ERR;
    }
    bool handled_any = reaped > 0;

    if (stop_requested_.exchange(false, std::memory_order_acq_rel)) {
      drain_wakeup_fd();
      flush_submit();
      reap_dead_timers();
      return fatal_ ? ANIO_ERR : events_;
    }

    if (timeout_ms == 0) {
      if (!flush_submit()) {
        reap_dead_timers();
        return ANIO_ERR;
      }
      int r2 = reap_completions();
      if (r2 < 0) {
        reap_dead_timers();
        return ANIO_ERR;
      }
      flush_submit();
      reap_dead_timers();
      return fatal_ ? ANIO_ERR : events_;
    }

    if (handled_any) {
      flush_submit();
      reap_dead_timers();
      return fatal_ ? ANIO_ERR : events_;
    }

    if (!wakeup_armed_ && !arm_wakeup()) {
      reap_dead_timers();
      return ANIO_ERR;
    }

    if (timeout_ms > 0) {
      TempOp *temp = new (std::nothrow) TempOp();
      if (!temp) {
        reap_dead_timers();
        return ANIO_ERR;
      }
      to_timespec(static_cast<uint64_t>(timeout_ms), &temp->ts);
      struct io_uring_sqe sqe =
          make_timeout_sqe(&temp->ts, temp_token(temp));
      try {
        temps_.push_back(temp);
      } catch (...) {
        delete temp;
        reap_dead_timers();
        return ANIO_ERR;
      }
      if (!push_sqe(sqe)) {
        temps_.pop_back();
        delete temp;
        reap_dead_timers();
        return ANIO_ERR;
      }
    }

    for (;;) {
      if (enter(1) < 0) {
        reap_dead_timers();
        return ANIO_ERR;
      }
      int r = reap_completions();
      if (r < 0) {
        reap_dead_timers();
        return ANIO_ERR;
      }
      if (r > 0) break;
      if (stop_requested_.exchange(false, std::memory_order_acq_rel)) {
        drain_wakeup_fd();
        break;
      }
    }

    flush_submit();
    reap_dead_timers();
    return fatal_ ? ANIO_ERR : events_;
  }

  void stop() override {
    stop_requested_.store(true, std::memory_order_release);
    if (wake_fd_ >= 0) {
      uint64_t one = 1;
      ssize_t rc;
      do {
        rc = ::write(wake_fd_, &one, sizeof(one));
      } while (rc < 0 && errno == EINTR);
    }
  }

  anio_handle_t *timer_start(uint64_t timeout_ms, uint64_t repeat_ms,
                             anio_timer_cb cb, void *userdata) override {
    if (!initialized_ || !cb) return nullptr;
    Timer *t = new (std::nothrow) Timer();
    if (!t) return nullptr;
    t->handle.impl = t;
    t->cb = cb;
    t->userdata = userdata;
    t->repeat_ms = repeat_ms;
    t->pending = 0;
    t->active = true;
    t->in_callback = false;
    try {
      timers_.push_back(t);
    } catch (...) {
      delete t;
      return nullptr;
    }
    if (!schedule_timer(t, timeout_ms)) {
      erase_timer(t);
      delete t;
      return nullptr;
    }
    return &t->handle;
  }

  void timer_stop(anio_handle_t *handle) override {
    if (!handle) return;
    Timer *found = nullptr;
    for (Timer *t : timers_) {
      if (&t->handle == handle) {
        found = t;
        break;
      }
    }
    if (found) {
      found->active = false;
      reap_dead_timers();
    }
  }

  int active_count() const override {
    int count = 0;
    for (Timer *t : timers_) {
      if (t->active) ++count;
    }
    return count;
  }

 private:
  struct Timer {
    anio_handle_t handle;
    __kernel_timespec ts;
    anio_timer_cb cb = nullptr;
    void *userdata = nullptr;
    uint64_t repeat_ms = 0;
    int pending = 0;
    bool active = true;
    bool in_callback = false;
  };

  struct TempOp {
    __kernel_timespec ts;
  };

  static uint64_t timer_token(Timer *t) {
    return static_cast<uint64_t>(reinterpret_cast<uintptr_t>(&t->handle));
  }

  static uint64_t temp_token(TempOp *t) {
    return static_cast<uint64_t>(reinterpret_cast<uintptr_t>(t)) |
           kTokenTempFlag;
  }

  void munmap_all() {
    if (sqes_raw_ && sqes_sz_ > 0) {
      ::munmap(sqes_raw_, sqes_sz_);
    }
    sqes_raw_ = nullptr;
    sqes_ = nullptr;
    sqes_sz_ = 0;

    if (cq_ring_raw_ && cq_ring_raw_ != sq_ring_raw_ && cq_ring_sz_ > 0) {
      ::munmap(cq_ring_raw_, cq_ring_sz_);
    }
    cq_ring_raw_ = nullptr;
    cq_ring_sz_ = 0;

    if (sq_ring_raw_ && sq_ring_sz_ > 0) {
      ::munmap(sq_ring_raw_, sq_ring_sz_);
    }
    sq_ring_raw_ = nullptr;
    sq_ring_sz_ = 0;

    sq_head_ = nullptr;
    sq_tail_shared_ = nullptr;
    sq_flags_ = nullptr;
    sq_array_ = nullptr;
    cq_head_ = nullptr;
    cq_tail_shared_ = nullptr;
    cqes_ = nullptr;
  }

  bool arm_wakeup() {
    struct io_uring_sqe sqe;
    std::memset(&sqe, 0, sizeof(sqe));
    sqe.opcode = IORING_OP_POLL_ADD;
    sqe.fd = wake_fd_;
    sqe.poll32_events = POLLIN;
    sqe.user_data = kTokenWakeup;
    if (!push_sqe(sqe)) return false;
    wakeup_armed_ = true;
    return true;
  }

  void drain_wakeup_fd() {
    if (wake_fd_ < 0) return;
    uint64_t value = 0;
    for (;;) {
      ssize_t rc = ::read(wake_fd_, &value, sizeof(value));
      if (rc == static_cast<ssize_t>(sizeof(value))) continue;
      if (rc < 0 && errno == EINTR) continue;
      break;
    }
  }

  bool push_sqe(struct io_uring_sqe sqe) {
    if (ring_fd_ < 0) return false;
    for (;;) {
      uint32_t head = load_acquire(sq_head_);
      uint32_t tail = sq_tail_local_;
      if (tail - head >= sq_entries_) {
        if (enter(0) < 0) return false;
        head = load_acquire(sq_head_);
        if (tail - head >= sq_entries_) return false;
      }
      uint32_t index = tail & sq_mask_;
      sqes_[index] = sqe;
      sq_array_[index] = index;
      sq_tail_local_ = tail + 1;
      store_release(sq_tail_shared_, sq_tail_local_);
      return true;
    }
  }

  int enter(unsigned min_complete) {
    for (;;) {
      uint32_t head = load_acquire(sq_head_);
      unsigned to_submit = sq_tail_local_ - head;
      unsigned flags = 0;
      if (min_complete > 0) flags |= IORING_ENTER_GETEVENTS;
      if (load_acquire(sq_flags_) & IORING_SQ_NEED_WAKEUP) {
        flags |= IORING_ENTER_SQ_WAKEUP;
      }
      if (to_submit == 0 && min_complete == 0) return 0;
      long rc = ::syscall(SYS_io_uring_enter, ring_fd_, to_submit,
                          min_complete, flags, nullptr, static_cast<size_t>(0));
      if (rc < 0) {
        if (errno == EINTR) continue;
        return -1;
      }
      return 0;
    }
  }

  bool flush_submit() { return enter(0) >= 0; }

  bool schedule_timer(Timer *t, uint64_t delay_ms) {
    to_timespec(delay_ms, &t->ts);
    struct io_uring_sqe sqe = make_timeout_sqe(&t->ts, timer_token(t));
    if (!push_sqe(sqe)) return false;
    t->pending++;
    return true;
  }

  int reap_completions() {
    int total = 0;
    for (;;) {
      uint32_t tail = load_acquire(cq_tail_shared_);
      uint32_t head = cq_head_local_;
      if (head == tail) break;
      struct io_uring_cqe cqe = cqes_[head & cq_mask_];
      head++;
      cq_head_local_ = head;
      store_release(cq_head_, head);
      ++total;
      dispatch(cqe);
    }
    return total;
  }

  void dispatch(const struct io_uring_cqe &cqe) {
    uint64_t token = cqe.user_data;
    if (token == kTokenWakeup) {
      handle_wakeup();
      return;
    }
    if ((token & kTokenTempFlag) != 0) {
      handle_temp_token(token);
      return;
    }
    if ((token & 3ULL) != 0) return;
    handle_timer(token, cqe.res);
  }

  void handle_wakeup() {
    wakeup_armed_ = false;
    drain_wakeup_fd();
    stop_requested_.exchange(false, std::memory_order_acq_rel);
    if (!arm_wakeup()) fatal_ = true;
    ++events_;
  }

  void handle_temp_token(uint64_t token) {
    TempOp *target = reinterpret_cast<TempOp *>(
        static_cast<uintptr_t>(token & ~kTokenTempFlag));
    for (auto it = temps_.begin(); it != temps_.end(); ++it) {
      if (*it == target) {
        temps_.erase(it);
        delete target;
        return;
      }
    }
  }

  void handle_timer(uint64_t token, int32_t res) {
    Timer *t = nullptr;
    for (Timer *candidate : timers_) {
      if (timer_token(candidate) == token) {
        t = candidate;
        break;
      }
    }
    if (!t) return;
    if (t->pending > 0) --t->pending;
    if (!t->active) return;

    if (res != -ETIME && res != 0) {
      // Unexpected failure or cancellation: retire the timer without
      // invoking its callback so it cannot keep the loop alive forever.
      t->active = false;
      return;
    }

    const bool repeating = t->repeat_ms != 0;
    if (!repeating) t->active = false;

    t->in_callback = true;
    t->cb(&t->handle, t->userdata);
    t->in_callback = false;

    if (repeating && t->active) {
      if (!schedule_timer(t, t->repeat_ms)) {
        t->active = false;
          fatal_ = true;
      }
    }
    ++events_;
  }

  void reap_dead_timers() {
    for (auto it = timers_.begin(); it != timers_.end();) {
      Timer *t = *it;
      if (!t->active && t->pending == 0 && !t->in_callback) {
        it = timers_.erase(it);
        delete t;
      } else {
        ++it;
      }
    }
  }

  void erase_timer(Timer *t) {
    for (auto it = timers_.begin(); it != timers_.end(); ++it) {
      if (*it == t) {
        timers_.erase(it);
        return;
      }
    }
  }

  int ring_fd_ = -1;
  int wake_fd_ = -1;
  bool initialized_ = false;
  bool fatal_ = false;
  bool wakeup_armed_ = false;
  int events_ = 0;

  void *sq_ring_raw_ = nullptr;
  size_t sq_ring_sz_ = 0;
  void *cq_ring_raw_ = nullptr;
  size_t cq_ring_sz_ = 0;
  void *sqes_raw_ = nullptr;
  size_t sqes_sz_ = 0;

  struct io_uring_sqe *sqes_ = nullptr;
  uint32_t *sq_head_ = nullptr;
  uint32_t *sq_tail_shared_ = nullptr;
  uint32_t *sq_flags_ = nullptr;
  uint32_t *sq_array_ = nullptr;
  uint32_t sq_mask_ = 0;
  uint32_t sq_entries_ = 0;
  uint32_t sq_tail_local_ = 0;

  uint32_t *cq_head_ = nullptr;
  uint32_t *cq_tail_shared_ = nullptr;
  uint32_t cq_mask_ = 0;
  uint32_t cq_entries_ = 0;
  uint32_t cq_head_local_ = 0;
  struct io_uring_cqe *cqes_ = nullptr;

  std::atomic<bool> stop_requested_{false};
  std::vector<Timer *> timers_;
  std::vector<TempOp *> temps_;
};

}  // namespace

std::unique_ptr<Backend> create_io_uring_backend() {
  std::unique_ptr<IoUringBackend> backend(new (std::nothrow) IoUringBackend());
  if (!backend) return nullptr;
  if (!backend->init()) return nullptr;
  return std::unique_ptr<Backend>(backend.release());
}

}  // namespace anio

#else

namespace anio {
std::unique_ptr<Backend> create_io_uring_backend() { return nullptr; }
}  // namespace anio

#endif
