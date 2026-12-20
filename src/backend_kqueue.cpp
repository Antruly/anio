#include "backend.hpp"

#if defined(__APPLE__) || defined(__FreeBSD__) || defined(__OpenBSD__) || defined(__NetBSD__)

#include <sys/event.h>
#include <sys/time.h>

#include <time.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <cstdint>
#include <limits>
#include <memory>
#include <new>
#include <set>
#include <utility>

// The C ABI exposes anio_handle_t as an opaque type. Each backend materializes
// the small wrapper declared in the core translation unit and stores its own
// state behind impl. Keep this definition identical to the core's layout.
struct anio_handle {
  void *impl = nullptr;
};

namespace anio {
namespace {

constexpr uintptr_t kWakeupIdent = 1;
constexpr uint64_t kMaxWaitMs = uint64_t(1) << 40;

uint64_t monotonic_ms() {
  struct timespec ts;
  if (::clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
  return static_cast<uint64_t>(ts.tv_sec) * uint64_t(1000) +
         static_cast<uint64_t>(ts.tv_nsec) / uint64_t(1000000);
}

uint64_t add_saturated(uint64_t a, uint64_t b) {
  const uint64_t max = std::numeric_limits<uint64_t>::max();
  return b > max - a ? max : a + b;
}

struct KqueueTimer {
  anio_handle handle;
  uint64_t deadline_ms = 0;
  uint64_t repeat_ms = 0;
  uint64_t id = 0;
  anio_timer_cb cb = nullptr;
  void *userdata = nullptr;
  bool active = false;
};

struct TimerKey {
  uint64_t deadline_ms;
  uint64_t id;
  KqueueTimer *timer;
};

struct TimerKeyLess {
  bool operator()(const TimerKey &a, const TimerKey &b) const {
    if (a.deadline_ms != b.deadline_ms) return a.deadline_ms < b.deadline_ms;
    return a.id < b.id;
  }
};

// Timers are kept in a monotonic min-heap ordered by deadline and driven by the
// kevent timeout: poll() waits for the earlier of the caller's timeout and the
// next timer deadline, then dispatches due timers on the loop thread. EVFILT_USER
// ident 1 is the thread-safe wakeup source used by stop().
class KqueueBackend final : public Backend {
 public:
  KqueueBackend() = default;

  ~KqueueBackend() override {
    for (const TimerKey &key : timers_) {
      delete key.timer;
    }
    timers_.clear();
    int fd = kq_fd_.exchange(-1, std::memory_order_acq_rel);
    if (fd >= 0) ::close(fd);
  }

  bool init() {
    int fd = ::kqueue();
    if (fd < 0) return false;
    struct kevent kev;
    EV_SET(&kev, kWakeupIdent, EVFILT_USER, EV_ADD | EV_CLEAR, 0, 0, nullptr);
    int rc;
    do {
      rc = ::kevent(fd, &kev, 1, nullptr, 0, nullptr);
    } while (rc == -1 && errno == EINTR);
    if (rc == -1) {
      ::close(fd);
      return false;
    }
    kq_fd_.store(fd, std::memory_order_release);
    return true;
  }

  const char *name() const override { return "kqueue"; }
  anio_backend_t kind() const override { return ANIO_BACKEND_KQUEUE; }

  int poll(int timeout_ms) override {
    if (stop_requested_.exchange(false, std::memory_order_acq_rel)) {
      return 0;
    }

    const bool has_timeout = timeout_ms > 0;
    const uint64_t poll_deadline =
        has_timeout
            ? add_saturated(monotonic_ms(), static_cast<uint64_t>(timeout_ms))
            : 0;

    int processed = 0;
    for (;;) {
      int fired = fire_due_timers();
      processed += fired;
      if (stop_requested_.exchange(false, std::memory_order_acq_rel)) {
        return 0;
      }
      if (fired > 0) {
        return processed;
      }

      const int fd = kq_fd_.load(std::memory_order_acquire);
      if (fd < 0) return ANIO_ERR;

      struct kevent events[16];
      struct timespec ts;
      const struct timespec *tsp = nullptr;

      if (timeout_ms == 0) {
        ts.tv_sec = 0;
        ts.tv_nsec = 0;
        tsp = &ts;
      } else {
        const uint64_t now = monotonic_ms();
        bool infinite = false;
        uint64_t wait_ms = 0;

        if (has_timeout) {
          if (poll_deadline <= now) break;
          wait_ms = poll_deadline - now;
        } else {
          infinite = true;
        }

        if (!timers_.empty()) {
          const uint64_t next = timers_.begin()->deadline_ms;
          const uint64_t rem_timer = next > now ? next - now : 0;
          if (rem_timer == 0) {
            // A timer became due between the dispatch pass and here.
            continue;
          }
          if (infinite || rem_timer < wait_ms) {
            wait_ms = rem_timer;
            infinite = false;
          }
        }

        if (!infinite) {
          if (wait_ms > kMaxWaitMs) wait_ms = kMaxWaitMs;
          ts.tv_sec = static_cast<time_t>(wait_ms / uint64_t(1000));
          ts.tv_nsec =
              static_cast<long>((wait_ms % uint64_t(1000)) * uint64_t(1000000));
          tsp = &ts;
        }
      }

      int n;
      do {
        n = ::kevent(fd, nullptr, 0, events, 16, tsp);
      } while (n == -1 && errno == EINTR);

      if (n < 0) return ANIO_ERR;

      if (stop_requested_.exchange(false, std::memory_order_acq_rel)) {
        return 0;
      }

      int io_events = 0;
      for (int i = 0; i < n; ++i) {
        if (events[i].filter == EVFILT_USER &&
            static_cast<uintptr_t>(events[i].ident) == kWakeupIdent) {
          continue;
        }
        ++io_events;
      }

      if (io_events > 0) {
        processed += io_events;
        return processed;
      }

      if (n > 0) {
        // Only wakeup notifications were dequeued; keep waiting unless a stop
        // was requested (handled above).
        continue;
      }

      if (timeout_ms == 0) {
        break;
      }
      // kevent timed out: loop to dispatch timers due now or notice that the
      // caller's timeout has elapsed.
    }
    return processed;
  }

  void stop() override {
    stop_requested_.store(true, std::memory_order_release);
    int fd = kq_fd_.load(std::memory_order_acquire);
    if (fd < 0) return;
    struct kevent kev;
    EV_SET(&kev, kWakeupIdent, EVFILT_USER, 0, NOTE_TRIGGER, 0, nullptr);
    int rc;
    do {
      rc = ::kevent(fd, &kev, 1, nullptr, 0, nullptr);
    } while (rc == -1 && errno == EINTR);
  }

  anio_handle_t *timer_start(uint64_t timeout_ms, uint64_t repeat_ms,
                             anio_timer_cb cb, void *userdata) override {
    if (!cb) return nullptr;
    KqueueTimer *t = new (std::nothrow) KqueueTimer();
    if (!t) return nullptr;
    t->handle.impl = t;
    t->deadline_ms = add_saturated(monotonic_ms(), timeout_ms);
    t->repeat_ms = repeat_ms;
    t->id = next_timer_id_++;
    t->cb = cb;
    t->userdata = userdata;
    t->active = true;
    try {
      timers_.insert(TimerKey{t->deadline_ms, t->id, t});
    } catch (...) {
      delete t;
      return nullptr;
    }
    ++active_timers_;
    return &t->handle;
  }

  void timer_stop(anio_handle_t *timer) override {
    if (!timer || !timer->impl) return;
    auto *t = static_cast<KqueueTimer *>(timer->impl);
    if (!t->active) return;
    t->active = false;
    --active_timers_;
    if (t == firing_timer_) {
      // Stopped from its own callback; the dispatch loop deletes it on return.
      return;
    }
    timers_.erase(TimerKey{t->deadline_ms, t->id, nullptr});
    delete t;
  }

  int active_count() const override { return active_timers_; }

 private:
  int fire_due_timers() {
    int fired = 0;
    while (!stop_requested_.load(std::memory_order_acquire)) {
      if (timers_.empty()) break;
      const uint64_t now = monotonic_ms();
      auto it = timers_.begin();
      if (it->deadline_ms > now) break;
      KqueueTimer *t = it->timer;
      timers_.erase(it);
      if (!t->active) {
        delete t;
        continue;
      }
      firing_timer_ = t;
      const anio_timer_cb cb = t->cb;
      void *const userdata = t->userdata;
      anio_handle_t *const handle = &t->handle;
      if (t->repeat_ms == 0) {
        // One-shot timers leave the active set before the callback runs.
        t->active = false;
        --active_timers_;
      }
      cb(handle, userdata);
      firing_timer_ = nullptr;
      if (t->repeat_ms > 0 && t->active) {
        // Repeating timers are rescheduled relative to the end of the callback.
        t->deadline_ms = add_saturated(monotonic_ms(), t->repeat_ms);
        try {
          timers_.insert(TimerKey{t->deadline_ms, t->id, t});
        } catch (...) {
          t->active = false;
          --active_timers_;
          delete t;
        }
      } else {
        delete t;
      }
      ++fired;
    }
    return fired;
  }

  std::atomic<int> kq_fd_{-1};
  std::atomic<bool> stop_requested_{false};
  std::set<TimerKey, TimerKeyLess> timers_;
  KqueueTimer *firing_timer_ = nullptr;
  uint64_t next_timer_id_ = 1;
  int active_timers_ = 0;
};

}  // namespace

std::unique_ptr<Backend> create_kqueue_backend() {
  std::unique_ptr<KqueueBackend> backend(new (std::nothrow) KqueueBackend());
  if (!backend) return nullptr;
  if (!backend->init()) return nullptr;
  return backend;
}

}  // namespace anio

#else

namespace anio {
std::unique_ptr<Backend> create_kqueue_backend() { return nullptr; }
}  // namespace anio

#endif
