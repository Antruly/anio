/* Asio async file read/write reference driver (standalone or Boost.Asio).
 *
 * Usage: asio_file_bench --size BYTES --ops N --pattern seq|rand
 *                        --op read|write [--workers W] [--inflight K]
 *                        [--path PATH]
 *
 * Runs blocking positional pread/pwrite in an asio::thread_pool of W threads
 * and posts completions back to an asio::io_context, matching the worker-pool
 * async model of anio.file and libuv's uv_fs thread pool. Output contract
 * matches bench/anl/anio_file_bench.anl.
 */
#include <algorithm>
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

#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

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
  std::fprintf(stderr, "asio_file_bench: %s\n", msg.c_str());
  std::exit(1);
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  if (text == nullptr || *text == '\0' || *text == '-') {
    std::fprintf(stderr, "asio_file_bench: invalid value for %s: %s\n", name,
                 text ? text : "(null)");
    std::exit(2);
  }
  char *end = nullptr;
  unsigned long long v = std::strtoull(text, &end, 10);
  if (end == nullptr || *end != '\0') {
    std::fprintf(stderr, "asio_file_bench: invalid value for %s: %s\n", name,
                 text);
    std::exit(2);
  }
  return (uint64_t)v;
}

struct Slot {
  uint64_t ts = 0;
};

struct SharedState {
  uint64_t size = 0;
  uint64_t ops = 0;
  bool is_read = true;
  bool is_rand = false;
  uint64_t workers = 4;
  uint64_t inflight = 16;
  int fd = -1;
  char *read_bufs = nullptr;
  char *write_data = nullptr;
  std::vector<Slot> slots;
  std::vector<uint64_t> latencies;
  uint64_t next_op = 0;
  uint64_t completed = 0;
  uint64_t sample_count = 0;
  uint64_t max_latency = 0;
  uint64_t end_ns = 0;
  uint64_t rng_state = 1;
  asio::io_context *io = nullptr;
  asio::thread_pool *pool = nullptr;
  asio::executor_work_guard<asio::io_context::executor_type> *work = nullptr;
};
static SharedState g;

static void io_work(int fd, char *buf, uint64_t size, uint64_t offset,
                    bool is_read, ssize_t *out_n, int *out_err) {
  size_t total = 0;
  *out_err = 0;
  while (total < (size_t)size) {
    ssize_t n;
    if (is_read)
      n = pread(fd, buf + total, (size_t)size - total,
                (off_t)(offset + total));
    else
      n = pwrite(fd, buf + total, (size_t)size - total,
                 (off_t)(offset + total));
    if (n < 0) {
      if (errno == EINTR)
        continue;
      *out_err = errno;
      *out_n = -1;
      return;
    }
    if (n == 0) {
      if (is_read)
        break;
      *out_err = EIO;
      *out_n = -1;
      return;
    }
    total += (size_t)n;
  }
  *out_n = (ssize_t)total;
}

static void post_op(uint64_t slot_index);

static void on_complete(uint64_t slot_index, ssize_t n, int err) {
  if (err != 0) {
    std::fprintf(stderr, "asio_file_bench: I/O error errno=%d\n", err);
    std::exit(1);
  }
  if ((uint64_t)n != g.size) {
    std::fprintf(stderr,
                 "asio_file_bench: short operation result=%zd expected=%" PRIu64
                 "\n",
                 n, g.size);
    std::exit(1);
  }
  uint64_t now = monotonic_ns();
  uint64_t lat = now > g.slots[slot_index].ts ? now - g.slots[slot_index].ts
                                               : 0;
  g.latencies[g.sample_count++] = lat;
  if (lat > g.max_latency)
    g.max_latency = lat;
  g.completed++;
  if (g.next_op < g.ops)
    post_op(slot_index);
  if (g.completed == g.ops) {
    g.end_ns = now;
    g.work->reset();
    g.io->stop();
  }
}

static void post_op(uint64_t slot_index) {
  uint64_t op_index = g.next_op++;
  uint64_t offset;
  if (!g.is_rand) {
    offset = op_index * g.size;
  } else {
    g.rng_state =
        (g.rng_state * 1103515245ull + 12345ull) % 2147483648ull;
    offset = (g.rng_state % g.ops) * g.size;
  }
  g.slots[slot_index].ts = monotonic_ns();
  int fd = g.fd;
  uint64_t size = g.size;
  bool is_read = g.is_read;
  char *buf = is_read ? g.read_bufs + slot_index * (size_t)size
                      : g.write_data;
  asio::post(*g.pool, [slot_index, fd, buf, size, offset, is_read]() {
    ssize_t n = 0;
    int err = 0;
    io_work(fd, buf, size, offset, is_read, &n, &err);
    asio::post(*g.io, [slot_index, n, err]() {
      on_complete(slot_index, n, err);
    });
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

static void pwrite_all(int fd, const char *buf, size_t len, uint64_t off) {
  size_t done = 0;
  while (done < len) {
    ssize_t n = pwrite(fd, buf + done, len - done, (off_t)(off + done));
    if (n < 0) {
      if (errno == EINTR)
        continue;
      fatal_msg("pwrite fill failed");
    }
    if (n == 0)
      fatal_msg("pwrite fill returned 0");
    done += (size_t)n;
  }
}

int main(int argc, char **argv) {
  uint64_t size = 4096;
  uint64_t ops = 64;
  uint64_t workers = 4;
  uint64_t inflight = 16;
  const char *pattern = "seq";
  const char *op = "read";
  const char *path = nullptr;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--size") == 0 && i + 1 < argc) {
      size = parse_u64_arg(argv[++i], "--size");
    } else if (std::strcmp(argv[i], "--ops") == 0 && i + 1 < argc) {
      ops = parse_u64_arg(argv[++i], "--ops");
    } else if (std::strcmp(argv[i], "--pattern") == 0 && i + 1 < argc) {
      pattern = argv[++i];
    } else if (std::strcmp(argv[i], "--op") == 0 && i + 1 < argc) {
      op = argv[++i];
    } else if (std::strcmp(argv[i], "--workers") == 0 && i + 1 < argc) {
      workers = parse_u64_arg(argv[++i], "--workers");
    } else if (std::strcmp(argv[i], "--inflight") == 0 && i + 1 < argc) {
      inflight = parse_u64_arg(argv[++i], "--inflight");
    } else if (std::strcmp(argv[i], "--path") == 0 && i + 1 < argc) {
      path = argv[++i];
    } else {
      std::fprintf(stderr, "asio_file_bench: unknown argument: %s\n", argv[i]);
      return 2;
    }
  }
  g.is_rand = std::strcmp(pattern, "rand") == 0;
  bool is_seq = std::strcmp(pattern, "seq") == 0;
  g.is_read = std::strcmp(op, "read") == 0;
  bool is_write = std::strcmp(op, "write") == 0;
  if (size == 0 || size > 16777216 || ops == 0 || ops > 100000 ||
      ops * size > 268435456 || (!g.is_rand && !is_seq) ||
      (!g.is_read && !is_write) || workers < 1 || workers > 16 ||
      inflight < 1 || inflight > 256) {
    std::fprintf(stderr, "asio_file_bench: invalid benchmark parameters\n");
    return 2;
  }
  g.size = size;
  g.ops = ops;
  g.workers = workers;
  if (inflight > ops)
    inflight = ops;
  g.inflight = inflight;

  char default_path[128];
  if (path == nullptr) {
    std::snprintf(default_path, sizeof(default_path),
                  "/tmp/anio_file_bench_asio_%ld.tmp", (long)getpid());
    path = default_path;
  }
  char pat[64];
  for (size_t i = 0; i < sizeof(pat); i++)
    pat[i] = (char)('a' + (i % 16));
  std::vector<char> fill(65536);
  for (size_t i = 0; i < fill.size(); i++)
    fill[i] = pat[i % sizeof(pat)];

  uint64_t file_size = ops * size;
  int setup_fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (setup_fd < 0)
    fatal_msg("open setup failed");
  if (ftruncate(setup_fd, (off_t)file_size) != 0)
    fatal_msg("ftruncate failed");
  if (g.is_read) {
    uint64_t off = 0;
    while (off < file_size) {
      uint64_t chunk = file_size - off;
      if (chunk > fill.size())
        chunk = fill.size();
      pwrite_all(setup_fd, fill.data(), (size_t)chunk, off);
      off += chunk;
    }
  }
  close(setup_fd);
  if (g.is_read) {
    g.fd = open(path, O_RDONLY);
  } else {
    g.fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (g.fd >= 0 && ftruncate(g.fd, (off_t)file_size) != 0)
      fatal_msg("ftruncate timed failed");
  }
  if (g.fd < 0)
    fatal_msg("open timed failed");

  g.slots.resize((size_t)inflight);
  g.latencies.assign((size_t)ops, 0);
  if (g.is_read) {
    g.read_bufs = (char *)calloc((size_t)inflight * (size_t)size, 1);
    if (g.read_bufs == nullptr)
      fatal_msg("out of memory");
  } else {
    g.write_data = (char *)malloc((size_t)size);
    if (g.write_data == nullptr)
      fatal_msg("out of memory");
    for (uint64_t k = 0; k < size; k++)
      g.write_data[k] = pat[k % sizeof(pat)];
  }

  asio::io_context io;
  asio::thread_pool pool((size_t)workers);
  auto work = asio::make_work_guard(io);
  g.io = &io;
  g.pool = &pool;
  g.work = &work;

  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < inflight; i++)
    post_op(i);
  io.run();
  pool.join();
  if (g.completed != ops || g.sample_count != ops) {
    std::fprintf(stderr, "asio_file_bench: incomplete run %" PRIu64 "/%" PRIu64
                         "\n",
                 g.completed, ops);
    return 1;
  }
  uint64_t elapsed_ns = g.end_ns - start_ns;
  std::sort(g.latencies.begin(),
            g.latencies.begin() + (std::ptrdiff_t)g.sample_count);
  uint64_t p50 = percentile(g.latencies, 50);
  uint64_t p99 = percentile(g.latencies, 99);

  std::printf("BENCH_RESULT completed=%" PRIu64 " validated=%" PRIu64
              " size=%" PRIu64 " ops=%" PRIu64 " pattern=%s op=%s bytes=%" PRIu64
              " elapsed_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
              " max_ns=%" PRIu64 "\n",
              g.completed, g.sample_count, size, ops, g.is_rand ? "rand" : "seq",
              g.is_read ? "read" : "write", ops * size, elapsed_ns, p50, p99,
              g.max_latency);
  std::fflush(stdout);

  close(g.fd);
  unlink(path);
  free(g.read_bufs);
  free(g.write_data);
  return 0;
}
