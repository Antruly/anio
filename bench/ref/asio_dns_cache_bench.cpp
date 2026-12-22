/* Asio warm-cache DNS lookup reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_dns_cache_bench --lookups N --port P --entries E
 *                             [--timeout-ms T]
 *
 * Asio has no DNS TTL cache API, so this driver mirrors the libuv reference:
 * it pre-builds E valid DNS A responses in an application cache table and
 * repeatedly formats the host name, performs a linear cache lookup and
 * validates the cached wire response. Output contract matches
 * bench/anl/anio_dns_cache_bench.anl.
 */
#include <algorithm>
#include <chrono>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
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

static void fatal_msg(const std::string &msg) {
  std::fprintf(stderr, "asio_dns_cache_bench: %s\n", msg.c_str());
  std::exit(1);
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_dns_cache_bench: invalid value for %s: %s\n",
                 name, text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_dns_cache_bench: invalid value for %s: %s\n",
                 name, text);
    std::exit(2);
  }
  return (uint64_t)v;
}

struct Entry {
  std::string host;
  std::string resp;
  uint16_t id = 0;
};

static size_t encode_name(unsigned char *out, size_t cap, const char *host) {
  size_t pos = 0;
  const char *label = host;
  while (*label != '\0') {
    const char *dot = std::strchr(label, '.');
    size_t llen = dot != nullptr ? (size_t)(dot - label) : std::strlen(label);
    if (pos + 1 + llen >= cap)
      return 0;
    out[pos++] = (unsigned char)llen;
    std::memcpy(out + pos, label, llen);
    pos += llen;
    if (dot == nullptr)
      break;
    label = dot + 1;
  }
  if (pos >= cap)
    return 0;
  out[pos++] = 0;
  return pos;
}

static std::string build_response(uint16_t id, const std::string &host) {
  unsigned char buf[256];
  size_t pos = 0;
  buf[pos++] = (unsigned char)((id >> 8) & 0xff);
  buf[pos++] = (unsigned char)(id & 0xff);
  buf[pos++] = 0x81;
  buf[pos++] = 0x80;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  size_t nl = encode_name(buf + pos, sizeof(buf) - pos, host.c_str());
  if (nl == 0)
    return "";
  pos += nl;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0xc0;
  buf[pos++] = 0x0c;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x3c;
  buf[pos++] = 0x00;
  buf[pos++] = 0x04;
  buf[pos++] = 127;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01;
  return std::string((const char *)buf, pos);
}

static int validate_response(const std::string &resp, uint16_t id) {
  const unsigned char *b = (const unsigned char *)resp.data();
  size_t n = resp.size();
  if (n < 12)
    return 0;
  uint16_t rid = (uint16_t)(((uint16_t)b[0] << 8) | b[1]);
  if (rid != id)
    return 0;
  if ((b[2] & 0x80) == 0)
    return 0;
  uint16_t ancount = (uint16_t)(((uint16_t)b[6] << 8) | b[7]);
  if (ancount != 1)
    return 0;
  size_t pos = 12;
  while (pos < n) {
    unsigned char len = b[pos];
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
  uint16_t qtype = (uint16_t)(((uint16_t)b[pos] << 8) | b[pos + 1]);
  uint16_t qclass = (uint16_t)(((uint16_t)b[pos + 2] << 8) | b[pos + 3]);
  if (qtype != 1 || qclass != 1)
    return 0;
  pos += 4;
  if (pos + 16 > n)
    return 0;
  if (b[pos] != 0xC0 || b[pos + 1] != 0x0C)
    return 0;
  uint16_t atype = (uint16_t)(((uint16_t)b[pos + 2] << 8) | b[pos + 3]);
  uint16_t aclass = (uint16_t)(((uint16_t)b[pos + 4] << 8) | b[pos + 5]);
  uint16_t rdlen = (uint16_t)(((uint16_t)b[pos + 10] << 8) | b[pos + 11]);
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
  uint64_t entries = 64;
  uint64_t timeout_ms = 5000;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--lookups") == 0 && i + 1 < argc) {
      lookups = parse_u64_arg(argv[++i], "--lookups");
    } else if (std::strcmp(argv[i], "--port") == 0 && i + 1 < argc) {
      port = parse_u64_arg(argv[++i], "--port");
    } else if (std::strcmp(argv[i], "--entries") == 0 && i + 1 < argc) {
      entries = parse_u64_arg(argv[++i], "--entries");
    } else if (std::strcmp(argv[i], "--timeout-ms") == 0 && i + 1 < argc) {
      timeout_ms = parse_u64_arg(argv[++i], "--timeout-ms");
    } else {
      std::fprintf(stderr, "asio_dns_cache_bench: unknown argument: %s\n",
                   argv[i]);
      return 2;
    }
  }
  if (lookups == 0 || lookups > 100000 || port == 0 || port > 65535 ||
      entries == 0 || entries > 64) {
    std::fprintf(stderr, "asio_dns_cache_bench: invalid benchmark parameters\n");
    return 2;
  }
  (void)timeout_ms;

  asio::io_context io;
  (void)io;
  std::vector<Entry> table((size_t)entries);
  for (uint64_t j = 0; j < entries; j++) {
    Entry &e = table[(size_t)j];
    e.id = (uint16_t)((j + 1) & 0xffff);
    if (e.id == 0)
      e.id = 1;
    e.host = "h" + std::to_string(j) + ".test";
    e.resp = build_response(e.id, e.host);
    if (e.resp.empty())
      fatal_msg("build response failed");
  }

  std::vector<uint64_t> latencies((size_t)lookups, 0);
  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < lookups; i++) {
    uint64_t idx = i % entries;
    uint64_t t0 = monotonic_ns();
    std::string host = "h" + std::to_string(idx) + ".test";
    int found = -1;
    for (uint64_t j = 0; j < entries; j++) {
      if (table[(size_t)j].host == host) {
        found = (int)j;
        break;
      }
    }
    if (found < 0)
      fatal_msg("cache miss in warm lookup");
    Entry &e = table[(size_t)found];
    if (!validate_response(e.resp, e.id))
      fatal_msg("invalid cached response");
    uint64_t t1 = monotonic_ns();
    latencies[(size_t)i] = t1 > t0 ? t1 - t0 : 0;
  }
  uint64_t end_ns = monotonic_ns();

  uint64_t elapsed_ns = end_ns - start_ns;
  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < lookups; i++)
    if (latencies[(size_t)i] > max_latency)
      max_latency = latencies[(size_t)i];
  std::sort(latencies.begin(), latencies.end());
  uint64_t p50 = percentile(latencies, 50);
  uint64_t p99 = percentile(latencies, 99);

  std::printf("BENCH_RESULT completed=%" PRIu64 " validated=%" PRIu64
              " lookups=%" PRIu64 " entries=%" PRIu64 " elapsed_ns=%" PRIu64
              " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
              lookups, lookups, lookups, entries, elapsed_ns, p50, p99,
              max_latency);
  std::fflush(stdout);
  return 0;
}
