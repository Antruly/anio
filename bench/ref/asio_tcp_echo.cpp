/* Asio loopback TCP echo reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_tcp_echo [--connections N] [--messages M] [--payload BYTES]
 *
 * Same single-loop server+client workload and output contract as
 * bench/ref/uv_tcp_echo.c.
 */
#include <algorithm>
#include <chrono>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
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

using tcp = asio::ip::tcp;

static uint64_t monotonic_ns() {
  using namespace std::chrono;
  return (uint64_t)duration_cast<nanoseconds>(
             steady_clock::now().time_since_epoch())
      .count();
}

static void fatal_msg(const std::string &msg) {
  std::fprintf(stderr, "asio_tcp_echo: %s\n", msg.c_str());
  std::exit(1);
}

static void fatal_ec(const char *what, const asio_ec &ec) {
  fatal_msg(std::string(what) + ": " + ec.message());
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_tcp_echo: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_tcp_echo: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

struct ClientSession;
struct ServerSession;

struct SharedState {
  size_t conns = 0;
  uint64_t messages = 0;
  size_t payload_size = 0;
  uint64_t total_messages = 0;
  std::string payload;
  std::vector<uint64_t> latencies;
  size_t latency_count = 0;
  uint64_t completed = 0;
  size_t connected_clients = 0;
  size_t accepted_servers = 0;
  bool started = false;
  bool done = false;
  uint64_t start_ns = 0;
  uint64_t end_ns = 0;
  asio::io_context *io = nullptr;
  std::vector<std::shared_ptr<ClientSession>> *clients = nullptr;
  std::vector<std::shared_ptr<ServerSession>> *servers = nullptr;
};

static SharedState g;

struct ServerSession : std::enable_shared_from_this<ServerSession> {
  tcp::socket socket;
  std::vector<char> buf;

  ServerSession(tcp::socket s, size_t payload_size)
      : socket(std::move(s)), buf(payload_size) {}

  void start() { read_next(); }

  void read_next() {
    auto self = shared_from_this();
    asio::async_read(
        socket, asio::buffer(buf.data(), g.payload_size),
        [this, self](const asio_ec &ec, size_t n) {
          (void)n;
          if (ec) {
            if (g.done)
              return;
            fatal_ec("server read", ec);
          }
          write_next();
        });
  }

  void write_next() {
    auto self = shared_from_this();
    asio::async_write(
        socket, asio::buffer(buf.data(), g.payload_size),
        [this, self](const asio_ec &ec, size_t n) {
          (void)n;
          if (ec) {
            if (g.done)
              return;
            fatal_ec("server write", ec);
          }
          read_next();
        });
  }
};

struct ClientSession : std::enable_shared_from_this<ClientSession> {
  tcp::socket socket;
  std::vector<char> buf;
  uint64_t sent = 0;
  uint64_t send_ts_ns = 0;

  ClientSession(tcp::socket s, size_t payload_size)
      : socket(std::move(s)), buf(payload_size) {}

  void start_connect(const tcp::endpoint &endpoint) {
    auto self = shared_from_this();
    socket.async_connect(
        endpoint, [this, self](const asio_ec &ec) {
          if (ec) {
            if (g.done)
              return;
            fatal_ec("client connect", ec);
          }
          g.connected_clients++;
          maybe_start();
        });
  }

  void send_next() {
    if (g.done || sent >= g.messages)
      return;
    auto self = shared_from_this();
    send_ts_ns = monotonic_ns();
    sent++;
    asio::async_write(
        socket, asio::buffer(g.payload.data(), g.payload_size),
        [this, self](const asio_ec &ec, size_t n) {
          (void)n;
          if (ec) {
            if (g.done)
              return;
            fatal_ec("client write", ec);
          }
        });
    asio::async_read(
        socket, asio::buffer(buf.data(), g.payload_size),
        [this, self](const asio_ec &ec, size_t n) {
          (void)n;
          if (ec) {
            if (g.done)
              return;
            fatal_ec("client read", ec);
          }
          uint64_t now = monotonic_ns();
          uint64_t latency = now > send_ts_ns ? now - send_ts_ns : 0;
          if (g.latency_count >= g.total_messages)
            fatal_msg("latency sample overflow");
          g.latencies[g.latency_count++] = latency;
          g.completed++;
          if (sent < g.messages)
            send_next();
          if (g.completed == g.total_messages) {
            g.done = true;
            g.end_ns = now;
            g.io->stop();
          }
        });
  }

  static void maybe_start();
};

void ClientSession::maybe_start() {
  if (g.started || g.connected_clients != g.conns ||
      g.accepted_servers != g.conns)
    return;
  g.started = true;
  g.start_ns = monotonic_ns();
  for (auto &c : *g.clients)
    c->send_next();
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
                   "asio_tcp_echo: unknown argument: %s\n"
                   "usage: %s [--connections N] [--messages M] "
                   "[--payload BYTES]\n",
                   argv[i], argv[0]);
      return 2;
    }
  }
  if (conns == 0 || messages == 0 || payload == 0 || payload > 1048576 ||
      conns > 65536) {
    std::fprintf(stderr, "asio_tcp_echo: invalid benchmark parameters\n");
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
  g.servers = &servers;

  tcp::acceptor acceptor(io, tcp::endpoint(asio::ip::address_v4::loopback(), 0));
  acceptor.set_option(tcp::acceptor::reuse_address(true));
  uint16_t port = acceptor.local_endpoint().port();
  tcp::endpoint connect_endpoint(asio::ip::address_v4::loopback(), port);

  std::function<void()> accept_next;
  accept_next = [&]() {
    auto sock = std::make_shared<tcp::socket>(io);
    acceptor.async_accept(
        *sock, [&, sock](const asio_ec &ec) {
          if (ec) {
            if (g.done)
              return;
            fatal_ec("accept", ec);
          }
          auto session =
              std::make_shared<ServerSession>(std::move(*sock), g.payload_size);
          servers.push_back(session);
          g.accepted_servers++;
          session->start();
          ClientSession::maybe_start();
          if (g.accepted_servers < g.conns)
            accept_next();
        });
  };
  accept_next();

  for (size_t i = 0; i < g.conns; i++) {
    tcp::socket sock(io);
    auto session =
        std::make_shared<ClientSession>(std::move(sock), g.payload_size);
    clients.push_back(session);
    session->start_connect(connect_endpoint);
  }

  io.run();

  if (!g.done || g.completed != g.total_messages) {
    std::fprintf(stderr, "asio_tcp_echo: incomplete run: %" PRIu64 "/%" PRIu64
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
  acceptor.close(close_ec);
  for (auto &c : clients)
    c->socket.close(close_ec);
  for (auto &s : servers)
    s->socket.close(close_ec);
  clients.clear();
  servers.clear();
  return 0;
}
