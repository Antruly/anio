#include <anio/anio.h>

#include "backend.hpp"

#include <atomic>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <utility>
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

static void timer_cleanup_loop(anio_loop_t *loop);

void anio_loop_stop(anio_loop_t *loop) {
  if (!loop) return;
  loop->stopped.store(true);
  if (loop->backend) loop->backend->stop();
}

void anio_loop_destroy(anio_loop_t *loop) {
  if (!loop) return;
  timer_cleanup_loop(loop);
  delete loop;
}

namespace {

// Core-level timer registration: backends own timer memory and produce opaque
// handles; the core keeps the small wrapper needed to route timer_stop() to the
// owning backend, to unwrap user callbacks, and to clean up on loop teardown.
struct TimerEntry {
  anio_loop *loop = nullptr;
  anio::Backend *backend = nullptr;
  anio_timer_cb cb = nullptr;
  void *userdata = nullptr;
  bool repeating = false;
};

std::mutex &timer_mutex() {
  static std::mutex m;
  return m;
}

std::unordered_map<anio_handle_t *, std::shared_ptr<TimerEntry>> &timer_map() {
  static std::unordered_map<anio_handle_t *, std::shared_ptr<TimerEntry>> m;
  return m;
}

void timer_trampoline(anio_handle_t *timer, void *userdata) {
  auto *entry = static_cast<TimerEntry *>(userdata);
  // Copy fields before invoking user code: the callback may call
  // anio_timer_stop(), which erases and releases the registry entry.
  const anio_timer_cb cb = entry->cb;
  void *const ud = entry->userdata;
  const bool repeating = entry->repeating;
  cb(timer, ud);
  if (!repeating) {
    std::shared_ptr<TimerEntry> keep;
    {
      std::lock_guard<std::mutex> lock(timer_mutex());
      auto &m = timer_map();
      auto it = m.find(timer);
      if (it != m.end()) {
        keep = std::move(it->second);
        m.erase(it);
      }
    }
  }
}

}  // namespace

anio_handle_t *anio_timer_start(anio_loop_t *loop, uint64_t timeout_ms,
                                uint64_t repeat_ms, anio_timer_cb cb,
                                void *userdata) {
  if (!loop || !loop->backend || !cb) return nullptr;
  auto entry = std::make_shared<TimerEntry>();
  entry->loop = loop;
  entry->backend = loop->backend.get();
  entry->cb = cb;
  entry->userdata = userdata;
  entry->repeating = repeat_ms > 0;
  anio_handle_t *handle =
      loop->backend->timer_start(timeout_ms, repeat_ms, timer_trampoline, entry.get());
  if (!handle) return nullptr;
  {
    std::lock_guard<std::mutex> lock(timer_mutex());
    timer_map()[handle] = entry;
  }
  return handle;
}

void anio_timer_stop(anio_handle_t *timer) {
  if (!timer) return;
  anio::Backend *backend = nullptr;
  std::shared_ptr<TimerEntry> entry;
  {
    std::lock_guard<std::mutex> lock(timer_mutex());
    auto &m = timer_map();
    auto it = m.find(timer);
    if (it == m.end()) return;
    entry = std::move(it->second);
    backend = entry->backend;
    m.erase(it);
  }
  if (backend) backend->timer_stop(timer);
}

// Erase registry entries owned by a loop being destroyed. Backends clean up
// their own handles in their destructors; this only releases core wrappers.
static void timer_cleanup_loop(anio_loop_t *loop) {
  std::lock_guard<std::mutex> lock(timer_mutex());
  auto &m = timer_map();
  for (auto it = m.begin(); it != m.end();) {
    if (it->second && it->second->loop == loop) {
      it = m.erase(it);
    } else {
      ++it;
    }
  }
}
