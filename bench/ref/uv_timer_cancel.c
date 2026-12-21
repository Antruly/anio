/* libuv timer cancellation reference driver.
 *
 * Usage: uv_timer_cancel [--timers N]
 *
 * Schedules N one-shot timers one hour in the future, cancels every timer in
 * creation order while recording per-cancel latency, and verifies that no
 * timer fires. Output contract matches bench/anl/anio_timer_cancel_bench.anl:
 *
 *   BENCH_RESULT cancelled=... timers=... elapsed_ns=... schedule_ns=...
 *                drain_ns=... p50_ns=... p99_ns=... max_ns=... fired=0
 */
#define _POSIX_C_SOURCE 200809L

#include <uv.h>

#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct {
  uv_timer_t handle;
  size_t index;
} timer_ctx_t;

static uint64_t g_fired = 0;

static uint64_t monotonic_ns(void) {
  struct timespec ts;
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
    perror("clock_gettime");
    exit(1);
  }
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void on_timer(uv_timer_t *handle) {
  (void)handle;
  g_fired++;
}

static int cmp_u64(const void *a, const void *b) {
  uint64_t va = *(const uint64_t *)a;
  uint64_t vb = *(const uint64_t *)b;
  return (va > vb) - (va < vb);
}

static uint64_t percentile(const uint64_t *sorted, size_t n, uint64_t pct) {
  if (n == 0)
    return 0;
  size_t rank = (size_t)(((uint64_t)n * pct + 99) / 100);
  if (rank == 0)
    rank = 1;
  if (rank > n)
    rank = n;
  return sorted[rank - 1];
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  char *end = NULL;
  if (text == NULL || *text == '\0' || *text == '-') {
    fprintf(stderr, "uv_timer_cancel: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_timer_cancel: invalid value for %s: %s\n", name, text);
    exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t timers = 10000;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--timers") == 0 && i + 1 < argc) {
      timers = parse_u64_arg(argv[++i], "--timers");
    } else {
      fprintf(stderr, "uv_timer_cancel: unknown argument: %s\n", argv[i]);
      fprintf(stderr, "usage: %s [--timers N]\n", argv[0]);
      return 2;
    }
  }
  if (timers == 0) {
    fprintf(stderr, "uv_timer_cancel: --timers must be > 0\n");
    return 2;
  }

  uv_loop_t loop;
  int rc = uv_loop_init(&loop);
  if (rc < 0) {
    fprintf(stderr, "uv_timer_cancel: uv_loop_init: %s\n", uv_strerror(rc));
    return 1;
  }

  timer_ctx_t *ctxs = (timer_ctx_t *)calloc((size_t)timers, sizeof(*ctxs));
  uint64_t *latencies = (uint64_t *)calloc((size_t)timers, sizeof(uint64_t));
  if (ctxs == NULL || latencies == NULL) {
    fprintf(stderr, "uv_timer_cancel: out of memory\n");
    return 1;
  }

  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < timers; i++) {
    timer_ctx_t *ctx = &ctxs[i];
    ctx->index = (size_t)i;
    rc = uv_timer_init(&loop, &ctx->handle);
    if (rc < 0) {
      fprintf(stderr, "uv_timer_cancel: uv_timer_init: %s\n", uv_strerror(rc));
      return 1;
    }
    rc = uv_timer_start(&ctx->handle, on_timer, 3600000ull, 0);
    if (rc < 0) {
      fprintf(stderr, "uv_timer_cancel: uv_timer_start: %s\n",
              uv_strerror(rc));
      return 1;
    }
  }
  uint64_t schedule_end_ns = monotonic_ns();

  uint64_t cancelled = 0;
  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < timers; i++) {
    uint64_t t0 = monotonic_ns();
    rc = uv_timer_stop(&ctxs[i].handle);
    uint64_t t1 = monotonic_ns();
    if (rc != 0) {
      fprintf(stderr, "uv_timer_cancel: uv_timer_stop: %s\n", uv_strerror(rc));
      return 1;
    }
    uint64_t lat = t1 > t0 ? t1 - t0 : 0;
    latencies[i] = lat;
    if (lat > max_latency)
      max_latency = lat;
    cancelled++;
  }
  uint64_t cancel_end_ns = monotonic_ns();

  /* Drain any ready callbacks (none expected after uv_timer_stop). */
  uv_run(&loop, UV_RUN_NOWAIT);
  uint64_t drain_end_ns = monotonic_ns();
  if (g_fired != 0) {
    fprintf(stderr, "uv_timer_cancel: %" PRIu64 " timer(s) fired after cancel\n",
            g_fired);
    return 1;
  }

  qsort(latencies, (size_t)timers, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(latencies, (size_t)timers, 50);
  uint64_t p99 = percentile(latencies, (size_t)timers, 99);

  uint64_t elapsed_ns = cancel_end_ns - start_ns;
  uint64_t schedule_ns = schedule_end_ns - start_ns;
  uint64_t drain_ns = drain_end_ns - cancel_end_ns;
  printf("BENCH_RESULT cancelled=%" PRIu64 " timers=%" PRIu64
         " elapsed_ns=%" PRIu64 " schedule_ns=%" PRIu64
         " drain_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
         " max_ns=%" PRIu64 " fired=%" PRIu64 "\n",
         cancelled, timers, elapsed_ns, schedule_ns, drain_ns, p50, p99,
         max_latency, g_fired);
  fflush(stdout);

  for (uint64_t i = 0; i < timers; i++)
    uv_close((uv_handle_t *)&ctxs[i].handle, NULL);
  uv_run(&loop, UV_RUN_DEFAULT);
  uv_loop_close(&loop);
  free(ctxs);
  free(latencies);
  return 0;
}
