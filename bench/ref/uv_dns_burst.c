/* libuv async DNS burst reference driver.
 *
 * Usage: uv_dns_burst --lookups N --port P [--timeout-ms T]
 *
 * Submits N concurrent raw UDP DNS A queries (one connected-style UDP socket
 * per query, matching anio.dns.submit_query) against a local mock resolver,
 * validates the A response and reports resolves/s plus per-query latency
 * percentiles. Output contract matches bench/anl/anio_dns_burst.anl:
 *
 *   BENCH_RESULT completed=... validated=... lookups=... elapsed_ns=...
 *                submit_ns=... p50_ns=... p99_ns=... max_ns=...
 */
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <inttypes.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <uv.h>

typedef struct {
  uv_udp_t udp;
  uv_udp_send_t send_req;
  char qbuf[64];
  size_t qlen;
  uint16_t id;
  char rbuf[512];
  uint64_t submit_ns;
  int done;
} dns_req_t;

static uv_loop_t g_loop;
static dns_req_t *g_reqs;
static uint64_t *g_latencies;
static uint64_t g_lookups;
static uint64_t g_completed;
static uint64_t g_validated;
static int g_done;
static uint64_t g_start_ns;
static uint64_t g_submit_end_ns;
static uint64_t g_end_ns;
static struct sockaddr_in g_resolver;

static uint64_t monotonic_ns(void) {
  struct timespec ts;
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
    perror("clock_gettime");
    exit(1);
  }
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void fatal_uv(const char *what, int status) {
  fprintf(stderr, "uv_dns_burst: %s: %s (%d)\n", what, uv_strerror(status),
          status);
  exit(1);
}

static void fatal_msg(const char *what) {
  fprintf(stderr, "uv_dns_burst: %s\n", what);
  exit(1);
}

static size_t build_query(char *buf, uint16_t id, uint64_t index) {
  char host[48];
  snprintf(host, sizeof(host), "h%" PRIu64 ".test", index);
  size_t pos = 0;
  buf[pos++] = (char)((id >> 8) & 0xff);
  buf[pos++] = (char)(id & 0xff);
  buf[pos++] = 0x01; /* RD=1 */
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01; /* QDCOUNT=1 */
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  const char *label = host;
  const char *dot = strchr(host, '.');
  while (dot != NULL) {
    size_t llen = (size_t)(dot - label);
    buf[pos++] = (char)llen;
    memcpy(buf + pos, label, llen);
    pos += llen;
    label = dot + 1;
    dot = strchr(label, '.');
  }
  size_t llen = strlen(label);
  buf[pos++] = (char)llen;
  memcpy(buf + pos, label, llen);
  pos += llen;
  buf[pos++] = 0x00;
  buf[pos++] = 0x00;
  buf[pos++] = 0x01; /* QTYPE A */
  buf[pos++] = 0x00;
  buf[pos++] = 0x01; /* QCLASS IN */
  return pos;
}

static int validate_response(const char *resp, ssize_t n, uint16_t id) {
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
  while (pos < (size_t)n) {
    unsigned char len = (unsigned char)resp[pos];
    if (len == 0) {
      pos++;
      break;
    }
    if (len & 0xC0)
      return 0;
    pos += 1 + len;
    if (pos > (size_t)n)
      return 0;
  }
  if (pos + 4 > (size_t)n)
    return 0;
  uint16_t qtype = (uint16_t)(((unsigned char)resp[pos] << 8) |
                              (unsigned char)resp[pos + 1]);
  uint16_t qclass = (uint16_t)(((unsigned char)resp[pos + 2] << 8) |
                               (unsigned char)resp[pos + 3]);
  if (qtype != 1 || qclass != 1)
    return 0;
  pos += 4;
  if (pos + 16 > (size_t)n)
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
  if (pos + 16 != (size_t)n)
    return 0;
  return 1;
}

static void send_cb(uv_udp_send_t *req, int status) {
  (void)req;
  if (status < 0) {
    if (g_done && status == UV_ECANCELED)
      return;
    fatal_uv("uv_udp_send", status);
  }
}

static void alloc_cb(uv_handle_t *handle, size_t suggested_size,
                     uv_buf_t *buf) {
  (void)suggested_size;
  dns_req_t *r = (dns_req_t *)handle->data;
  buf->base = r->rbuf;
  buf->len = sizeof(r->rbuf);
}

static void recv_cb(uv_udp_t *handle, ssize_t nread, const uv_buf_t *buf,
                    const struct sockaddr *addr, unsigned flags) {
  (void)buf;
  (void)addr;
  (void)flags;
  dns_req_t *r = (dns_req_t *)handle->data;
  if (nread < 0) {
    if (g_done && (nread == UV_EOF || nread == UV_ECANCELED))
      return;
    fatal_uv("query read", (int)nread);
  }
  if (nread == 0 && addr == NULL)
    return;
  if (r->done)
    return;
  uint64_t now = monotonic_ns();
  if (!validate_response(buf->base, nread, r->id)) {
    char detail[256];
    size_t copy = (size_t)nread < 200 ? (size_t)nread : 200;
    for (size_t i = 0; i < copy; i++)
      detail[i] = buf->base[i];
    detail[copy] = '\0';
    fprintf(stderr, "uv_dns_burst: invalid response nread=%zd id=%u\n", nread,
            (unsigned)r->id);
    exit(1);
  }
  r->done = 1;
  r->submit_ns = now > r->submit_ns ? now - r->submit_ns : 0;
  g_latencies[g_completed] = r->submit_ns;
  g_completed++;
  g_validated++;
  uv_udp_recv_stop(handle);
  if (g_completed == g_lookups) {
    g_done = 1;
    g_end_ns = now;
    uv_stop(&g_loop);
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
    fprintf(stderr, "uv_dns_burst: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_dns_burst: invalid value for %s: %s\n", name, text);
    exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t lookups = 1000;
  uint64_t port = 0;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--lookups") == 0 && i + 1 < argc) {
      lookups = parse_u64_arg(argv[++i], "--lookups");
    } else if (strcmp(argv[i], "--port") == 0 && i + 1 < argc) {
      port = parse_u64_arg(argv[++i], "--port");
    } else if (strcmp(argv[i], "--timeout-ms") == 0 && i + 1 < argc) {
      (void)parse_u64_arg(argv[++i], "--timeout-ms");
    } else {
      fprintf(stderr, "uv_dns_burst: unknown argument: %s\n", argv[i]);
      fprintf(stderr, "usage: %s --lookups N --port P [--timeout-ms T]\n",
              argv[0]);
      return 2;
    }
  }
  if (lookups == 0 || lookups > 4000 || port == 0 || port > 65535) {
    fprintf(stderr, "uv_dns_burst: invalid benchmark parameters\n");
    return 2;
  }

  int rc = uv_ip4_addr("127.0.0.1", (int)port, &g_resolver);
  if (rc < 0)
    fatal_uv("uv_ip4_addr", rc);
  rc = uv_loop_init(&g_loop);
  if (rc < 0) {
    fprintf(stderr, "uv_dns_burst: uv_loop_init: %s\n", uv_strerror(rc));
    return 1;
  }
  g_lookups = lookups;
  g_reqs = (dns_req_t *)calloc((size_t)lookups, sizeof(dns_req_t));
  g_latencies = (uint64_t *)calloc((size_t)lookups, sizeof(uint64_t));
  if (g_reqs == NULL || g_latencies == NULL) {
    fprintf(stderr, "uv_dns_burst: out of memory\n");
    return 1;
  }
  struct sockaddr_in any_addr;
  rc = uv_ip4_addr("127.0.0.1", 0, &any_addr);
  if (rc < 0)
    fatal_uv("uv_ip4_addr(bind)", rc);

  g_start_ns = monotonic_ns();
  for (uint64_t i = 0; i < lookups; i++) {
    dns_req_t *r = &g_reqs[i];
    r->id = (uint16_t)((i + 1) & 0xffff);
    if (r->id == 0)
      r->id = 1;
    r->qlen = build_query(r->qbuf, r->id, i);
    rc = uv_udp_init(&g_loop, &r->udp);
    if (rc < 0)
      fatal_uv("uv_udp_init", rc);
    r->udp.data = r;
    r->send_req.data = r;
    rc = uv_udp_bind(&r->udp, (const struct sockaddr *)&any_addr, 0);
    if (rc < 0)
      fatal_uv("uv_udp_bind", rc);
    rc = uv_udp_recv_start(&r->udp, alloc_cb, recv_cb);
    if (rc < 0)
      fatal_uv("uv_udp_recv_start", rc);
    uv_buf_t buf = uv_buf_init(r->qbuf, (unsigned int)r->qlen);
    r->submit_ns = monotonic_ns();
    rc = uv_udp_send(&r->send_req, &r->udp, &buf, 1,
                     (const struct sockaddr *)&g_resolver, send_cb);
    if (rc < 0)
      fatal_uv("uv_udp_send", rc);
  }
  g_submit_end_ns = monotonic_ns();

  uv_run(&g_loop, UV_RUN_DEFAULT);

  if (g_completed != lookups || g_validated != lookups) {
    fprintf(stderr,
            "uv_dns_burst: incomplete run completed=%" PRIu64
            " validated=%" PRIu64 " lookups=%" PRIu64 "\n",
            g_completed, g_validated, lookups);
    return 1;
  }
  uint64_t elapsed_ns = g_end_ns - g_start_ns;
  uint64_t submit_ns = g_submit_end_ns - g_start_ns;
  uint64_t max_latency = 0;
  for (uint64_t i = 0; i < lookups; i++)
    if (g_latencies[i] > max_latency)
      max_latency = g_latencies[i];
  qsort(g_latencies, (size_t)lookups, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, (size_t)lookups, 50);
  uint64_t p99 = percentile(g_latencies, (size_t)lookups, 99);

  printf("BENCH_RESULT completed=%" PRIu64 " validated=%" PRIu64
         " lookups=%" PRIu64 " elapsed_ns=%" PRIu64 " submit_ns=%" PRIu64
         " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
         g_completed, g_validated, lookups, elapsed_ns, submit_ns, p50, p99,
         max_latency);
  fflush(stdout);

  for (uint64_t i = 0; i < lookups; i++)
    uv_close((uv_handle_t *)&g_reqs[i].udp, NULL);
  uv_run(&g_loop, UV_RUN_DEFAULT);
  uv_loop_close(&g_loop);
  free(g_reqs);
  free(g_latencies);
  return 0;
}
