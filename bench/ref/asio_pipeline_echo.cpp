/* Asio loopback pipelined request/response echo reference driver (standalone
 * or Boost.Asio).
 *
 * Usage: asio_pipeline_echo [--connections N] [--depth D] [--messages M]
 *                           [--payload BYTES]
 *
 * Same pipelined byte-stream echo workload and output contract as
 * bench/ref/uv_pipeline_echo.c.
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
  std::fprintf(stderr, "asio_pipeline_echo: %s\n", msg.c_str());
  std::exit(1);
}

static void fatal_ec(const char *what, const asio_ec &ec) {
  fatal_msg(std::string(what) + ": " + ec.message());
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_pipeline_echo: invalid value for %s: %s\n",
                 name, text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_pipeline_echo: invalid value for %s: %s\n",
                 name, text);
    std::exit(2);
  }
  return (uint64_t)v;
}

struct SharedState {
  size_t conns = 0;
  uint64_t depth = 0;
  uint64_t messages = 0;
  size_t payload_size = 0;
  uint64_t pipeline_bytes = 0;
  size_t chunk_size = 16384;
  uint64_t total_messages = 0;
  std::string send_buf;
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
  std::vector<std::shared_ptr<class ClientSession>> *clients = nullptr;
  std::vector<std::shared_ptr<class ServerSession>> *servers = nullptr;
};
static SharedState g;

struct ServerSession : std::enable_shared_from_this<ServerSession> {
  tcp::socket socket;
  std::vector<char> buf;

  ServerSession(tcp::socket s, size_t chunk) : socket(std::move(s)), buf(chunk) {}

  void start() { read_next(); }

  void read_next() {
    auto self = shared_from_this();
    socket.async_read_some(
        asio::buffer(buf.data(), g.chunk_size),
        [this, self](const asio_ec &ec, size_t n) {
          if (ec) {
            if (g.done && (ec == asio::error::eof ||
                           ec == asio::error::operation_aborted))
              return;
            fatal_ec("server read", ec);
          }
          if (g.done || n == 0)
            return;
          write_chunk(n);
        });
  }

  void write_chunk(size_t n) {
    auto self = shared_from_this();
    asio::async_write(
        socket, asio::buffer(buf.data(), n),
        [this, self](const asio_ec &ec, size_t) {
          if (ec) {
            if (g.done && (ec == asio::error::eof ||
                           ec == asio::error::operation_aborted))
              return;
            fatal_ec("server write", ec);
          }
          if (!g.done)
            read_next();
        });
  }
};

struct ClientSession : std::enable_shared_from_this<ClientSession> {
  tcp::socket socket;
  std::vector<char> rbuf;
  uint64_t recv_bytes = 0;
  uint64_t send_ts = 0;

  ClientSession(tcp::socket s, size_t chunk)
      : socket(std::move(s)), rbuf(chunk) {}

  void start_connect(const tcp::endpoint &endpoint) {
    auto self = shared_from_this();
    socket.async_connect(endpoint, [this, self](const asio_ec &ec) {
      if (ec) {
        if (g.done)
          return;
        fatal_ec("client connect", ec);
      }
      g.connected_clients++;
      read_next();
      maybe_start();
    });
  }

  void start_send() {
    send_ts = g.start_ns;
    recv_bytes = 0;
    auto self = shared_from_this();
    asio::async_write(
        socket, asio::buffer(g.send_buf.data(), (size_t)g.pipeline_bytes),
        [this, self](const asio_ec &ec, size_t) {
          if (ec) {
            if (g.done && (ec == asio::error::eof ||
                           ec == asio::error::operation_aborted))
              return;
            fatal_ec("client write", ec);
          }
        });
  }

  void read_next() {
    if (g.done)
      return;
    uint64_t remaining = g.pipeline_bytes - recv_bytes;
    size_t want = remaining < g.chunk_size ? (size_t)remaining : g.chunk_size;
    if (want == 0)
      return;
    auto self = shared_from_this();
    socket.async_read_some(
        asio::buffer(rbuf.data(), want),
        [this, self](const asio_ec &ec, size_t n) {
          if (ec) {
            if (g.done && (ec == asio::error::eof ||
                           ec == asio::error::operation_aborted))
              return;
            fatal_ec("client read", ec);
          }
          if (g.done || n == 0)
            return;
          uint64_t now = monotonic_ns();
          uint64_t old_frames = recv_bytes / g.payload_size;
          recv_bytes += (uint64_t)n;
          if (recv_bytes > g.pipeline_bytes)
            fatal_msg("client received more bytes than the pipeline size");
          uint64_t new_frames = recv_bytes / g.payload_size;
          uint64_t latency = now > send_ts ? now - send_ts : 0;
          for (uint64_t f = old_frames; f < new_frames; f++) {
            if (g.latency_count >= (size_t)g.total_messages)
              fatal_msg("latency sample overflow");
            g.latencies[g.latency_count++] = latency;
            g.completed++;
          }
          if (g.completed == g.total_messages) {
            g.done = true;
            g.end_ns = now;
            g.io->stop();
            return;
          }
          read_next();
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
    c->start_send();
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
  uint64_t conns = 4;
  uint64_t depth = 8;
  uint64_t messages = 8;
  uint64_t payload = 64;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--connections") == 0 && i + 1 < argc) {
      conns = parse_u64_arg(argv[++i], "--connections");
    } else if (std::strcmp(argv[i], "--depth") == 0 && i + 1 < argc) {
      depth = parse_u64_arg(argv[++i], "--depth");
    } else if (std::strcmp(argv[i], "--messages") == 0 && i + 1 < argc) {
      messages = parse_u64_arg(argv[++i], "--messages");
    } else if (std::strcmp(argv[i], "--payload") == 0 && i + 1 < argc) {
      payload = parse_u64_arg(argv[++i], "--payload");
    } else {
      std::fprintf(stderr,
                   "asio_pipeline_echo: unknown argument: %s\n"
                   "usage: %s [--connections N] [--depth D] [--messages M] "
                   "[--payload BYTES]\n",
                   argv[i], argv[0]);
      return 2;
    }
  }
  if (conns == 0 || conns > 65536 || depth == 0 || messages != depth ||
      payload == 0 || payload > 1048576 || depth * payload > 16777216) {
    std::fprintf(stderr, "asio_pipeline_echo: invalid benchmark parameters\n");
    return 2;
  }

  g.conns = (size_t)conns;
  g.depth = depth;
  g.messages = messages;
  g.payload_size = (size_t)payload;
  g.pipeline_bytes = depth * payload;
  g.chunk_size = g.pipeline_bytes < 16384 ? (size_t)g.pipeline_bytes : 16384;
  g.total_messages = conns * messages;
  g.send_buf.resize((size_t)g.pipeline_bytes);
  for (size_t i = 0; i < (size_t)g.pipeline_bytes; i++)
    g.send_buf[i] = (char)('a' + (i % 26));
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
    acceptor.async_accept(*sock, [&, sock](const asio_ec &ec) {
      if (ec) {
        if (g.done)
          return;
        fatal_ec("accept", ec);
      }
      auto session =
          std::make_shared<ServerSession>(std::move(*sock), g.chunk_size);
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
        std::make_shared<ClientSession>(std::move(sock), g.chunk_size);
    clients.push_back(session);
    session->start_connect(connect_endpoint);
  }

  io.run();
  if (!g.done || g.completed != g.total_messages ||
      g.latency_count != (size_t)g.total_messages) {
    std::fprintf(stderr, "asio_pipeline_echo: incomplete run: %" PRIu64
                         "/%" PRIu64 "\n",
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
              " depth=%" PRIu64 " messages=%" PRIu64 " payload=%" PRIu64
              " elapsed_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
              " max_ns=%" PRIu64 "\n",
              g.completed, conns, g.depth, g.messages, payload, elapsed_ns,
              p50, p99, max_latency);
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
