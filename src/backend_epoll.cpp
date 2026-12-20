#include "backend.hpp"

#if defined(__linux__)
#include <poll.h>
#include <time.h>

#include <cstdlib>
#include <vector>

namespace anio {
namespace {
// Baseline stub backend: compiles everywhere on Linux, parks the loop instead
// of spinning. The epoll backend lane replaces this file with epoll + timerfd.
class EpollBackend final : public Backend {
 public:
  const char *name() const override { return "epoll"; }
  anio_backend_t kind() const override { return ANIO_BACKEND_EPOLL; }
  int poll(int timeout_ms) override {
    if (timeout_ms > 0) ::poll(nullptr, 0, timeout_ms);
    if (timeout_ms == 0) ::poll(nullptr, 0, 0);
    return 0;
  }
  void stop() override { stopped_ = true; }
  anio_handle_t *timer_start(uint64_t, uint64_t, anio_timer_cb, void *) override { return nullptr; }
  void timer_stop(anio_handle_t *) override {}
  int active_count() const override { return stopped_ ? 0 : 0; }
 private:
  bool stopped_ = false;
};
}  // namespace

std::unique_ptr<Backend> create_epoll_backend() {
  return std::unique_ptr<Backend>(new EpollBackend());
}
}  // namespace anio
#else
namespace anio {
std::unique_ptr<Backend> create_epoll_backend() { return nullptr; }
}  // namespace anio
#endif
