/* libuv one-shot timer storm reference driver.
 *
 * Usage: uv_timer_bench [--timers N] [--delay-ms D]
 *
 * Schedules N one-shot timers (delay D relative to each scheduling call), runs
 * the loop until all have fired, and reports total elapsed time plus latency
 * percentiles (fire time minus the timer's scheduled expiry). The output line
 * is key=value text consumed by bench/run.sh:
 *
 *   BENCH_RESULT fired=... timers=... elapsed_ns=... schedule_ns=...
 *                p50_ns=... p99_ns=... max_ns=...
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
  uint64_t deadline_ns;
  size_t index;
} timer_ctx_t;

static uint64_t *g_latencies;
static size_t g_timer_count;
static size_t g_fired;
static uint64_t g_end_ns;

static uint64_t monotonic_ns(void) {
  struct timespec ts;
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
    perror("clock_gettime");
    exit(1);
  }
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void on_timer(uv_timer_t *handle) {
  timer_ctx_t *ctx = (timer_ctx_t *)handle->data;
  uint64_t now = monotonic_ns();
  uint64_t latency = now > ctx->deadline_ns ? now - ctx->deadline_ns : 0;
  g_latencies[ctx->index] = latency;
  g_fired++;
  if (g_fired == g_timer_count)
    g_end_ns = now;
}

static int cmp_u64(const void *a, const void *b) {
  uint64_t va = *(const uint64_t *)a;
  uint64_t vb = *(const uint64_t *)b;
  return (va > vb) - (va < vb);
}

/* Nearest-rank percentile: 1-based ceil(n * pct / 100). */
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
    fprintf(stderr, "uv_timer_bench: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_timer_bench: invalid value for %s: %s\n", name, text);
    exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t timers = 100000;
  uint64_t delay_ms = 100;

  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--timers") == 0 && i + 1 < argc) {
      timers = parse_u64_arg(argv[++i], "--timers");
    } else if (strcmp(argv[i], "--delay-ms") == 0 && i + 1 < argc) {
      delay_ms = parse_u64_arg(argv[++i], "--delay-ms");
    } else {
      fprintf(stderr, "uv_timer_bench: unknown argument: %s\n", argv[i]);
      fprintf(stderr, "usage: %s [--timers N] [--delay-ms D]\n", argv[0]);
      return 2;
    }
  }
  if (timers == 0) {
    fprintf(stderr, "uv_timer_bench: --timers must be > 0\n");
    return 2;
  }

  uv_loop_t loop;
  int rc = uv_loop_init(&loop);
  if (rc < 0) {
    fprintf(stderr, "uv_timer_bench: uv_loop_init: %s\n", uv_strerror(rc));
    return 1;
  }

  timer_ctx_t *ctxs = (timer_ctx_t *)calloc((size_t)timers, sizeof(*ctxs));
  g_latencies = (uint64_t *)calloc((size_t)timers, sizeof(uint64_t));
  if (ctxs == NULL || g_latencies == NULL) {
    fprintf(stderr, "uv_timer_bench: out of memory\n");
    return 1;
  }
  g_timer_count = (size_t)timers;
  g_fired = 0;
  g_end_ns = 0;

  uint64_t start_ns = monotonic_ns();

  for (uint64_t i = 0; i < timers; i++) {
    timer_ctx_t *ctx = &ctxs[i];
    ctx->index = (size_t)i;
    ctx->handle.data = ctx;
    rc = uv_timer_init(&loop, &ctx->handle);
    if (rc < 0) {
      fprintf(stderr, "uv_timer_bench: uv_timer_init: %s\n", uv_strerror(rc));
      return 1;
    }
    /* libuv timers are driven by the millisecond loop clock; refresh it so
     * each timer's expiry is relative to its own scheduling call. Measure
     * latency against the caller's monotonic scheduling deadline (matching
     * the anio and Asio drivers), not libuv's coarse loop clock. */
    uv_update_time(&loop);
    ctx->deadline_ns = monotonic_ns() + delay_ms * 1000000ull;
    rc = uv_timer_start(&ctx->handle, on_timer, delay_ms, 0);
    if (rc < 0) {
      fprintf(stderr, "uv_timer_bench: uv_timer_start: %s\n", uv_strerror(rc));
      return 1;
    }
  }
  uint64_t schedule_end_ns = monotonic_ns();

  rc = uv_run(&loop, UV_RUN_DEFAULT);
  if (g_fired != g_timer_count) {
    fprintf(stderr, "uv_timer_bench: expected %zu timers, fired %zu\n",
            g_timer_count, g_fired);
    return 1;
  }
  uint64_t end_ns = g_end_ns != 0 ? g_end_ns : monotonic_ns();
  uint64_t elapsed_ns = end_ns - start_ns;
  uint64_t schedule_ns = schedule_end_ns - start_ns;

  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < timers; i++) {
    if (g_latencies[i] > max_latency)
      max_latency = g_latencies[i];
  }
  qsort(g_latencies, (size_t)timers, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, (size_t)timers, 50);
  uint64_t p99 = percentile(g_latencies, (size_t)timers, 99);

  printf("BENCH_RESULT fired=%" PRIu64 " timers=%" PRIu64
         " elapsed_ns=%" PRIu64 " schedule_ns=%" PRIu64
         " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
         (uint64_t)g_fired, timers, elapsed_ns, schedule_ns, p50, p99,
         max_latency);
  fflush(stdout);

  for (uint64_t i = 0; i < timers; i++)
    uv_close((uv_handle_t *)&ctxs[i].handle, NULL);
  uv_run(&loop, UV_RUN_DEFAULT);
  uv_loop_close(&loop);
  free(ctxs);
  free(g_latencies);
  return 0;
}
