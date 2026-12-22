/* libuv warm-cache DNS lookup reference driver.
 *
 * Usage: uv_dns_cache_bench --lookups N --port P --entries E [--timeout-ms T]
 *
 * libuv has no DNS TTL cache API, so this reference driver implements the
 * same workload shape at the application layer: it pre-builds E valid DNS A
 * responses (h0.test .. h<E-1>.test) in a small cache table, then repeatedly
 * formats the host name, performs a linear cache lookup and validates the
 * cached wire response. `--port`/`--timeout-ms` are accepted for CLI parity
 * with the anio driver and are not used during the warm-cache phase.
 *
 * Output contract matches bench/anl/anio_dns_cache_bench.anl:
 *   BENCH_RESULT completed=... validated=... lookups=... entries=...
 *                elapsed_ns=... p50_ns=... p99_ns=... max_ns=...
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
  char host[64];
  size_t host_len;
  unsigned char resp[256];
  size_t resp_len;
  uint16_t id;
} cache_entry_t;

static cache_entry_t g_entries[64];
static uint64_t g_latencies[100000];

static uint64_t monotonic_ns(void) {
  struct timespec ts;
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
    perror("clock_gettime");
    exit(1);
  }
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void fatal_msg(const char *what) {
  fprintf(stderr, "uv_dns_cache_bench: %s\n", what);
  exit(1);
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  char *end = NULL;
  if (text == NULL || *text == '\0' || *text == '-') {
    fprintf(stderr, "uv_dns_cache_bench: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_dns_cache_bench: invalid value for %s: %s\n", name,
            text);
    exit(2);
  }
  return (uint64_t)v;
}

static size_t encode_name(unsigned char *out, size_t cap, const char *host) {
  size_t pos = 0;
  const char *label = host;
  while (*label != '\0') {
    const char *dot = strchr(label, '.');
    size_t llen = dot != NULL ? (size_t)(dot - label) : strlen(label);
    if (pos + 1 + llen >= cap)
      return 0;
    out[pos++] = (unsigned char)llen;
    memcpy(out + pos, label, llen);
    pos += llen;
    if (dot == NULL)
      break;
    label = dot + 1;
  }
  if (pos >= cap)
    return 0;
  out[pos++] = 0;
  return pos;
}

static size_t build_entry_response(unsigned char *out, size_t cap,
                                   uint16_t id, const char *host) {
  if (cap < 64)
    return 0;
  size_t pos = 0;
  out[pos++] = (unsigned char)((id >> 8) & 0xff);
  out[pos++] = (unsigned char)(id & 0xff);
  out[pos++] = 0x81; /* QR=1 RD=1 */
  out[pos++] = 0x80; /* RA=1 NOERROR */
  out[pos++] = 0x00;
  out[pos++] = 0x01; /* QDCOUNT=1 */
  out[pos++] = 0x00;
  out[pos++] = 0x01; /* ANCOUNT=1 */
  out[pos++] = 0x00;
  out[pos++] = 0x00;
  out[pos++] = 0x00;
  out[pos++] = 0x00;
  size_t nl = encode_name(out + pos, cap - pos, host);
  if (nl == 0)
    return 0;
  pos += nl;
  /* QTYPE A, QCLASS IN */
  out[pos++] = 0x00;
  out[pos++] = 0x01;
  out[pos++] = 0x00;
  out[pos++] = 0x01;
  /* pointer to question name, TYPE A, CLASS IN, TTL 60, RDLENGTH 4 */
  out[pos++] = 0xc0;
  out[pos++] = 0x0c;
  out[pos++] = 0x00;
  out[pos++] = 0x01;
  out[pos++] = 0x00;
  out[pos++] = 0x01;
  out[pos++] = 0x00;
  out[pos++] = 0x00;
  out[pos++] = 0x00;
  out[pos++] = 0x3c;
  out[pos++] = 0x00;
  out[pos++] = 0x04;
  out[pos++] = 127;
  out[pos++] = 0x00;
  out[pos++] = 0x00;
  out[pos++] = 0x01;
  return pos;
}

static int validate_response(const unsigned char *resp, size_t n,
                             uint16_t id) {
  if (n < 12)
    return 0;
  uint16_t rid = (uint16_t)(((uint16_t)resp[0] << 8) | resp[1]);
  if (rid != id)
    return 0;
  if ((resp[2] & 0x80) == 0)
    return 0;
  uint16_t ancount = (uint16_t)(((uint16_t)resp[6] << 8) | resp[7]);
  if (ancount != 1)
    return 0;
  size_t pos = 12;
  while (pos < n) {
    unsigned char len = resp[pos];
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
  uint16_t qtype = (uint16_t)(((uint16_t)resp[pos] << 8) | resp[pos + 1]);
  uint16_t qclass = (uint16_t)(((uint16_t)resp[pos + 2] << 8) |
                               resp[pos + 3]);
  if (qtype != 1 || qclass != 1)
    return 0;
  pos += 4;
  if (pos + 16 > n)
    return 0;
  if (resp[pos] != 0xC0 || resp[pos + 1] != 0x0C)
    return 0;
  uint16_t atype = (uint16_t)(((uint16_t)resp[pos + 2] << 8) |
                              resp[pos + 3]);
  uint16_t aclass = (uint16_t)(((uint16_t)resp[pos + 4] << 8) |
                               resp[pos + 5]);
  uint16_t rdlen = (uint16_t)(((uint16_t)resp[pos + 10] << 8) |
                              resp[pos + 11]);
  if (atype != 1 || aclass != 1 || rdlen != 4)
    return 0;
  if (pos + 16 != n)
    return 0;
  return 1;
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

int main(int argc, char **argv) {
  uint64_t lookups = 1000;
  uint64_t port = 0;
  uint64_t entries = 64;
  uint64_t timeout_ms = 5000;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--lookups") == 0 && i + 1 < argc) {
      lookups = parse_u64_arg(argv[++i], "--lookups");
    } else if (strcmp(argv[i], "--port") == 0 && i + 1 < argc) {
      port = parse_u64_arg(argv[++i], "--port");
    } else if (strcmp(argv[i], "--entries") == 0 && i + 1 < argc) {
      entries = parse_u64_arg(argv[++i], "--entries");
    } else if (strcmp(argv[i], "--timeout-ms") == 0 && i + 1 < argc) {
      timeout_ms = parse_u64_arg(argv[++i], "--timeout-ms");
    } else {
      fprintf(stderr, "uv_dns_cache_bench: unknown argument: %s\n", argv[i]);
      return 2;
    }
  }
  if (lookups == 0 || lookups > 100000 || port == 0 || port > 65535 ||
      entries == 0 || entries > 64) {
    fprintf(stderr, "uv_dns_cache_bench: invalid benchmark parameters\n");
    return 2;
  }
  (void)timeout_ms;

  uv_loop_t loop;
  if (uv_loop_init(&loop) != 0)
    fatal_msg("uv_loop_init failed");

  for (uint64_t j = 0; j < entries; j++) {
    cache_entry_t *e = &g_entries[j];
    e->id = (uint16_t)((j + 1) & 0xffff);
    if (e->id == 0)
      e->id = 1;
    snprintf(e->host, sizeof(e->host), "h%" PRIu64 ".test", j);
    e->host_len = strlen(e->host);
    e->resp_len =
        build_entry_response(e->resp, sizeof(e->resp), e->id, e->host);
    if (e->resp_len == 0)
      fatal_msg("build response failed");
  }

  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < lookups; i++) {
    char host[64];
    uint64_t idx = i % entries;
    uint64_t t0 = monotonic_ns();
    snprintf(host, sizeof(host), "h%" PRIu64 ".test", idx);
    int found = -1;
    for (uint64_t j = 0; j < entries; j++) {
      if (strcmp(g_entries[j].host, host) == 0) {
        found = (int)j;
        break;
      }
    }
    if (found < 0)
      fatal_msg("cache miss in warm lookup");
    cache_entry_t *e = &g_entries[found];
    if (!validate_response(e->resp, e->resp_len, e->id))
      fatal_msg("invalid cached response");
    uint64_t t1 = monotonic_ns();
    uint64_t lat = t1 > t0 ? t1 - t0 : 0;
    g_latencies[i] = lat;
  }
  uint64_t end_ns = monotonic_ns();

  uint64_t elapsed_ns = end_ns - start_ns;
  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < lookups; i++)
    if (g_latencies[i] > max_latency)
      max_latency = g_latencies[i];
  qsort(g_latencies, (size_t)lookups, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, (size_t)lookups, 50);
  uint64_t p99 = percentile(g_latencies, (size_t)lookups, 99);

  printf("BENCH_RESULT completed=%" PRIu64 " validated=%" PRIu64
         " lookups=%" PRIu64 " entries=%" PRIu64 " elapsed_ns=%" PRIu64
         " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
         lookups, lookups, lookups, entries, elapsed_ns, p50, p99,
         max_latency);
  fflush(stdout);
  uv_loop_close(&loop);
  return 0;
}
