/* Asio repeating timer storm reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_timer_repeat [--timers N] [--repeat-ms R] [--fires K]
 *
 * Same repeating-timer workload and output contract as
 * bench/ref/uv_timer_repeat.c.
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

struct RepeatCtx {
  asio::steady_timer timer;
  uint64_t deadline_ns = 0;
  uint64_t fired = 0;
  size_t index = 0;
  explicit RepeatCtx(asio::io_context &io) : timer(io) {}
};

struct Shared {
  uint64_t repeat_ns = 0;
  uint64_t fires = 0;
  uint64_t remaining = 0;
  uint64_t max_latency = 0;
  uint64_t end_ns = 0;
  uint64_t start_ns = 0;
  uint64_t schedule_end_ns = 0;
  std::vector<uint64_t> latencies;
  size_t latency_count = 0;
  asio::io_context *io = nullptr;
};
static Shared g;

static void arm(RepeatCtx *ctx) {
  using namespace std::chrono;
  ctx->timer.expires_at(steady_clock::time_point(nanoseconds(ctx->deadline_ns)));
  ctx->timer.async_wait([ctx](const asio_ec &ec) {
    if (ec)
      return;
    uint64_t now = monotonic_ns();
    uint64_t expected = ctx->deadline_ns;
    uint64_t latency = now > expected ? now - expected : 0;
    if (latency > g.max_latency)
      g.max_latency = latency;
    g.latencies[ctx->index * (size_t)g.fires + (size_t)ctx->fired] = latency;
    g.latency_count++;
    ctx->fired++;
    if (ctx->fired == g.fires) {
      if (g.remaining > 0)
        g.remaining--;
      if (g.remaining == 0) {
        g.end_ns = now;
        g.io->stop();
      }
    } else {
      ctx->deadline_ns += g.repeat_ns;
      arm(ctx);
    }
  });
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
    std::fprintf(stderr, "asio_timer_repeat: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_timer_repeat: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t timers = 10000;
  uint64_t repeat_ms = 10;
  uint64_t fires = 10;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--timers") == 0 && i + 1 < argc) {
      timers = parse_u64_arg(argv[++i], "--timers");
    } else if (std::strcmp(argv[i], "--repeat-ms") == 0 && i + 1 < argc) {
      repeat_ms = parse_u64_arg(argv[++i], "--repeat-ms");
    } else if (std::strcmp(argv[i], "--fires") == 0 && i + 1 < argc) {
      fires = parse_u64_arg(argv[++i], "--fires");
    } else {
      std::fprintf(stderr,
                   "asio_timer_repeat: unknown argument: %s\n"
                   "usage: %s [--timers N] [--repeat-ms R] [--fires K]\n",
                   argv[i], argv[0]);
      return 2;
    }
  }
  if (timers == 0 || repeat_ms == 0 || fires == 0 ||
      timers * fires > 2000000) {
    std::fprintf(stderr, "asio_timer_repeat: invalid benchmark parameters\n");
    return 2;
  }

  asio::io_context io;
  g.io = &io;
  g.repeat_ns = repeat_ms * 1000000ull;
  g.fires = fires;
  g.remaining = timers;
  g.latencies.assign((size_t)(timers * fires), 0);
  std::vector<std::unique_ptr<RepeatCtx>> ctxs;
  ctxs.reserve((size_t)timers);

  g.start_ns = monotonic_ns();
  for (uint64_t i = 0; i < timers; i++) {
    auto ctx = std::make_unique<RepeatCtx>(io);
    ctx->index = (size_t)i;
    ctx->fired = 0;
    ctx->deadline_ns = monotonic_ns() + g.repeat_ns;
    ctxs.push_back(std::move(ctx));
    arm(ctxs.back().get());
  }
  g.schedule_end_ns = monotonic_ns();

  io.run();
  if (g.remaining != 0 || g.latency_count != (size_t)(timers * fires)) {
    std::fprintf(stderr,
                 "asio_timer_repeat: incomplete run remaining=%" PRIu64
                 " ticks=%zu expected=%" PRIu64 "\n",
                 g.remaining, g.latency_count, timers * fires);
    return 1;
  }
  uint64_t end_ns = g.end_ns != 0 ? g.end_ns : monotonic_ns();
  uint64_t elapsed_ns = end_ns - g.start_ns;
  uint64_t schedule_ns = g.schedule_end_ns - g.start_ns;
  std::sort(g.latencies.begin(),
            g.latencies.begin() + (std::ptrdiff_t)g.latency_count);
  uint64_t p50 = percentile(g.latencies, 50);
  uint64_t p99 = percentile(g.latencies, 99);

  std::printf("BENCH_RESULT fired=%" PRIu64 " timers=%" PRIu64
              " repeat_ms=%" PRIu64 " fires=%" PRIu64 " elapsed_ns=%" PRIu64
              " schedule_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
              " max_ns=%" PRIu64 "\n",
              (uint64_t)g.latency_count, timers, repeat_ms, fires,
              elapsed_ns, schedule_ns, p50, p99, g.max_latency);
  std::fflush(stdout);
  ctxs.clear();
  return 0;
}
