#include <anio/anio.h>

#include <cassert>
#include <cstdio>
#include <cstring>

int main() {
  assert(anio_version() != nullptr);
  assert(std::strcmp(anio_version(), "0.1.0") == 0);
  assert(std::strcmp(anio_backend_name(ANIO_BACKEND_EPOLL), "epoll") == 0);
  assert(std::strcmp(anio_backend_name(ANIO_BACKEND_IO_URING), "io_uring") == 0);

  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_EPOLL);
  assert(loop != nullptr);
  assert(anio_loop_backend(loop) == ANIO_BACKEND_EPOLL);
  assert(anio_loop_backend_name(loop) != nullptr);
  int rc = anio_loop_poll(loop, 0);
  assert(rc >= 0);
  anio_loop_stop(loop);
  anio_loop_destroy(loop);

  auto *auto_loop = anio_loop_create(ANIO_BACKEND_AUTO);
  assert(auto_loop != nullptr);
  std::printf("anio smoke ok: backend=%s version=%s\n",
              anio_loop_backend_name(auto_loop), anio_version());
  anio_loop_destroy(auto_loop);
  return 0;
}
