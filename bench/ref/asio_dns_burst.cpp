/* Asio async DNS burst reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_dns_burst --lookups N --port P [--timeout-ms T]
 *
 * Same raw-UDP DNS A query/response workload and output contract as
 * bench/ref/uv_dns_burst.c.
 */
#include <algorithm>
#include <array>
#include <chrono>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <utility>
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

using udp = asio::ip::udp;

static uint64_t monotonic_ns() {
  using namespace std::chrono;
  return (uint64_t)duration_cast<nanoseconds>(
             steady_clock::now().time_since_epoch())
      .count();
}

static void fatal_msg(const std::string &msg) {
  std::fprintf(stderr, "asio_dns_burst: %s\n", msg.c_str());
  std::exit(1);
}

static void fatal_ec(const char *what, const asio_ec &ec) {
  fatal_msg(std::string(what) + ": " + ec.message());
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_dns_burst: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_dns_burst: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

struct Query {
  udp::socket socket;
  udp::endpoint server;
  udp::endpoint sender;
  std::array<char, 64> qbuf{};
  size_t qlen = 0;
  uint16_t id = 0;
  std::array<char, 512> rbuf{};
  uint64_t submit_ns = 0;
  int done = 0;
  explicit Query(asio::io_context &io) : socket(io) {}
};

struct SharedState {
  uint64_t lookups = 0;
  uint64_t completed = 0;
  uint64_t validated = 0;
  uint64_t sends_done = 0;
  std::vector<uint64_t> latencies;
  uint64_t start_ns = 0;
  uint64_t submit_end_ns = 0;
  uint64_t end_ns = 0;
};
static SharedState g;

static size_t build_query(char *buf, uint16_t id, uint64_t index) {
  char host[48];
  std::snprintf(host, sizeof(host), "h%" PRIu64 ".test", index);
  size_t pos = 0;
  buf[pos++] = (char)((id >> 8) & 0xff);
  buf[pos++] = (char)(id & 0xff);
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  const char *label = host;
  const char *dot = std::strchr(host, '.');
  while (dot != nullptr) {
    size_t llen = (size_t)(dot - label);
    buf[pos++] = (char)llen;
    std::memcpy(buf + pos, label, llen);
    pos += llen;
    label = dot + 1;
    dot = std::strchr(label, '.');
  }
  size_t llen = std::strlen(label);
  buf[pos++] = (char)llen;
  std::memcpy(buf + pos, label, llen);
  pos += llen;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  return pos;
}

static int validate_response(const char *resp, size_t n, uint16_t id) {
  if (n < 12)
    return 0;
  uint16_t rid = (uint16_t)(((unsigned char)resp[0] << 8) |
                            (unsigned char)resp[1]);
  if (rid != id)
    return 0;
  if (((unsigned char)resp[2] & 0x80) == 0)
    return 0;
  uint16_t ancount = (uint16_t)(((unsigned char)resp[6] << 8) |
                                (unsigned char)resp[7]);
  if (ancount != 1)
    return 0;
  size_t pos = 12;
  while (pos < n) {
    unsigned char len = (unsigned char)resp[pos];
    if (len == 0) {
      pos++;
      break;
    }
    if (len & 0xC0)
      return 0;
    pos += 1 + len;
    if (pos > n)
      return 0;
  }
  if (pos + 4 > n)
    return 0;
  uint16_t qtype = (uint16_t)(((unsigned char)resp[pos] << 8) |
                              (unsigned char)resp[pos + 1]);
  uint16_t qclass = (uint16_t)(((unsigned char)resp[pos + 2] << 8) |
                               (unsigned char)resp[pos + 3]);
  if (qtype != 1 || qclass != 1)
    return 0;
  pos += 4;
  if (pos + 16 > n)
    return 0;
  if ((unsigned char)resp[pos] != 0xC0 || (unsigned char)resp[pos + 1] != 0x0C)
    return 0;
  uint16_t atype = (uint16_t)(((unsigned char)resp[pos + 2] << 8) |
                              (unsigned char)resp[pos + 3]);
  uint16_t aclass = (uint16_t)(((unsigned char)resp[pos + 4] << 8) |
                               (unsigned char)resp[pos + 5]);
  uint16_t rdlen = (uint16_t)(((unsigned char)resp[pos + 10] << 8) |
                              (unsigned char)resp[pos + 11]);
  if (atype != 1 || aclass != 1 || rdlen != 4)
    return 0;
  if (pos + 16 != n)
    return 0;
  return 1;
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

int main(int argc, char **argv) {
  uint64_t lookups = 1000;
  uint64_t port = 0;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--lookups") == 0 && i + 1 < argc) {
      lookups = parse_u64_arg(argv[++i], "--lookups");
    } else if (std::strcmp(argv[i], "--port") == 0 && i + 1 < argc) {
      port = parse_u64_arg(argv[++i], "--port");
    } else if (std::strcmp(argv[i], "--timeout-ms") == 0 && i + 1 < argc) {
      (void)parse_u64_arg(argv[++i], "--timeout-ms");
    } else {
      std::fprintf(stderr, "asio_dns_burst: unknown argument: %s\n", argv[i]);
      std::fprintf(stderr,
                   "usage: %s --lookups N --port P [--timeout-ms T]\n",
                   argv[0]);
      return 2;
    }
  }
  if (lookups == 0 || lookups > 4000 || port == 0 || port > 65535) {
    std::fprintf(stderr, "asio_dns_burst: invalid benchmark parameters\n");
    return 2;
  }

  g.lookups = lookups;
  g.latencies.assign((size_t)lookups, 0);
  asio::io_context io;
  std::vector<std::shared_ptr<Query>> queries;
  queries.reserve((size_t)lookups);
  udp::endpoint resolver(asio::ip::address_v4::loopback(), (uint16_t)port);
  udp::endpoint any_v4(asio::ip::address_v4::loopback(), 0);

  g.start_ns = monotonic_ns();
  for (uint64_t i = 0; i < lookups; i++) {
    auto q = std::make_shared<Query>(io);
    q->id = (uint16_t)((i + 1) & 0xffff);
    if (q->id == 0)
      q->id = 1;
    q->server = resolver;
    q->qlen = build_query(q->qbuf.data(), q->id, i);
    q->socket.open(udp::v4());
    q->socket.bind(any_v4);
    q->submit_ns = monotonic_ns();
    q->socket.async_send_to(
        asio::buffer(q->qbuf.data(), q->qlen), q->server,
        [q](const asio_ec &ec, size_t) {
          if (ec)
            fatal_ec("send", ec);
          g.sends_done++;
        });
    q->socket.async_receive_from(
        asio::buffer(q->rbuf.data(), q->rbuf.size()), q->sender,
        [q](const asio_ec &ec, size_t n) {
          if (ec)
            fatal_ec("receive", ec);
          if (!validate_response(q->rbuf.data(), n, q->id))
            fatal_msg("invalid DNS response");
          uint64_t now = monotonic_ns();
          uint64_t lat = now > q->submit_ns ? now - q->submit_ns : 0;
          if (g.completed >= g.lookups)
            fatal_msg("latency sample overflow");
          g.latencies[g.completed] = lat;
          g.completed++;
          g.validated++;
          if (g.completed == g.lookups)
            g.end_ns = now;
        });
    queries.push_back(q);
  }
  g.submit_end_ns = monotonic_ns();

  io.run();

  if (g.completed != lookups || g.validated != lookups) {
    std::fprintf(stderr,
                 "asio_dns_burst: incomplete run completed=%" PRIu64
                 " validated=%" PRIu64 " lookups=%" PRIu64 "\n",
                 g.completed, g.validated, lookups);
    return 1;
  }
  uint64_t elapsed_ns = g.end_ns - g.start_ns;
  uint64_t submit_ns = g.submit_end_ns - g.start_ns;
  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < lookups; i++)
    if (g.latencies[i] > max_latency)
      max_latency = g.latencies[i];
  std::sort(g.latencies.begin(), g.latencies.end());
  uint64_t p50 = percentile(g.latencies, 50);
  uint64_t p99 = percentile(g.latencies, 99);

  std::printf("BENCH_RESULT completed=%" PRIu64 " validated=%" PRIu64
              " lookups=%" PRIu64 " elapsed_ns=%" PRIu64
              " submit_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
              " max_ns=%" PRIu64 "\n",
              g.completed, g.validated, lookups, elapsed_ns, submit_ns, p50,
              p99, max_latency);
  std::fflush(stdout);

  asio_ec close_ec;
  for (auto &q : queries)
    q->socket.close(close_ec);
  queries.clear();
  return 0;
}
