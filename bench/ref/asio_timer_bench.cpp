/* Asio one-shot timer storm reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_timer_bench [--timers N] [--delay-ms D]
 *
 * Same workload and output contract as bench/ref/uv_timer_bench.c.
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

static uint64_t monotonic_ns() {
  using namespace std::chrono;
  return (uint64_t)duration_cast<nanoseconds>(
             steady_clock::now().time_since_epoch())
      .count();
}

struct TimerCtx {
  asio::steady_timer timer;
  uint64_t deadline_ns;
  explicit TimerCtx(asio::io_context &io)
      : timer(io), deadline_ns(0) {}
};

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
    std::fprintf(stderr, "asio_timer_bench: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_timer_bench: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t timers = 100000;
  uint64_t delay_ms = 100;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--timers") == 0 && i + 1 < argc) {
      timers = parse_u64_arg(argv[++i], "--timers");
    } else if (std::strcmp(argv[i], "--delay-ms") == 0 && i + 1 < argc) {
      delay_ms = parse_u64_arg(argv[++i], "--delay-ms");
    } else {
      std::fprintf(stderr, "asio_timer_bench: unknown argument: %s\n", argv[i]);
      std::fprintf(stderr, "usage: %s [--timers N] [--delay-ms D]\n", argv[0]);
      return 2;
    }
  }
  if (timers == 0) {
    std::fprintf(stderr, "asio_timer_bench: --timers must be > 0\n");
    return 2;
  }

  asio::io_context io;
  std::vector<std::unique_ptr<TimerCtx>> ctxs;
  ctxs.reserve((size_t)timers);
  std::vector<uint64_t> latencies((size_t)timers, 0);
  uint64_t fired = 0;
  uint64_t end_ns = 0;
  uint64_t delay_ns = delay_ms * 1000000ull;

  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < timers; i++) {
    auto ctx = std::make_unique<TimerCtx>(io);
    uint64_t deadline = monotonic_ns() + delay_ns;
    ctx->deadline_ns = deadline;
    ctx->timer.expires_after(std::chrono::milliseconds(delay_ms));
    ctx->timer.async_wait([&, i, deadline](const asio_ec &ec) {
      if (ec) {
        std::fprintf(stderr, "asio_timer_bench: timer wait: %s\n",
                     ec.message().c_str());
        std::exit(1);
      }
      uint64_t now = monotonic_ns();
      latencies[(size_t)i] = now > deadline ? now - deadline : 0;
      fired++;
      if (fired == timers) {
        end_ns = now;
        io.stop();
      }
    });
    ctxs.push_back(std::move(ctx));
  }
  uint64_t schedule_end_ns = monotonic_ns();

  io.run();
  if (fired != timers) {
    std::fprintf(stderr, "asio_timer_bench: expected %" PRIu64
                         " timers, fired %" PRIu64 "\n",
                 timers, fired);
    return 1;
  }
  if (end_ns == 0)
    end_ns = monotonic_ns();
  uint64_t elapsed_ns = end_ns - start_ns;
  uint64_t schedule_ns = schedule_end_ns - start_ns;

  uint64_t max_latency = 0;
  for (uint64_t v : latencies)
    if (v > max_latency)
      max_latency = v;
  std::sort(latencies.begin(), latencies.end());
  uint64_t p50 = percentile(latencies, 50);
  uint64_t p99 = percentile(latencies, 99);

  std::printf("BENCH_RESULT fired=%" PRIu64 " timers=%" PRIu64
              " elapsed_ns=%" PRIu64 " schedule_ns=%" PRIu64
              " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
              fired, timers, elapsed_ns, schedule_ns, p50, p99, max_latency);
  std::fflush(stdout);

  ctxs.clear();
  return 0;
}
