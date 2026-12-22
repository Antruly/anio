/* libuv repeating timer storm reference driver.
 *
 * Usage: uv_timer_repeat --timers N --repeat-ms R --fires K
 *
 * Schedules N repeating timers (delay = repeat_ms, repeat = repeat_ms), drives
 * the loop until each timer has fired K times (stopping each on its K-th
 * firing), and records per-tick wake latency against the ideal periodic
 * deadline initial_deadline + tick_index * repeat_ns.
 *
 * Output contract matches bench/anl/anio_timer_repeat_bench.anl:
 *   BENCH_RESULT fired=... timers=... repeat_ms=... fires=... elapsed_ns=...
 *                schedule_ns=... p50_ns=... p99_ns=... max_ns=...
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
  uint64_t repeat_ns;
  uint64_t fired;
  size_t index;
} timer_ctx_t;

static uint64_t *g_latencies;
static size_t g_latency_count;
static size_t g_timers;
static uint64_t g_repeat_ms;
static uint64_t g_repeat_ns;
static uint64_t g_fires;
static uint64_t g_remaining;
static uint64_t g_max_latency;
static uint64_t g_end_ns;
static uv_loop_t g_loop;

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
  uint64_t expected = ctx->deadline_ns + ctx->fired * ctx->repeat_ns;
  uint64_t latency = now > expected ? now - expected : 0;
  if (latency > g_max_latency)
    g_max_latency = latency;
  g_latencies[ctx->index * (size_t)g_fires + (size_t)ctx->fired] = latency;
  g_latency_count++;
  ctx->fired++;
  if (ctx->fired == g_fires) {
    uv_timer_stop(handle);
    if (g_remaining > 0)
      g_remaining--;
    if (g_remaining == 0) {
      g_end_ns = now;
      uv_stop(&g_loop);
    }
  }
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
    fprintf(stderr, "uv_timer_repeat: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_timer_repeat: invalid value for %s: %s\n", name, text);
    exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t timers = 10000;
  uint64_t repeat_ms = 10;
  uint64_t fires = 10;

  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--timers") == 0 && i + 1 < argc) {
      timers = parse_u64_arg(argv[++i], "--timers");
    } else if (strcmp(argv[i], "--repeat-ms") == 0 && i + 1 < argc) {
      repeat_ms = parse_u64_arg(argv[++i], "--repeat-ms");
    } else if (strcmp(argv[i], "--fires") == 0 && i + 1 < argc) {
      fires = parse_u64_arg(argv[++i], "--fires");
    } else {
      fprintf(stderr,
              "uv_timer_repeat: unknown argument: %s\n"
              "usage: %s [--timers N] [--repeat-ms R] [--fires K]\n",
              argv[i], argv[0]);
      return 2;
    }
  }
  if (timers == 0 || repeat_ms == 0 || fires == 0 ||
      timers * fires > 2000000) {
    fprintf(stderr, "uv_timer_repeat: invalid benchmark parameters\n");
    return 2;
  }

  int rc = uv_loop_init(&g_loop);
  if (rc < 0) {
    fprintf(stderr, "uv_timer_repeat: uv_loop_init: %s\n", uv_strerror(rc));
    return 1;
  }
  size_t total_ticks = (size_t)(timers * fires);
  timer_ctx_t *ctxs = (timer_ctx_t *)calloc((size_t)timers, sizeof(*ctxs));
  g_latencies = (uint64_t *)calloc(total_ticks, sizeof(uint64_t));
  if (ctxs == NULL || g_latencies == NULL) {
    fprintf(stderr, "uv_timer_repeat: out of memory\n");
    return 1;
  }
  g_timers = (size_t)timers;
  g_repeat_ms = repeat_ms;
  g_repeat_ns = repeat_ms * 1000000ull;
  g_fires = fires;
  g_remaining = timers;
  g_latency_count = 0;
  g_max_latency = 0;
  g_end_ns = 0;

  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < timers; i++) {
    timer_ctx_t *ctx = &ctxs[i];
    ctx->index = (size_t)i;
    ctx->repeat_ns = g_repeat_ns;
    ctx->fired = 0;
    ctx->handle.data = ctx;
    rc = uv_timer_init(&g_loop, &ctx->handle);
    if (rc < 0) {
      fprintf(stderr, "uv_timer_repeat: uv_timer_init: %s\n",
              uv_strerror(rc));
      return 1;
    }
    uv_update_time(&g_loop);
    ctx->deadline_ns = monotonic_ns() + g_repeat_ns;
    rc = uv_timer_start(&ctx->handle, on_timer, g_repeat_ms, g_repeat_ms);
    if (rc < 0) {
      fprintf(stderr, "uv_timer_repeat: uv_timer_start: %s\n",
              uv_strerror(rc));
      return 1;
    }
  }
  uint64_t schedule_end_ns = monotonic_ns();

  uv_run(&g_loop, UV_RUN_DEFAULT);
  if (g_remaining != 0 || g_latency_count != total_ticks) {
    fprintf(stderr,
            "uv_timer_repeat: incomplete run remaining=%" PRIu64
            " ticks=%zu expected=%zu\n",
            g_remaining, g_latency_count, total_ticks);
    return 1;
  }
  uint64_t end_ns = g_end_ns != 0 ? g_end_ns : monotonic_ns();
  uint64_t elapsed_ns = end_ns - start_ns;
  uint64_t schedule_ns = schedule_end_ns - start_ns;
  qsort(g_latencies, g_latency_count, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, g_latency_count, 50);
  uint64_t p99 = percentile(g_latencies, g_latency_count, 99);

  printf("BENCH_RESULT fired=%" PRIu64 " timers=%" PRIu64
         " repeat_ms=%" PRIu64 " fires=%" PRIu64 " elapsed_ns=%" PRIu64
         " schedule_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
         " max_ns=%" PRIu64 "\n",
         g_latency_count, timers, g_repeat_ms, fires, elapsed_ns,
         schedule_ns, p50, p99, g_max_latency);
  fflush(stdout);

  for (uint64_t i = 0; i < timers; i++)
    uv_close((uv_handle_t *)&ctxs[i].handle, NULL);
  uv_run(&g_loop, UV_RUN_DEFAULT);
  uv_loop_close(&g_loop);
  free(ctxs);
  free(g_latencies);
  (void)g_timers;
  return 0;
}
