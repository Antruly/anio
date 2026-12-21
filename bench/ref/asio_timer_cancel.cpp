/* Asio timer cancellation reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_timer_cancel [--timers N]
 *
 * Same workload and output contract as bench/ref/uv_timer_cancel.c.
 * Cancellation handlers are drained after the timed cancel loop and counted
 * as aborted waits; drain_ns records that handler-drain time separately.
 */
#include <algorithm>
#include <chrono>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <vector>

#if defined(ANIO_USE_BOOST_ASIO)
#include <boost/asio.hpp>
namespace asio = boost::asio;
using asio_ec = boost::system::error_code;
#else
#ifndef ASIO_STANDALONE
#define ASIO_STANDALONE
#endif
#include <asio.hpp>
using asio_ec = asio::error_code;
#endif

struct TimerCtx {
  asio::steady_timer timer;
  explicit TimerCtx(asio::io_context &io) : timer(io) {}
};

static uint64_t g_aborted = 0;
static uint64_t g_fired = 0;
static uint64_t g_errors = 0;

static uint64_t monotonic_ns() {
  using namespace std::chrono;
  return (uint64_t)duration_cast<nanoseconds>(
             steady_clock::now().time_since_epoch())
      .count();
}

static uint64_t percentile(const std::vector<uint64_t> &sorted, uint64_t pct) {
  size_t n = sorted.size();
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
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_timer_cancel: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_timer_cancel: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t timers = 10000;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--timers") == 0 && i + 1 < argc) {
      timers = parse_u64_arg(argv[++i], "--timers");
    } else {
      std::fprintf(stderr, "asio_timer_cancel: unknown argument: %s\n",
                   argv[i]);
      std::fprintf(stderr, "usage: %s [--timers N]\n", argv[0]);
      return 2;
    }
  }
  if (timers == 0) {
    std::fprintf(stderr, "asio_timer_cancel: --timers must be > 0\n");
    return 2;
  }

  asio::io_context io;
  std::vector<std::unique_ptr<TimerCtx>> ctxs;
  ctxs.reserve((size_t)timers);
  std::vector<uint64_t> latencies((size_t)timers, 0);

  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < timers; i++) {
    auto ctx = std::make_unique<TimerCtx>(io);
    ctx->timer.expires_after(std::chrono::hours(1));
    ctx->timer.async_wait([i](const asio_ec &ec) {
      if (ec == asio::error::operation_aborted) {
        g_aborted++;
      } else if (ec) {
        g_errors++;
      } else {
        g_fired++;
      }
    });
    ctxs.push_back(std::move(ctx));
  }
  uint64_t schedule_end_ns = monotonic_ns();

  uint64_t cancelled = 0;
  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < timers; i++) {
    uint64_t t0 = monotonic_ns();
    size_t n = ctxs[(size_t)i]->timer.cancel();
    uint64_t t1 = monotonic_ns();
    if (n != 1) {
      std::fprintf(stderr,
                   "asio_timer_cancel: timer.cancel returned %zu for timer %"
                   PRIu64 "\n",
                   n, i);
      return 1;
    }
    uint64_t lat = t1 > t0 ? t1 - t0 : 0;
    latencies[(size_t)i] = lat;
    if (lat > max_latency)
      max_latency = lat;
    cancelled++;
  }
  uint64_t cancel_end_ns = monotonic_ns();

  io.run();
  uint64_t drain_end_ns = monotonic_ns();
  if (g_errors != 0 || g_fired != 0 || g_aborted != timers) {
    std::fprintf(stderr,
                 "asio_timer_cancel: unexpected handlers aborted=%" PRIu64
                 " fired=%" PRIu64 " errors=%" PRIu64 " timers=%" PRIu64 "\n",
                 g_aborted, g_fired, g_errors, timers);
    return 1;
  }

  std::sort(latencies.begin(), latencies.end());
  uint64_t p50 = percentile(latencies, 50);
  uint64_t p99 = percentile(latencies, 99);

  uint64_t elapsed_ns = cancel_end_ns - start_ns;
  uint64_t schedule_ns = schedule_end_ns - start_ns;
  uint64_t drain_ns = drain_end_ns - cancel_end_ns;
  std::printf("BENCH_RESULT cancelled=%" PRIu64 " timers=%" PRIu64
              " elapsed_ns=%" PRIu64 " schedule_ns=%" PRIu64
              " drain_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
              " max_ns=%" PRIu64 " fired=%" PRIu64 "\n",
              cancelled, timers, elapsed_ns, schedule_ns, drain_ns, p50, p99,
              max_latency, g_fired);
  std::fflush(stdout);

  ctxs.clear();
  return 0;
}
