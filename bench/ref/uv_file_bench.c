/* libuv async file read/write reference driver.
 *
 * Usage: uv_file_bench --size BYTES --ops N --pattern seq|rand --op read|write
 *                      [--workers W] [--inflight K] [--path PATH]
 *
 * Keeps K uv_fs_read/uv_fs_write operations queued on libuv's worker pool
 * (UV_THREADPOOL_SIZE=W) against one pre-sized temporary file with sequential
 * or deterministic pseudo-random offsets, and reports completion latency
 * percentiles and throughput. Output contract matches
 * bench/anl/anio_file_bench.anl:
 *
 *   BENCH_RESULT completed=... validated=... size=... ops=... pattern=...
 *                op=... bytes=... elapsed_ns=... p50_ns=... p99_ns=...
 *                max_ns=...
 */
#define _POSIX_C_SOURCE 200809L

#include <uv.h>

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

typedef struct {
  uv_fs_t req;
  uint64_t ts;
  size_t index;
} slot_t;

static uv_loop_t g_loop;
static slot_t *g_slots;
static uint64_t *g_latencies;
static char *g_read_bufs;
static char *g_write_data;
static int g_fd = -1;
static uint64_t g_size;
static uint64_t g_ops;
static int g_is_read;
static int g_is_rand;
static uint64_t g_inflight;
static uint64_t g_next_op;
static uint64_t g_completed;
static uint64_t g_sample_count;
static uint64_t g_max_latency;
static uint64_t g_end_ns;
static uint64_t g_rng_state = 1;
static const char *g_pattern_name = "seq";
static const char *g_op_name = "read";

static uint64_t monotonic_ns(void) {
  struct timespec ts;
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
    perror("clock_gettime");
    exit(1);
  }
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void fatal_msg(const char *what) {
  fprintf(stderr, "uv_file_bench: %s\n", what);
  exit(1);
}

static void fatal_uv(const char *what, int status) {
  fprintf(stderr, "uv_file_bench: %s: %s (%d)\n", what, uv_strerror(status),
          status);
  exit(1);
}

static uint64_t parse_u64_arg(const char *text, const char *name) {
  char *end = NULL;
  if (text == NULL || *text == '\0' || *text == '-') {
    fprintf(stderr, "uv_file_bench: invalid value for %s: %s\n", name,
            text ? text : "(null)");
    exit(2);
  }
  unsigned long long v = strtoull(text, &end, 10);
  if (end == NULL || *end != '\0') {
    fprintf(stderr, "uv_file_bench: invalid value for %s: %s\n", name, text);
    exit(2);
  }
  return (uint64_t)v;
}

static void pwrite_all(int fd, const char *buf, size_t len, uint64_t off) {
  size_t done = 0;
  while (done < len) {
    ssize_t n = pwrite(fd, buf + done, len - done,
                       (off_t)(off + done));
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

static uint64_t compute_offset(uint64_t op_index) {
  if (!g_is_rand)
    return op_index * g_size;
  g_rng_state =
      (g_rng_state * 1103515245ull + 12345ull) % 2147483648ull;
  return (g_rng_state % g_ops) * g_size;
}

static void submit_slot(slot_t *slot);

static void on_fs(uv_fs_t *req) {
  slot_t *slot = (slot_t *)req->data;
  ssize_t res = req->result;
  uv_fs_req_cleanup(req);
  if (res < 0)
    fatal_uv("uv_fs operation", (int)res);
  if ((uint64_t)res != g_size) {
    fprintf(stderr,
            "uv_file_bench: short operation result=%zd expected=%" PRIu64
            "\n",
            res, g_size);
    exit(1);
  }
  uint64_t now = monotonic_ns();
  uint64_t lat = now > slot->ts ? now - slot->ts : 0;
  g_latencies[g_sample_count++] = lat;
  if (lat > g_max_latency)
    g_max_latency = lat;
  g_completed++;
  if (g_next_op < g_ops)
    submit_slot(slot);
  if (g_completed == g_ops) {
    g_end_ns = now;
    uv_stop(&g_loop);
  }
}

static void submit_slot(slot_t *slot) {
  uint64_t op_index = g_next_op++;
  uint64_t offset = compute_offset(op_index);
  slot->ts = monotonic_ns();
  uv_buf_t buf;
  int rc;
  if (g_is_read) {
    buf = uv_buf_init(g_read_bufs + slot->index * (size_t)g_size,
                      (unsigned int)g_size);
    rc = uv_fs_read(&g_loop, &slot->req, g_fd, &buf, 1, (int64_t)offset,
                    on_fs);
  } else {
    buf = uv_buf_init(g_write_data, (unsigned int)g_size);
    rc = uv_fs_write(&g_loop, &slot->req, g_fd, &buf, 1, (int64_t)offset,
                     on_fs);
  }
  if (rc < 0)
    fatal_uv("uv_fs_read/write submit", rc);
  slot->req.data = slot;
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
  uint64_t size = 4096;
  uint64_t ops = 64;
  uint64_t workers = 4;
  uint64_t inflight = 16;
  const char *pattern = "seq";
  const char *op = "read";
  const char *path = NULL;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--size") == 0 && i + 1 < argc) {
      size = parse_u64_arg(argv[++i], "--size");
    } else if (strcmp(argv[i], "--ops") == 0 && i + 1 < argc) {
      ops = parse_u64_arg(argv[++i], "--ops");
    } else if (strcmp(argv[i], "--pattern") == 0 && i + 1 < argc) {
      pattern = argv[++i];
    } else if (strcmp(argv[i], "--op") == 0 && i + 1 < argc) {
      op = argv[++i];
    } else if (strcmp(argv[i], "--workers") == 0 && i + 1 < argc) {
      workers = parse_u64_arg(argv[++i], "--workers");
    } else if (strcmp(argv[i], "--inflight") == 0 && i + 1 < argc) {
      inflight = parse_u64_arg(argv[++i], "--inflight");
    } else if (strcmp(argv[i], "--path") == 0 && i + 1 < argc) {
      path = argv[++i];
    } else {
      fprintf(stderr, "uv_file_bench: unknown argument: %s\n", argv[i]);
      return 2;
    }
  }
  g_is_rand = strcmp(pattern, "rand") == 0;
  int is_seq = strcmp(pattern, "seq") == 0;
  g_is_read = strcmp(op, "read") == 0;
  int is_write = strcmp(op, "write") == 0;
  if (size == 0 || size > 16777216 || ops == 0 || ops > 100000 ||
      ops * size > 268435456 || (!g_is_rand && !is_seq) ||
      (!g_is_read && !is_write) || workers < 1 || workers > 16 ||
      inflight < 1 || inflight > 256) {
    fprintf(stderr, "uv_file_bench: invalid benchmark parameters\n");
    return 2;
  }
  g_size = size;
  g_ops = ops;
  g_pattern_name = g_is_rand ? "rand" : "seq";
  g_op_name = g_is_read ? "read" : "write";
  if (inflight > ops)
    inflight = ops;
  g_inflight = inflight;

  char default_path[128];
  if (path == NULL) {
    snprintf(default_path, sizeof(default_path),
             "/tmp/anio_file_bench_uv_%ld.tmp", (long)getpid());
    path = default_path;
  }
  char pat[64];
  for (size_t i = 0; i < sizeof(pat); i++)
    pat[i] = (char)('a' + (i % 16));
  char *fill = (char *)malloc(65536);
  if (fill == NULL)
    fatal_msg("out of memory");
  for (size_t i = 0; i < 65536; i++)
    fill[i] = pat[i % sizeof(pat)];

  uint64_t file_size = ops * size;
  int setup_fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (setup_fd < 0)
    fatal_msg("open setup failed");
  if (ftruncate(setup_fd, (off_t)file_size) != 0)
    fatal_msg("ftruncate failed");
  if (g_is_read) {
    uint64_t off = 0;
    while (off < file_size) {
      uint64_t chunk = file_size - off;
      if (chunk > 65536)
        chunk = 65536;
      pwrite_all(setup_fd, fill, (size_t)chunk, off);
      off += chunk;
    }
  }
  close(setup_fd);
  if (g_is_read) {
    g_fd = open(path, O_RDONLY);
  } else {
    g_fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (g_fd >= 0 && ftruncate(g_fd, (off_t)file_size) != 0)
      fatal_msg("ftruncate timed failed");
  }
  if (g_fd < 0)
    fatal_msg("open timed failed");

  char workers_buf[16];
  snprintf(workers_buf, sizeof(workers_buf), "%" PRIu64, workers);
  setenv("UV_THREADPOOL_SIZE", workers_buf, 1);

  g_latencies = (uint64_t *)calloc((size_t)ops, sizeof(uint64_t));
  g_slots = (slot_t *)calloc((size_t)inflight, sizeof(slot_t));
  if (g_latencies == NULL || g_slots == NULL)
    fatal_msg("out of memory");
  if (g_is_read) {
    g_read_bufs = (char *)calloc((size_t)inflight * (size_t)size, 1);
    if (g_read_bufs == NULL)
      fatal_msg("out of memory");
  } else {
    g_write_data = (char *)malloc((size_t)size);
    if (g_write_data == NULL)
      fatal_msg("out of memory");
    for (uint64_t k = 0; k < size; k++)
      g_write_data[k] = pat[k % sizeof(pat)];
  }
  for (uint64_t i = 0; i < inflight; i++)
    g_slots[i].index = (size_t)i;

  int rc = uv_loop_init(&g_loop);
  if (rc < 0)
    fatal_uv("uv_loop_init", rc);
  uint64_t start_ns = monotonic_ns();
  for (uint64_t i = 0; i < inflight; i++)
    submit_slot(&g_slots[i]);
  uv_run(&g_loop, UV_RUN_DEFAULT);
  if (g_completed != ops || g_sample_count != ops) {
    fprintf(stderr, "uv_file_bench: incomplete run %" PRIu64 "/%" PRIu64
                    "\n",
            g_completed, ops);
    return 1;
  }
  uint64_t elapsed_ns = g_end_ns - start_ns;
  uint64_t max_latency = g_max_latency;
  qsort(g_latencies, (size_t)ops, sizeof(uint64_t), cmp_u64);
  uint64_t p50 = percentile(g_latencies, (size_t)ops, 50);
  uint64_t p99 = percentile(g_latencies, (size_t)ops, 99);

  printf("BENCH_RESULT completed=%" PRIu64 " validated=%" PRIu64
         " size=%" PRIu64 " ops=%" PRIu64 " pattern=%s op=%s bytes=%" PRIu64
         " elapsed_ns=%" PRIu64 " p50_ns=%" PRIu64 " p99_ns=%" PRIu64
         " max_ns=%" PRIu64 "\n",
         g_completed, g_sample_count, size, ops, g_pattern_name, g_op_name,
         ops * size, elapsed_ns, p50, p99, max_latency);
  fflush(stdout);

  uv_loop_close(&g_loop);
  close(g_fd);
  unlink(path);
  free(fill);
  free(g_read_bufs);
  free(g_write_data);
  free(g_slots);
  free(g_latencies);
  return 0;
}
