#pragma once

#include <anio/anio.h>

#include <cstdint>
#include <memory>

namespace anio {

// Internal backend interface. One implementation per platform async engine.
// All methods run on the loop thread; backends must not allocate a thread per
// operation in the core loop. Each backend owns its timers and wakeup source.
class Backend {
 public:
  virtual ~Backend() = default;
  virtual const char *name() const = 0;
  virtual anio_backend_t kind() const = 0;

  // Non-blocking/blocking poll (same contract as anio_loop_poll).
  virtual int poll(int timeout_ms) = 0;
  virtual void stop() = 0;

  // Timer management; returns opaque handle owned by the backend.
  virtual anio_handle_t *timer_start(uint64_t timeout_ms, uint64_t repeat_ms,
                                     anio_timer_cb cb, void *userdata) = 0;
  virtual void timer_stop(anio_handle_t *timer) = 0;

  // Number of active handles/timers keeping the loop alive.
  virtual int active_count() const = 0;
};

// Factories implemented in one file per backend. Returning nullptr means the
// backend is unavailable at build time or runtime (caller may fall back to AUTO).
std::unique_ptr<Backend> create_epoll_backend();
std::unique_ptr<Backend> create_io_uring_backend();
std::unique_ptr<Backend> create_kqueue_backend();
std::unique_ptr<Backend> create_iocp_backend();

}  // namespace anio
