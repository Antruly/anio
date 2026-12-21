/* libuv loopback UDP echo reference driver.
 *
 * Usage: uv_udp_echo [--connections N] [--messages M] [--payload BYTES]
 *
 * A single libuv loop owns N loopback client/server UDP socket pairs. Each
 * client keeps one payload-sized datagram in flight; the server echoes each
 * datagram back to its sender; the client records send->receive RTT.
 *
 * Output line:
 *   BENCH_RESULT completed=... connections=... messages=... payload=...
 *                elapsed_ns=... p50_ns=... p99_ns=... max_ns=...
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

typedef struct client_s client_t;
typedef struct server_s server_t;

struct client_s {
  uv_udp_t udp;
  uv_udp_send_t send_req;
  struct sockaddr_in dest;
  char *rbuf;
  size_t index;
  uint64_t sent;
  uint64_t send_ts_ns;
  int write_inflight;
  int pending_send;
};

struct server_s {
  uv_udp_t udp;
  uv_udp_send_t send_req;
  char *rbuf;
  char *wbuf;
  char *wbuf2;
  char *active_buf;
  struct sockaddr_in peer;
  size_t pending_len;
  int write_inflight;
  int has_pending;
};

static uv_loop_t g_loop;
static client_t *g_clients;
static server_t *g_servers;
static char *g_payload;
static uint64_t *g_latencies;
static size_t g_conns;
static uint64_t g_messages;
static size_t g_payload_size;
static uint64_t g_total_messages;
static uint64_t g_completed;
static size_t g_latency_count;
static int g_done;
static uint64_t g_start_ns;
static uint64_t g_end_ns;

static uint64_t monotonic_ns(void) {
  struct timespec ts;
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
    perror("clock_gettime");
    exit(1);
  }
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void fatal_uv(const char *what, int status) {
  fprintf(stderr, "uv_udp_echo: %s: %s (%d)\n", what, uv_strerror(status),
          status);
  exit(1);
}

static void fatal_msg(const char *what) {
  fprintf(stderr, "uv_udp_echo: %s\n", what);
  exit(1);
}

static void on_client_send(uv_udp_send_t *req, int status);

static void client_send_next(client_t *c) {
  if (g_done)
    return;
  if (c->write_inflight) {
    c->pending_send = 1;
    return;
  }
  if (c->sent >= g_messages)
    return;
  uv_buf_t buf = uv_buf_init(g_payload, (unsigned int)g_payload_size);
  c->write_inflight = 1;
  c->send_ts_ns = monotonic_ns();
  c->sent++;
  int rc = uv_udp_send(&c->send_req, &c->udp, &buf, 1,
                       (const struct sockaddr *)&c->dest, on_client_send);
  if (rc < 0)
    fatal_uv("uv_udp_send(client)", rc);
}

static void on_client_send(uv_udp_send_t *req, int status) {
  client_t *c = (client_t *)req->data;
  if (status < 0) {
    if (g_done && status == UV_ECANCELED)
      return;
    fatal_uv("client send callback", status);
  }
  c->write_inflight = 0;
  if (c->pending_send && !g_done) {
    c->pending_send = 0;
    client_send_next(c);
  }
}

static void client_alloc_cb(uv_handle_t *handle, size_t suggested_size,
                            uv_buf_t *buf) {
  (void)suggested_size;
  client_t *c = (client_t *)handle->data;
  buf->base = c->rbuf;
  buf->len = g_payload_size;
}

static void client_recv_cb(uv_udp_t *handle, ssize_t nread,
                           const uv_buf_t *buf, const struct sockaddr *addr,
                           unsigned flags) {
  (void)handle;
  (void)buf;
  (void)addr;
  (void)flags;
  client_t *c = (client_t *)handle->data;
  if (nread < 0) {
    if (g_done && (nread == UV_EOF || nread == UV_ECANCELED))
      return;
    fatal_uv("client read", (int)nread);
  }
  if (nread == 0 && addr == NULL)
    return;
  if ((size_t)nread != g_payload_size)
    fatal_msg("client received unexpected datagram size");
  if (c == NULL)
    fatal_msg("client handle without data");
  uint64_t now = monotonic_ns();
  uint64_t latency = now > c->send_ts_ns ? now - c->send_ts_ns : 0;
  if (g_latency_count >= g_total_messages)
    fatal_msg("latency sample overflow");
  g_latencies[g_latency_count++] = latency;
  g_completed++;
  if (c->sent < g_messages)
    client_send_next(c);
  if (g_completed == g_total_messages) {
    g_done = 1;
    g_end_ns = now;
    uv_stop(&g_loop);
  }
}

static void on_server_send(uv_udp_send_t *req, int status);

static void server_send_buffer(server_t *s, char *buf) {
  if (g_done)
    return;
  uv_buf_t out = uv_buf_init(buf, (unsigned int)g_payload_size);
  s->active_buf = buf;
  s->write_inflight = 1;
  int rc = uv_udp_send(&s->send_req, &s->udp, &out, 1,
                       (const struct sockaddr *)&s->peer, on_server_send);
  if (rc < 0)
    fatal_uv("uv_udp_send(server)", rc);
}

static void on_server_send(uv_udp_send_t *req, int status) {
  server_t *s = (server_t *)req->data;
  if (status < 0) {
    if (g_done && status == UV_ECANCELED)
      return;
    fatal_uv("server send callback", status);
  }
  s->write_inflight = 0;
  if (s->has_pending && !g_done) {
    s->has_pending = 0;
    memcpy(s->wbuf, s->wbuf2, g_payload_size);
    server_send_buffer(s, s->wbuf);
  }
}

static void server_alloc_cb(uv_handle_t *handle, size_t suggested_size,
                            uv_buf_t *buf) {
  (void)suggested_size;
  server_t *s = (server_t *)handle->data;
  buf->base = s->rbuf;
  buf->len = g_payload_size;
}

static void server_recv_cb(uv_udp_t *handle, ssize_t nread,
                           const uv_buf_t *buf, const struct sockaddr *addr,
                           unsigned flags) {
  server_t *s = (server_t *)handle->data;
  if (nread < 0) {
    if (g_done && (nread == UV_EOF || nread == UV_ECANCELED))
      return;
    fatal_uv("server read", (int)nread);
  }
  if (nread == 0 && addr == NULL)
    return;
  if (addr == NULL)
    fatal_msg("server received datagram without source address");
  if ((size_t)nread != g_payload_size || (flags & UV_UDP_PARTIAL))
    fatal_msg("server received unexpected datagram size");
  if (addr->sa_family != AF_INET)
    fatal_msg("server received non-IPv4 source address");
  memcpy(&s->peer, addr, sizeof(struct sockaddr_in));
  if (!s->write_inflight) {
    memcpy(s->wbuf, buf->base, g_payload_size);
    server_send_buffer(s, s->wbuf);
  } else {
    memcpy(s->wbuf2, buf->base, g_payload_size);
    s->has_pending = 1;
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
    fprintf(stderr, "uv_udp_echo: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_udp_echo: invalid value for %s: %s\n", name, text);
    exit(2);
  }
  return (uint64_t)v;
}

int main(int argc, char **argv) {
  uint64_t conns = 1;
  uint64_t messages = 100;
  uint64_t payload = 64;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--connections") == 0 && i + 1 < argc) {
      conns = parse_u64_arg(argv[++i], "--connections");
    } else if (strcmp(argv[i], "--messages") == 0 && i + 1 < argc) {
      messages = parse_u64_arg(argv[++i], "--messages");
    } else if (strcmp(argv[i], "--payload") == 0 && i + 1 < argc) {
      payload = parse_u64_arg(argv[++i], "--payload");
    } else {
      fprintf(stderr,
              "uv_udp_echo: unknown argument: %s\n"
              "usage: %s [--connections N] [--messages M] [--payload BYTES]\n",
              argv[i], argv[0]);
      return 2;
    }
  }
  if (conns == 0 || messages == 0 || payload == 0 || payload > 60000 ||
      conns > 4096) {
    fprintf(stderr, "uv_udp_echo: invalid benchmark parameters\n");
    return 2;
  }

  g_conns = (size_t)conns;
  g_messages = messages;
  g_payload_size = (size_t)payload;
  g_total_messages = conns * messages;
  g_latencies = (uint64_t *)calloc((size_t)g_total_messages,
                                   sizeof(uint64_t));
  g_payload = (char *)malloc(g_payload_size);
  g_clients = (client_t *)calloc(g_conns, sizeof(client_t));
  g_servers = (server_t *)calloc(g_conns, sizeof(server_t));
  if (g_latencies == NULL || g_payload == NULL || g_clients == NULL ||
      g_servers == NULL) {
    fprintf(stderr, "uv_udp_echo: out of memory\n");
    return 1;
  }
  memset(g_payload, 'a', g_payload_size);

  int rc = uv_loop_init(&g_loop);
  if (rc < 0) {
    fprintf(stderr, "uv_udp_echo: uv_loop_init: %s\n", uv_strerror(rc));
    return 1;
  }

  struct sockaddr_in bind_addr;
  rc = uv_ip4_addr("127.0.0.1", 0, &bind_addr);
  if (rc < 0)
    fatal_uv("uv_ip4_addr", rc);

  for (size_t i = 0; i < g_conns; i++) {
    server_t *s = &g_servers[i];
    s->rbuf = (char *)malloc(g_payload_size);
    s->wbuf = (char *)malloc(g_payload_size);
    s->wbuf2 = (char *)malloc(g_payload_size);
    if (s->rbuf == NULL || s->wbuf == NULL || s->wbuf2 == NULL)
      fatal_msg("out of memory");
    s->udp.data = s;
    s->send_req.data = s;
    rc = uv_udp_init(&g_loop, &s->udp);
    if (rc < 0)
      fatal_uv("uv_udp_init(server)", rc);
    rc = uv_udp_bind(&s->udp, (const struct sockaddr *)&bind_addr, 0);
    if (rc < 0)
      fatal_uv("uv_udp_bind(server)", rc);
    struct sockaddr_in bound;
    int bound_len = (int)sizeof(bound);
    rc = uv_udp_getsockname(&s->udp, (struct sockaddr *)&bound, &bound_len);
    if (rc < 0)
      fatal_uv("uv_udp_getsockname(server)", rc);

    client_t *c = &g_clients[i];
    c->rbuf = (char *)malloc(g_payload_size);
    if (c->rbuf == NULL)
      fatal_msg("out of memory");
    c->index = i;
    c->udp.data = c;
    c->send_req.data = c;
    rc = uv_udp_init(&g_loop, &c->udp);
    if (rc < 0)
      fatal_uv("uv_udp_init(client)", rc);
    rc = uv_udp_bind(&c->udp, (const struct sockaddr *)&bind_addr, 0);
    if (rc < 0)
      fatal_uv("uv_udp_bind(client)", rc);
    rc = uv_ip4_addr("127.0.0.1", (int)ntohs(bound.sin_port), &c->dest);
    if (rc < 0)
      fatal_uv("uv_ip4_addr(client dest)", rc);
    rc = uv_udp_recv_start(&s->udp, server_alloc_cb, server_recv_cb);
    if (rc < 0)
      fatal_uv("uv_udp_recv_start(server)", rc);
    rc = uv_udp_recv_start(&c->udp, client_alloc_cb, client_recv_cb);
    if (rc < 0)
      fatal_uv("uv_udp_recv_start(client)", rc);
  }

  g_start_ns = monotonic_ns();
  for (size_t i = 0; i < g_conns; i++)
    client_send_next(&g_clients[i]);

  uv_run(&g_loop, UV_RUN_DEFAULT);

  if (!g_done || g_completed != g_total_messages) {
    fprintf(stderr, "uv_udp_echo: incomplete run: %" PRIu64 "/%" PRIu64 "\n",
            g_completed, g_total_messages);
    return 1;
  }
  uint64_t elapsed_ns = g_end_ns - g_start_ns;
  uint64_t max_latency = 0;
  for (size_t i = 0; i < g_latency_count; i++)
    if (g_latencies[i] > max_latency)
      max_latency = g_latencies[i];
  qsort(g_latencies, g_latency_count, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, g_latency_count, 50);
  uint64_t p99 = percentile(g_latencies, g_latency_count, 99);

  printf("BENCH_RESULT completed=%" PRIu64 " connections=%" PRIu64
         " messages=%" PRIu64 " payload=%" PRIu64 " elapsed_ns=%" PRIu64
         " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
         g_completed, conns, messages, payload, elapsed_ns, p50, p99,
         max_latency);
  fflush(stdout);

  for (size_t i = 0; i < g_conns; i++) {
    uv_udp_recv_stop(&g_servers[i].udp);
    uv_udp_recv_stop(&g_clients[i].udp);
    uv_close((uv_handle_t *)&g_servers[i].udp, NULL);
    uv_close((uv_handle_t *)&g_clients[i].udp, NULL);
  }
  uv_run(&g_loop, UV_RUN_DEFAULT);
  uv_loop_close(&g_loop);
  for (size_t i = 0; i < g_conns; i++) {
    free(g_servers[i].rbuf);
    free(g_servers[i].wbuf);
    free(g_servers[i].wbuf2);
    free(g_clients[i].rbuf);
  }
  free(g_clients);
  free(g_servers);
  free(g_payload);
  free(g_latencies);
  return 0;
}
