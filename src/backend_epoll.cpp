#include "backend.hpp"

#if defined(__linux__)

#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <time.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <climits>
#include <cstdint>
#include <memory>
#include <new>
#include <unordered_map>
#include <vector>

namespace anio {
namespace {

constexpr uint64_t kNsPerMs = 1000000ULL;

uint64_t monotonic_now_ns() {
  struct timespec ts {};
  if (::clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
  return static_cast<uint64_t>(ts.tv_sec) * 1000000000ULL +
         static_cast<uint64_t>(ts.tv_nsec);
}

uint64_t add_ms_clamped(uint64_t base_ns, uint64_t ms) {
  if (ms > (UINT64_MAX - base_ns) / kNsPerMs) return UINT64_MAX;
  return base_ns + ms * kNsPerMs;
}

uint64_t deadline_after_ms(uint64_t delay_ms) {
  return add_ms_clamped(monotonic_now_ns(), delay_ms);
}

int ms_until(uint64_t now_ns, uint64_t deadline_ns) {
  if (deadline_ns <= now_ns) return 0;
  const uint64_t delta = deadline_ns - now_ns;
  const uint64_t ms = delta / kNsPerMs + (delta % kNsPerMs != 0 ? 1 : 0);
  if (ms > static_cast<uint64_t>(INT_MAX)) return INT_MAX;
  return static_cast<int>(ms);
}

struct Timer {
  anio_timer_cb cb = nullptr;
  void *userdata = nullptr;
  uint64_t deadline_ns = 0;
  uint64_t repeat_ms = 0;
  bool firing = false;
  bool cancelled = false;
};

class EpollBackend final : public Backend {
 public:
  EpollBackend() = default;

  ~EpollBackend() override {
    for (auto &entry : timers_) delete entry.second;
    timers_.clear();
    if (wake_fd_ >= 0) ::close(wake_fd_);
    if (epfd_ >= 0) ::close(epfd_);
  }

  bool init() {
    epfd_ = ::epoll_create1(EPOLL_CLOEXEC);
    if (epfd_ < 0) return false;

    wake_fd_ = ::eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (wake_fd_ < 0) {
      ::close(epfd_);
      epfd_ = -1;
      return false;
    }

    struct epoll_event event {};
    event.events = EPOLLIN;
    event.data.fd = wake_fd_;
    if (::epoll_ctl(epfd_, EPOLL_CTL_ADD, wake_fd_, &event) < 0) {
      ::close(wake_fd_);
      wake_fd_ = -1;
      ::close(epfd_);
      epfd_ = -1;
      return false;
    }
    return true;
  }

  const char *name() const override { return "epoll"; }
  anio_backend_t kind() const override { return ANIO_BACKEND_EPOLL; }

  int poll(int timeout_ms) override {
    if (stopped_.load(std::memory_order_acquire)) return 0;

    const bool has_request_deadline = timeout_ms >= 0;
    uint64_t request_deadline = 0;
    if (has_request_deadline) {
      request_deadline =
          deadline_after_ms(static_cast<uint64_t>(timeout_ms));
    }

    for (;;) {
      uint64_t now = monotonic_now_ns();
      int wait_ms = -1;
      if (has_request_deadline) {
        wait_ms = ms_until(now, request_deadline);
      }

      uint64_t nearest_ns = UINT64_MAX;
      bool has_timer = false;
      for (const auto &entry : timers_) {
        const Timer *timer = entry.second;
        if (!timer->firing && timer->deadline_ns < nearest_ns) {
          nearest_ns = timer->deadline_ns;
          has_timer = true;
        }
      }
      if (has_timer) {
        const int timer_wait = ms_until(now, nearest_ns);
        if (wait_ms < 0 || timer_wait < wait_ms) wait_ms = timer_wait;
      }

      struct epoll_event event {};
      const int n = ::epoll_wait(epfd_, &event, 1, wait_ms);
      if (n < 0) {
        if (errno == EINTR) {
          if (stopped_.load(std::memory_order_acquire)) return 0;
          if (has_request_deadline &&
              monotonic_now_ns() >= request_deadline) {
            break;
          }
          continue;
        }
        return ANIO_ERR;
      }
      if (n > 0 && event.data.fd == wake_fd_ &&
          (event.events & (EPOLLIN | EPOLLERR | EPOLLHUP)) != 0) {
        drain_wakeup();
      }
      break;
    }

    if (stopped_.load(std::memory_order_acquire)) return 0;

    const uint64_t now = monotonic_now_ns();
    due_.clear();
    for (const auto &entry : timers_) {
      Timer *timer = entry.second;
      if (!timer->firing && timer->deadline_ns <= now) {
        due_.push_back(entry.first);
      }
    }

    int fired = 0;
    // Indexed by position rather than an iterator: callbacks may start new
    // timers, which can grow due_ and reallocate its storage.
    const size_t due_count = due_.size();
    for (size_t i = 0; i < due_count; ++i) {
      if (stopped_.load(std::memory_order_acquire)) break;

      anio_handle_t *handle = due_[i];
      auto it = timers_.find(handle);
      if (it == timers_.end()) continue;

      Timer *timer = it->second;
      if (timer->firing) continue;

      anio_timer_cb cb = timer->cb;
      void *userdata = timer->userdata;
      if (timer->repeat_ms == 0) {
        // One-shot timers leave the pending set before their callback runs.
        timers_.erase(it);
        ++fired;
        cb(handle, userdata);
        delete timer;
      } else {
        timer->firing = true;
        ++fired;
        cb(handle, userdata);
        if (timer->cancelled) {
          delete timer;
        } else {
          timer->firing = false;
          timer->deadline_ns = deadline_after_ms(timer->repeat_ms);
        }
      }
    }
    return fired;
  }

  void stop() override {
    if (stopped_.exchange(true, std::memory_order_acq_rel)) return;
    if (wake_fd_ >= 0) {
      const uint64_t one = 1;
      for (;;) {
        const ssize_t written = ::write(wake_fd_, &one, sizeof(one));
        if (written >= 0 || errno != EINTR) break;
      }
    }
  }

  anio_handle_t *timer_start(uint64_t timeout_ms, uint64_t repeat_ms,
                             anio_timer_cb cb, void *userdata) override {
    if (!cb) return nullptr;

    Timer *timer = new (std::nothrow) Timer();
    if (!timer) return nullptr;
    timer->cb = cb;
    timer->userdata = userdata;
    timer->repeat_ms = repeat_ms;
    timer->deadline_ns = deadline_after_ms(timeout_ms);

    anio_handle_t *handle = reinterpret_cast<anio_handle_t *>(timer);
    try {
      timers_.emplace(handle, timer);
      if (timers_.size() > due_.capacity()) {
        size_t capacity = due_.capacity() ? due_.capacity() * 2 : 16;
        if (capacity < timers_.size()) capacity = timers_.size();
        due_.reserve(capacity);
      }
    } catch (...) {
      timers_.erase(handle);
      delete timer;
      return nullptr;
    }
    return handle;
  }

  void timer_stop(anio_handle_t *timer) override {
    if (!timer) return;
    auto it = timers_.find(timer);
    if (it == timers_.end()) return;

    Timer *entry = it->second;
    timers_.erase(it);
    if (entry->firing) {
      // The callback owns the allocation until it returns to poll().
      entry->cancelled = true;
    } else {
      delete entry;
    }
  }

  int active_count() const override {
    const size_t count = timers_.size();
    if (count > static_cast<size_t>(INT_MAX)) return INT_MAX;
    return static_cast<int>(count);
  }

 private:
  void drain_wakeup() {
    uint64_t value = 0;
    for (;;) {
      const ssize_t n = ::read(wake_fd_, &value, sizeof(value));
      if (n == static_cast<ssize_t>(sizeof(value))) continue;
      if (n < 0 && errno == EINTR) continue;
      break;
    }
  }

  int epfd_ = -1;
  int wake_fd_ = -1;
  std::atomic<bool> stopped_{false};
  std::unordered_map<anio_handle_t *, Timer *> timers_;
  std::vector<anio_handle_t *> due_;
};

}  // namespace

std::unique_ptr<Backend> create_epoll_backend() {
  std::unique_ptr<EpollBackend> backend(
      new (std::nothrow) EpollBackend());
  if (!backend) return nullptr;
  if (!backend->init()) return nullptr;
  return backend;
}

}  // namespace anio

#else

namespace anio {
std::unique_ptr<Backend> create_epoll_backend() { return nullptr; }
}  // namespace anio

#endif
