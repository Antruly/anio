# Architecture

## Boundary

- **Public:** C ABI in `include/anio/anio.h` (opaque `anio_loop_t` and
  `anio_handle_t`, explicit status codes, fixed-width integers, no C++ types).
- **Internal:** C++20 implementation behind `src/backend.hpp`. No exceptions or
  RTTI cross the C boundary; failures map to explicit error codes/fallbacks.
- **Backends:** one translation unit and one class per platform engine:
  - `src/backend_epoll.cpp` — Linux epoll + timerfd/eventfd
  - `src/backend_uring.cpp` — Linux io_uring (probe + completion engine)
  - `src/backend_kqueue.cpp` — macOS/BSD kqueue
  - `src/backend_iocp.cpp` — Windows IOCP + overlapped WinAPI

`src/backend.hpp` defines the only interface backends implement:

```
class Backend {
  const char *name();
  anio_backend_t kind();
  int poll(int timeout_ms);
  void stop();
  anio_handle_t *timer_start(timeout_ms, repeat_ms, cb, userdata);
  void timer_stop(anio_handle_t *);
  int active_count() const;
};
```

`anio_loop_create(backend)` constructs the requested backend. `AUTO` preference
order is: Linux `io_uring` → `epoll`; macOS/BSD `kqueue`; Windows `IOCP`.
Unavailable backends return `nullptr` so callers can fall back deterministically.

## Loop model

The loop is single-threaded and not internally locked. One thread owns the loop
and all handles created on it. Cross-thread notifications use the backend's
wakeup primitive (`eventfd`, `EVFILT_USER`, `PostQueuedCompletionStatus`).

Backends own their timers so each can use the native mechanism (timerfd,
io_uring timeouts, kqueue EVFILT_TIMER, IOCP timeouts). `anio_loop_run()` drives
`poll()` while timers or handles are active and stops on `anio_loop_stop()`.

## Memory and hot path

Phase 1 favours clarity with pooled allocations for handles and buffers. Phase 2
adds intrusive handles, slab arenas, provided-buffer rings and batched completion
harvesting. Every buffer crossing the C ABI carries its length; no API assumes
NUL-terminated binary data. Inputs are bounded and validated before syscalls.

## Platform notes

- Linux epoll: level-triggered for Phase 1 simplicity, `EPOLLONESHOT` avoided on
  common paths to keep syscalls low; io_uring backend is selected only after a
  successful probe and falls back on any setup failure.
- Windows: overlapped I/O with IOCP; completion key points at the handle state;
  `GetQueuedCompletionStatusEx` batches completions in Phase 2; WSAStartup is
  handled once per process.
- BSD/macOS: kevent changelist submitted in batches; `EVFILT_USER` for wakeup.

## Testing

- `tests/smoke.cpp` — ABI/version/backend selection and loop lifecycle.
- Backend-specific tests live in `tests/*.cpp` and are auto-discovered by CMake.
- Tests must work on all supported platforms; platform-only tests skip cleanly
  when their backend is unavailable.
