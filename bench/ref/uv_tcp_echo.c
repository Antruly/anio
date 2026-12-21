/* libuv loopback TCP echo reference driver.
 *
 * Usage: uv_tcp_echo [--connections N] [--messages M] [--payload BYTES]
 *
 * A single libuv loop owns an echo server (one listener + N accepted server
 * streams) and N client streams on 127.0.0.1. Each client keeps exactly one
 * payload-sized message in flight; the server accumulates each payload and
 * echoes it back, and the client records send->full-receive RTT. All sockets
 * are non-blocking and driven by libuv's epoll backend.
 *
 * Output line:
 *   BENCH_RESULT completed=... connections=... messages=... payload=...
 *                elapsed_ns=... p50_ns=... p99_ns=... max_ns=...
 */
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <uv.h>

typedef struct client_s client_t;
typedef struct server_s server_t;

struct client_s {
  uv_tcp_t tcp;
  uv_connect_t connect_req;
  uv_write_t write_req;
  char *rbuf;
  size_t id;
  int connected;
  int write_inflight;
  int pending_send;
  uint64_t sent;
  uint64_t recv_progress;
  uint64_t send_ts_ns;
};

struct server_s {
  uv_tcp_t tcp;
  uv_write_t write_req;
  char *rbuf;
  char *wbuf;
  size_t progress;
  int writing;
  int pending_ready;
};

static uv_loop_t g_loop;
static uv_tcp_t g_listener;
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
static size_t g_connected_clients;
static size_t g_accepted_servers;
static int g_started;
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
  fprintf(stderr, "uv_tcp_echo: %s: %s (%d)\n", what,
          uv_strerror(status), status);
  exit(1);
}

static void fatal_msg(const char *what) {
  fprintf(stderr, "uv_tcp_echo: %s\n", what);
  exit(1);
}

static void client_send_next(client_t *c);

static void maybe_start(void) {
  if (g_started || g_connected_clients != g_conns ||
      g_accepted_servers != g_conns)
    return;
  g_started = 1;
  g_start_ns = monotonic_ns();
  for (size_t i = 0; i < g_conns; i++)
    client_send_next(&g_clients[i]);
}

static void on_client_write(uv_write_t *req, int status) {
  client_t *c = (client_t *)req->data;
  if (status < 0) {
    if (g_done && status == UV_ECANCELED)
      return;
    fatal_uv("client write", status);
  }
  c->write_inflight = 0;
  if (c->pending_send && !g_done) {
    c->pending_send = 0;
    client_send_next(c);
  }
}

static void client_send_next(client_t *c) {
  if (c->write_inflight) {
    c->pending_send = 1;
    return;
  }
  if (c->sent >= g_messages || g_done)
    return;
  /* g_payload is immutable and shared by every in-flight client write. */
  uv_buf_t buf = uv_buf_init(g_payload, (unsigned int)g_payload_size);
  c->write_inflight = 1;
  c->send_ts_ns = monotonic_ns();
  c->sent++;
  int rc = uv_write(&c->write_req, (uv_stream_t *)&c->tcp, &buf, 1,
                    on_client_write);
  if (rc < 0)
    fatal_uv("uv_write(client)", rc);
}

static void client_alloc_cb(uv_handle_t *handle, size_t suggested_size,
                            uv_buf_t *buf) {
  (void)suggested_size;
  client_t *c = (client_t *)handle->data;
  uint64_t remaining = g_payload_size - c->recv_progress;
  if (remaining == 0)
    remaining = 1;
  buf->base = c->rbuf;
  buf->len = (size_t)remaining;
}

static void client_read_cb(uv_stream_t *stream, ssize_t nread,
                           const uv_buf_t *buf) {
  (void)buf;
  client_t *c = (client_t *)stream->data;
  if (nread < 0) {
    if (g_done && (nread == UV_EOF || nread == UV_ECANCELED))
      return;
    fatal_uv("client read", (int)nread);
  }
  if (nread == 0 || g_done)
    return;

  c->recv_progress += (uint64_t)nread;
  if (c->recv_progress < g_payload_size)
    return;
  if (c->recv_progress != g_payload_size)
    fatal_msg("client received more bytes than the payload size");

  uint64_t now = monotonic_ns();
  uint64_t latency = now > c->send_ts_ns ? now - c->send_ts_ns : 0;
  if (g_latency_count >= g_total_messages)
    fatal_msg("latency sample overflow");
  g_latencies[g_latency_count++] = latency;
  c->recv_progress = 0;
  g_completed++;
  if (c->sent < g_messages)
    client_send_next(c);
  if (g_completed == g_total_messages) {
    g_done = 1;
    g_end_ns = now;
    uv_stop(&g_loop);
  }
}

static void on_connect(uv_connect_t *req, int status) {
  client_t *c = (client_t *)req->data;
  if (status < 0)
    fatal_uv("uv_tcp_connect", status);
  c->connected = 1;
  int rc = uv_read_start((uv_stream_t *)&c->tcp, client_alloc_cb,
                         client_read_cb);
  if (rc < 0)
    fatal_uv("uv_read_start(client)", rc);
  g_connected_clients++;
  maybe_start();
}

static void on_client_alloc_close(uv_handle_t *handle) { (void)handle; }

static void server_alloc_cb(uv_handle_t *handle, size_t suggested_size,
                            uv_buf_t *buf) {
  (void)suggested_size;
  server_t *s = (server_t *)handle->data;
  size_t remaining = g_payload_size - s->progress;
  buf->base = s->rbuf + s->progress;
  buf->len = remaining;
}

static void on_server_write(uv_write_t *req, int status) {
  server_t *s = (server_t *)req->data;
  if (status < 0) {
    if (g_done && status == UV_ECANCELED)
      return;
    fatal_uv("server write", status);
  }
  s->writing = 0;
  if (s->pending_ready && !g_done) {
    s->pending_ready = 0;
    memcpy(s->wbuf, s->rbuf, g_payload_size);
    uv_buf_t buf = uv_buf_init(s->wbuf, (unsigned int)g_payload_size);
    s->writing = 1;
    int rc = uv_write(&s->write_req, (uv_stream_t *)&s->tcp, &buf, 1,
                      on_server_write);
    if (rc < 0)
      fatal_uv("uv_write(server)", rc);
  }
}

static void server_read_cb(uv_stream_t *stream, ssize_t nread,
                           const uv_buf_t *buf) {
  (void)buf;
  server_t *s = (server_t *)stream->data;
  if (nread < 0) {
    if (g_done && (nread == UV_EOF || nread == UV_ECANCELED))
      return;
    fatal_uv("server read", (int)nread);
  }
  if (nread == 0 || g_done)
    return;

  if (s->progress + (size_t)nread > g_payload_size)
    fatal_msg("server received more bytes than the payload size");
  s->progress += (size_t)nread;
  if (s->progress < g_payload_size)
    return;

  s->progress = 0;
  if (!s->writing) {
    memcpy(s->wbuf, s->rbuf, g_payload_size);
    uv_buf_t out = uv_buf_init(s->wbuf, (unsigned int)g_payload_size);
    s->writing = 1;
    int rc = uv_write(&s->write_req, (uv_stream_t *)&s->tcp, &out, 1,
                      on_server_write);
    if (rc < 0)
      fatal_uv("uv_write(server)", rc);
  } else {
    s->pending_ready = 1;
  }
}

static void on_connection(uv_stream_t *server, int status) {
  (void)server;
  if (status < 0)
    fatal_uv("uv_listen connection", status);
  if (g_accepted_servers >= g_conns)
    fatal_msg("more connections accepted than expected");
  size_t index = g_accepted_servers++;
  server_t *s = &g_servers[index];
  s->tcp.data = s;
  s->write_req.data = s;
  int rc = uv_tcp_init(&g_loop, &s->tcp);
  if (rc < 0)
    fatal_uv("uv_tcp_init(server)", rc);
  rc = uv_accept((uv_stream_t *)&g_listener, (uv_stream_t *)&s->tcp);
  if (rc < 0)
    fatal_uv("uv_accept", rc);
  rc = uv_read_start((uv_stream_t *)&s->tcp, server_alloc_cb, server_read_cb);
  if (rc < 0)
    fatal_uv("uv_read_start(server)", rc);
  maybe_start();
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
    fprintf(stderr, "uv_tcp_echo: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_tcp_echo: invalid value for %s: %s\n", name, text);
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
              "uv_tcp_echo: unknown argument: %s\n"
              "usage: %s [--connections N] [--messages M] [--payload BYTES]\n",
              argv[i], argv[0]);
      return 2;
    }
  }
  if (conns == 0 || messages == 0 || payload == 0 || payload > 1048576 ||
      conns > 65536) {
    fprintf(stderr, "uv_tcp_echo: invalid benchmark parameters\n");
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
    fprintf(stderr, "uv_tcp_echo: out of memory\n");
    return 1;
  }
  memset(g_payload, 'a', g_payload_size);
  for (size_t i = 0; i < g_conns; i++) {
    g_clients[i].rbuf = (char *)malloc(g_payload_size);
    g_servers[i].rbuf = (char *)malloc(g_payload_size + 1);
    g_servers[i].wbuf = (char *)malloc(g_payload_size);
    if (g_clients[i].rbuf == NULL || g_servers[i].rbuf == NULL ||
        g_servers[i].wbuf == NULL) {
      fprintf(stderr, "uv_tcp_echo: out of memory\n");
      return 1;
    }
  }

  int rc = uv_loop_init(&g_loop);
  if (rc < 0) {
    fprintf(stderr, "uv_tcp_echo: uv_loop_init: %s\n", uv_strerror(rc));
    return 1;
  }

  struct sockaddr_in bind_addr;
  rc = uv_ip4_addr("127.0.0.1", 0, &bind_addr);
  if (rc < 0)
    fatal_uv("uv_ip4_addr", rc);
  g_listener.data = &g_loop;
  rc = uv_tcp_init(&g_loop, &g_listener);
  if (rc < 0)
    fatal_uv("uv_tcp_init(listener)", rc);
  rc = uv_tcp_bind(&g_listener, (const struct sockaddr *)&bind_addr, 0);
  if (rc < 0)
    fatal_uv("uv_tcp_bind", rc);
  rc = uv_listen((uv_stream_t *)&g_listener, 1024, on_connection);
  if (rc < 0)
    fatal_uv("uv_listen", rc);

  struct sockaddr_in bound_addr;
  int bound_len = (int)sizeof(bound_addr);
  rc = uv_tcp_getsockname(&g_listener, (struct sockaddr *)&bound_addr,
                          &bound_len);
  if (rc < 0)
    fatal_uv("uv_tcp_getsockname", rc);
  uint16_t port = ntohs(bound_addr.sin_port);

  struct sockaddr_in connect_addr;
  rc = uv_ip4_addr("127.0.0.1", (int)port, &connect_addr);
  if (rc < 0)
    fatal_uv("uv_ip4_addr(connect)", rc);

  for (size_t i = 0; i < g_conns; i++) {
    client_t *c = &g_clients[i];
    c->id = i;
    c->tcp.data = c;
    c->connect_req.data = c;
    c->write_req.data = c;
    rc = uv_tcp_init(&g_loop, &c->tcp);
    if (rc < 0)
      fatal_uv("uv_tcp_init(client)", rc);
    rc = uv_tcp_connect(&c->connect_req, &c->tcp,
                        (const struct sockaddr *)&connect_addr, on_connect);
    if (rc < 0)
      fatal_uv("uv_tcp_connect", rc);
  }

  uv_run(&g_loop, UV_RUN_DEFAULT);

  if (!g_done || g_completed != g_total_messages) {
    fprintf(stderr, "uv_tcp_echo: incomplete run: %" PRIu64 "/%" PRIu64 "\n",
            g_completed, g_total_messages);
    return 1;
  }
  uint64_t elapsed_ns = g_end_ns - g_start_ns;
  uint64_t max_latency = 0;
  for (size_t i = 0; i < g_latency_count; i++) {
    if (g_latencies[i] > max_latency)
      max_latency = g_latencies[i];
  }
  qsort(g_latencies, g_latency_count, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, g_latency_count, 50);
  uint64_t p99 = percentile(g_latencies, g_latency_count, 99);

  printf("BENCH_RESULT completed=%" PRIu64 " connections=%" PRIu64
         " messages=%" PRIu64 " payload=%" PRIu64 " elapsed_ns=%" PRIu64
         " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
         g_completed, conns, messages, payload, elapsed_ns, p50, p99,
         max_latency);
  fflush(stdout);

  uv_close((uv_handle_t *)&g_listener, NULL);
  for (size_t i = 0; i < g_conns; i++) {
    uv_close((uv_handle_t *)&g_clients[i].tcp, NULL);
    uv_close((uv_handle_t *)&g_servers[i].tcp, on_client_alloc_close);
  }
  uv_run(&g_loop, UV_RUN_DEFAULT);
  uv_loop_close(&g_loop);
  for (size_t i = 0; i < g_conns; i++) {
    free(g_clients[i].rbuf);
    free(g_servers[i].rbuf);
    free(g_servers[i].wbuf);
  }
  free(g_clients);
  free(g_servers);
  free(g_payload);
  free(g_latencies);
  return 0;
}
