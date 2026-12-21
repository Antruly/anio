/* Asio loopback UDP echo reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_udp_echo [--connections N] [--messages M] [--payload BYTES]
 *
 * Same single-loop N client/server datagram-pair echo workload and output
 * contract as bench/ref/uv_udp_echo.c.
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
  std::fprintf(stderr, "asio_udp_echo: %s\n", msg.c_str());
  std::exit(1);
}

static void fatal_ec(const char *what, const asio_ec &ec) {
  fatal_msg(std::string(what) + ": " + ec.message());
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_udp_echo: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_udp_echo: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

struct ServerSession;
struct ClientSession;

struct SharedState {
  size_t conns = 0;
  uint64_t messages = 0;
  size_t payload_size = 0;
  uint64_t total_messages = 0;
  std::string payload;
  std::vector<uint64_t> latencies;
  size_t latency_count = 0;
  uint64_t completed = 0;
  bool started = false;
  bool done = false;
  uint64_t start_ns = 0;
  uint64_t end_ns = 0;
  asio::io_context *io = nullptr;
  std::vector<std::shared_ptr<ClientSession>> *clients = nullptr;
};

static SharedState g;

struct ServerSession : std::enable_shared_from_this<ServerSession> {
  udp::socket socket;
  udp::endpoint sender;
  std::vector<char> buf;

  ServerSession(udp::socket s, size_t payload_size)
      : socket(std::move(s)), buf(payload_size) {}

  void start() { receive_next(); }

  void receive_next() {
    auto self = shared_from_this();
    socket.async_receive_from(
        asio::buffer(buf.data(), g.payload_size), sender,
        [this, self](const asio_ec &ec, size_t n) {
          if (ec) {
            if (g.done)
              return;
            fatal_ec("server receive", ec);
          }
          if (n != g.payload_size)
            fatal_msg("server received unexpected datagram size");
          send_next(sender);
        });
  }

  void send_next(udp::endpoint peer) {
    auto self = shared_from_this();
    socket.async_send_to(
        asio::buffer(buf.data(), g.payload_size), peer,
        [this, self](const asio_ec &ec, size_t n) {
          (void)n;
          if (ec) {
            if (g.done)
              return;
            fatal_ec("server send", ec);
          }
          if (!g.done)
            receive_next();
        });
  }
};

struct ClientSession : std::enable_shared_from_this<ClientSession> {
  udp::socket socket;
  udp::endpoint server;
  udp::endpoint sender;
  std::vector<char> buf;
  uint64_t sent = 0;
  uint64_t send_ts_ns = 0;
  bool send_inflight = false;
  bool pending_send = false;

  ClientSession(udp::socket s, const udp::endpoint &srv, size_t payload_size)
      : socket(std::move(s)), server(srv), buf(payload_size) {}

  void start() { receive_next(); }

  void receive_next() {
    if (g.done)
      return;
    auto self = shared_from_this();
    socket.async_receive_from(
        asio::buffer(buf.data(), g.payload_size), sender,
        [this, self](const asio_ec &ec, size_t n) {
          if (ec) {
            if (g.done)
              return;
            fatal_ec("client receive", ec);
          }
          if (n != g.payload_size)
            fatal_msg("client received unexpected datagram size");
          uint64_t now = monotonic_ns();
          uint64_t latency = now > send_ts_ns ? now - send_ts_ns : 0;
          if (g.latency_count >= g.total_messages)
            fatal_msg("latency sample overflow");
          g.latencies[g.latency_count++] = latency;
          g.completed++;
          if (g.completed == g.total_messages) {
            g.done = true;
            g.end_ns = now;
            g.io->stop();
            return;
          }
          if (sent < g.messages)
            send_next();
          receive_next();
        });
  }

  void send_next() {
    if (g.done || sent >= g.messages)
      return;
    if (send_inflight) {
      pending_send = true;
      return;
    }
    auto self = shared_from_this();
    send_inflight = true;
    send_ts_ns = monotonic_ns();
    sent++;
    socket.async_send_to(
        asio::buffer(g.payload.data(), g.payload_size), server,
        [this, self](const asio_ec &ec, size_t n) {
          (void)n;
          if (ec) {
            if (g.done)
              return;
            fatal_ec("client send", ec);
          }
          send_inflight = false;
          if (pending_send && !g.done) {
            pending_send = false;
            send_next();
          }
        });
  }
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

int main(int argc, char **argv) {
  uint64_t conns = 1;
  uint64_t messages = 100;
  uint64_t payload = 64;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--connections") == 0 && i + 1 < argc) {
      conns = parse_u64_arg(argv[++i], "--connections");
    } else if (std::strcmp(argv[i], "--messages") == 0 && i + 1 < argc) {
      messages = parse_u64_arg(argv[++i], "--messages");
    } else if (std::strcmp(argv[i], "--payload") == 0 && i + 1 < argc) {
      payload = parse_u64_arg(argv[++i], "--payload");
    } else {
      std::fprintf(stderr,
                   "asio_udp_echo: unknown argument: %s\n"
                   "usage: %s [--connections N] [--messages M] "
                   "[--payload BYTES]\n",
                   argv[i], argv[0]);
      return 2;
    }
  }
  if (conns == 0 || messages == 0 || payload == 0 || payload > 60000 ||
      conns > 4096) {
    std::fprintf(stderr, "asio_udp_echo: invalid benchmark parameters\n");
    return 2;
  }

  g.conns = (size_t)conns;
  g.messages = messages;
  g.payload_size = (size_t)payload;
  g.total_messages = conns * messages;
  g.payload.assign(g.payload_size, 'a');
  g.latencies.assign((size_t)g.total_messages, 0);

  std::vector<std::shared_ptr<ClientSession>> clients;
  std::vector<std::shared_ptr<ServerSession>> servers;
  asio::io_context io;
  g.io = &io;
  g.clients = &clients;

  udp::endpoint any_v4(asio::ip::address_v4::loopback(), 0);
  for (size_t i = 0; i < g.conns; i++) {
    udp::socket srv_sock(io, any_v4);
    uint16_t port = srv_sock.local_endpoint().port();
    auto srv = std::make_shared<ServerSession>(std::move(srv_sock),
                                                 g.payload_size);
    servers.push_back(srv);
    srv->start();

    udp::socket cli_sock(io, any_v4);
    auto cli = std::make_shared<ClientSession>(
        std::move(cli_sock),
        udp::endpoint(asio::ip::address_v4::loopback(), port), g.payload_size);
    clients.push_back(cli);
    cli->start();
  }

  g.started = true;
  g.start_ns = monotonic_ns();
  for (auto &c : clients)
    c->send_next();

  io.run();

  if (!g.done || g.completed != g.total_messages) {
    std::fprintf(stderr, "asio_udp_echo: incomplete run: %" PRIu64 "/%" PRIu64
                         "\n",
                 g.completed, g.total_messages);
    return 1;
  }
  uint64_t elapsed_ns = g.end_ns - g.start_ns;
  uint64_t max_latency = 0;
  for (size_t i = 0; i < g.latency_count; i++)
    if (g.latencies[i] > max_latency)
      max_latency = g.latencies[i];
  std::sort(g.latencies.begin(),
            g.latencies.begin() + (std::ptrdiff_t)g.latency_count);
  uint64_t p50 = percentile(g.latencies, 50);
  uint64_t p99 = percentile(g.latencies, 99);

  std::printf("BENCH_RESULT completed=%" PRIu64 " connections=%" PRIu64
              " messages=%" PRIu64 " payload=%" PRIu64 " elapsed_ns=%" PRIu64
              " p50_ns=%" PRIu64 " p99_ns=%" PRIu64 " max_ns=%" PRIu64 "\n",
              g.completed, conns, messages, payload, elapsed_ns, p50, p99,
              max_latency);
  std::fflush(stdout);

  asio_ec close_ec;
  for (auto &c : clients)
    c->socket.close(close_ec);
  for (auto &s : servers)
    s->socket.close(close_ec);
  clients.clear();
  servers.clear();
  return 0;
}
