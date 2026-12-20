/* anio — high-performance cross-platform asynchronous I/O for AnLang.
 *
 * Stable C ABI. The library is implemented in C++20 internally and exposes
 * plain C so AnLang's C runtime can link or dlopen it without a C++ boundary.
 */
#ifndef ANIO_ANIO_H
#define ANIO_ANIO_H

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32) && defined(ANIO_BUILDING_SHARED)
#define ANIO_API __declspec(dllexport)
#elif defined(_WIN32) && defined(ANIO_USING_SHARED)
#define ANIO_API __declspec(dllimport)
#else
#define ANIO_API
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define ANIO_VERSION_MAJOR 0
#define ANIO_VERSION_MINOR 1
#define ANIO_VERSION_PATCH 0

typedef struct anio_loop anio_loop_t;
typedef struct anio_handle anio_handle_t;

/* Backend selection. AUTO picks the best backend for the current platform. */
typedef enum anio_backend {
  ANIO_BACKEND_AUTO = 0,
  ANIO_BACKEND_EPOLL = 1,
  ANIO_BACKEND_IO_URING = 2,
  ANIO_BACKEND_KQUEUE = 3,
  ANIO_BACKEND_IOCP = 4
} anio_backend_t;

/* Return codes. Negative values are errors. */
#define ANIO_OK 0
#define ANIO_ERR (-1)
#define ANIO_ERR_UNSUPPORTED (-2)
#define ANIO_ERR_INVALID_ARG (-3)
#define ANIO_ERR_NOMEM (-4)
#define ANIO_ERR_TIMEOUT (-5)

ANIO_API const char *anio_version(void);
ANIO_API const char *anio_backend_name(anio_backend_t backend);

/* Create a loop with the requested backend. Returns NULL on failure. */
ANIO_API anio_loop_t *anio_loop_create(anio_backend_t backend);
/* Actual backend selected for this loop (never NULL for a valid loop). */
ANIO_API const char *anio_loop_backend_name(const anio_loop_t *loop);
ANIO_API anio_backend_t anio_loop_backend(const anio_loop_t *loop);

/* Non-blocking poll: handles timers, completions and ready I/O.
 * timeout_ms: 0 = non-blocking, >0 = wait up to timeout_ms, <0 = wait until work.
 * Returns number of processed events (>=0), or negative anio error. */
ANIO_API int anio_loop_poll(anio_loop_t *loop, int timeout_ms);

/* Run until anio_loop_stop() is called and no active timers/handles remain.
 * Returns ANIO_OK on normal stop. */
ANIO_API int anio_loop_run(anio_loop_t *loop);
ANIO_API void anio_loop_stop(anio_loop_t *loop);

/* Destroy the loop. All handles must be stopped/closed first. */
ANIO_API void anio_loop_destroy(anio_loop_t *loop);

/* Timers (first phase baseline API; implementation lives in each backend). */
typedef void (*anio_timer_cb)(anio_handle_t *timer, void *userdata);
ANIO_API anio_handle_t *anio_timer_start(anio_loop_t *loop, uint64_t timeout_ms,
                                uint64_t repeat_ms, anio_timer_cb cb,
                                void *userdata);
ANIO_API void anio_timer_stop(anio_handle_t *timer);

#ifdef __cplusplus
}
#endif

#endif /* ANIO_ANIO_H */
