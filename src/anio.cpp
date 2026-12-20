#include <anio/anio.h>

#include "backend.hpp"

#include <atomic>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

struct anio_loop {
  std::unique_ptr<anio::Backend> backend;
  std::atomic<bool> stopped{false};
};

struct anio_handle {
  void *impl = nullptr;
};

const char *anio_version(void) { return "0.1.0"; }

const char *anio_backend_name(anio_backend_t backend) {
  switch (backend) {
    case ANIO_BACKEND_AUTO: return "auto";
    case ANIO_BACKEND_EPOLL: return "epoll";
    case ANIO_BACKEND_IO_URING: return "io_uring";
    case ANIO_BACKEND_KQUEUE: return "kqueue";
    case ANIO_BACKEND_IOCP: return "iocp";
  }
  return "unknown";
}

static std::unique_ptr<anio::Backend> make_backend(anio_backend_t backend,
                                                   anio_backend_t *selected) {
  std::unique_ptr<anio::Backend> b;
  switch (backend) {
    case ANIO_BACKEND_EPOLL: b = anio::create_epoll_backend(); break;
    case ANIO_BACKEND_IO_URING: b = anio::create_io_uring_backend(); break;
    case ANIO_BACKEND_KQUEUE: b = anio::create_kqueue_backend(); break;
    case ANIO_BACKEND_IOCP: b = anio::create_iocp_backend(); break;
    case ANIO_BACKEND_AUTO:
    default: {
#if defined(__linux__)
      b = anio::create_io_uring_backend();
      if (!b) b = anio::create_epoll_backend();
#elif defined(__APPLE__) || defined(__FreeBSD__) || defined(__OpenBSD__) || defined(__NetBSD__)
      b = anio::create_kqueue_backend();
#elif defined(_WIN32)
      b = anio::create_iocp_backend();
#endif
      break;
    }
  }
  if (b && selected) *selected = b->kind();
  return b;
}

anio_loop_t *anio_loop_create(anio_backend_t backend) {
  anio_backend_t selected = backend;
  auto impl = make_backend(backend, &selected);
  if (!impl) return nullptr;
  auto *loop = new (std::nothrow) anio_loop();
  if (!loop) return nullptr;
  loop->backend = std::move(impl);
  loop->stopped.store(false);
  return loop;
}

const char *anio_loop_backend_name(const anio_loop_t *loop) {
  if (!loop || !loop->backend) return "none";
  return loop->backend->name();
}

anio_backend_t anio_loop_backend(const anio_loop_t *loop) {
  if (!loop || !loop->backend) return ANIO_BACKEND_AUTO;
  return loop->backend->kind();
}

int anio_loop_poll(anio_loop_t *loop, int timeout_ms) {
  if (!loop || !loop->backend) return ANIO_ERR_INVALID_ARG;
  return loop->backend->poll(timeout_ms);
}

int anio_loop_run(anio_loop_t *loop) {
  if (!loop || !loop->backend) return ANIO_ERR_INVALID_ARG;
  loop->stopped.store(false);
  while (!loop->stopped.load() && loop->backend->active_count() > 0) {
    int rc = loop->backend->poll(-1);
    if (rc < 0) return rc;
  }
  return ANIO_OK;
}

void anio_loop_stop(anio_loop_t *loop) {
  if (!loop) return;
  loop->stopped.store(true);
  if (loop->backend) loop->backend->stop();
}

void anio_loop_destroy(anio_loop_t *loop) {
  if (!loop) return;
  delete loop;
}

anio_handle_t *anio_timer_start(anio_loop_t *loop, uint64_t timeout_ms,
                                uint64_t repeat_ms, anio_timer_cb cb,
                                void *userdata) {
  if (!loop || !loop->backend || !cb) return nullptr;
  return loop->backend->timer_start(timeout_ms, repeat_ms, cb, userdata);
}

void anio_timer_stop(anio_handle_t *timer) {
  (void)timer;
  // Backends expose timer_stop through the owning loop; see backend docs.
}
