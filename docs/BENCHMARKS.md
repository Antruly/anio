# Benchmarks — harness, methodology and reporting

No performance claim is accepted without a result file and a reproducible
command. This file defines the methodology and the executable harness in
`bench/`. Results are published as phases complete; see [Current results](#current-results).

## Harness usage

Prerequisites:

- AnLang toolchain with `std.os` (`ANLANG_ROOT`, default `$HOME/AnLangCode`;
  the harness uses `$ANLANG_ROOT/build/anlangc` and imports from
  `$ANLANG_ROOT/anlang/lib`). Compatibility is pinned to AnLangCode `67ec7b3`
  (0.1.0, 2026-12-22) or newer `main`; older checkpoints such as `836510f`
  lack the `std.os` io_uring exports and fail at import time.
- `clang`/`clang++` (or `CC`/`CXX` overrides), Python 3, `curl`, `tar`, and
  `cmake` plus `ninja` or `make` for bootstrapping libuv from source.
- Optional GNU `time` (`/usr/bin/time`) for child max-RSS (`%M`); without it
  the harness falls back to `wait4(2)` `ru_maxrss` and records that in the JSON
  `measurement` block.

Commands:

```sh
# Smoke harness: small counts, both AnLang backends, < 2 minutes.
ANLANG_ROOT=$HOME/AnLangCode make bench-test
# Equivalent:
ANLANG_ROOT=$HOME/AnLangCode ./bench/run.sh --quick --anl-mode both

# Coworker/CI smoke subset (native anio only, quick counts):
ANLANG_ROOT=$HOME/AnLangCode ./bench/run.sh --quick

# Full matrix (100k one-shot timers, 10k timer cancellations, TCP/UDP
# 1/64/256 connections x 64 B/4 KiB, 1k DNS burst, RSS cells; 5 repetitions
# per row by default):
ANLANG_ROOT=$HOME/AnLangCode ./bench/run.sh --full

# Phase 1/2 acceptance matrix (same full counts, mode "matrix", 5 reps):
ANLANG_ROOT=$HOME/AnLangCode ./bench/run.sh --matrix

# End-to-end matrix smoke/gate test: runs quick interpreter+native drivers,
# then the full matrix, writes bench/results/<date>-<host>.json/.md and
# validates medians, gate ratios, Phase 1/Phase 2 statuses and Markdown:
ANLANG_ROOT=$HOME/AnLangCode make bench-matrix-test

# Expanded workload slice smoke: quick native harness (repeating timers,
# pipelined request/response, async file read/write, large TCP cells, DNS
# warm-cache), positional anio.file API checks and interpreter/native driver
# parity:
ANLANG_ROOT=$HOME/AnLangCode make bench-workloads-test

# Options:
./bench/run.sh --full --reps 3 --no-pin --timeout 900
./bench/run.sh --quick --anl-mode interpreter
./bench/run.sh --quick --results-dir /path/to/out

# Linux io_uring vs epoll benchmark (pure AnLang drivers, results JSON with
# linux- prefix, default gate throughput >= 0.97x and p50/p99 <= 1.05x):
ANLANG_ROOT=$HOME/AnLangCode ./bench/run_uring.sh --full --reps 5
# Harness/gate smoke test (positive JSON, negative threshold gate,
# ANIO_IO_URING_DISABLE SKIP/fallback, interpreter+native timer/op checks):
ANLANG_ROOT=$HOME/AnLangCode make uring-bench-test

# Phase 2 opt-in io_uring smoke + comparison JSON/gate + interpreter/native
# functional parity (driver source: bench/anl/anio_uring_opt_bench.anl):
ANLANG_ROOT=$HOME/AnLangCode make uring-opt-test
# Reproducible native benchmark with explicit gate criteria and result dir:
ANLANG_ROOT=$HOME/AnLangCode python3 tests/anio_uring_opt_smoke.py \
  --results-dir /tmp/anio-opt-results --tag host --bench-batches 32 \
  --min-throughput-ratio 0.97 --max-latency-ratio 1.05

# Pure-AnLang anio.simd scalar-vs-SIMD benchmark (driver
# bench/anl/anio_simd_bench.anl, runner bench/simd_runner.py; full mode =
# 256 KiB buffers x 128 iterations x 5 reps for baseline and native CPU
# profiles, writes schema-1 bench/results/<date>-simd-<host>.json/.md;
# default gate is no-regression: each cell needs SIMD/scalar >= 0.97):
ANLANG_ROOT=$HOME/AnLangCode make simd-bench
# SIMD benchmark smoke/parity/gate test (interpreter + native + --cpu native,
# scalar-forced parity, ASan/LSan, JSON/Markdown validation, default 0.97
# positive gate and strict negative gate):
ANLANG_ROOT=$HOME/AnLangCode make simd-bench-test
# Direct runner with explicit criteria/results dir (threshold must be > 0):
ANLANG_ROOT=$HOME/AnLangCode python3 bench/simd_runner.py --mode full \
  --reps 5 --cpus baseline,native --tag host --results-dir bench/results
```

What the harness builds:

- anio drivers: `bench/anl/anio_timer_bench.anl`,
  `bench/anl/anio_timer_cancel_bench.anl`, `bench/anl/anio_tcp_echo.anl`,
  `bench/anl/anio_udp_echo.anl`, `bench/anl/anio_dns_burst.anl` and the
  Phase 2 opt-in `bench/anl/anio_uring_opt_bench.anl` (op model on epoll vs
  opt-in io_uring, batched NOP submit/harvest batch1 vs batch16, and
  fixed-file/fixed-buffer I/O; emits machine-readable `OPT_BENCH` rows and
  `SKIP:io_uring_fallback=epoll` rows with reason/errno when unavailable),
  using
  `src/anio.anl`, `src/anio_tcp.anl`, `src/anio_udp.anl` and
  `src/anio_dns.anl`. `bench/dns_mock.py` is a local UDP DNS mock resolver
  spawned by `runner.py` for DNS burst rows (kept on a different allowed CPU
  than the pinned benchmark children when possible).
  Native mode is built with the project's `anlangc build -O2` (which emits
  clang `-O2`); interpreter mode runs the same source with `anlangc run`.
- Reference drivers: `bench/ref/uv_timer_bench.c`,
  `bench/ref/uv_timer_cancel.c`, `bench/ref/uv_tcp_echo.c`,
  `bench/ref/uv_udp_echo.c`, `bench/ref/uv_dns_burst.c` (C, libuv) and
  `bench/ref/asio_timer_bench.cpp`, `bench/ref/asio_timer_cancel.cpp`,
  `bench/ref/asio_tcp_echo.cpp`, `bench/ref/asio_udp_echo.cpp`,
  `bench/ref/asio_dns_burst.cpp` (C++17, standalone Asio or Boost.Asio).
  They are compiled with the same compiler (`clang`/`clang++`) and flags
  `-O2 -DNDEBUG` (C++ adds `-std=c++17`); libuv is built from source with the
  same C compiler and `-O2 -DNDEBUG`.
- Build artifacts go to `bench/build/`; downloaded sources and libraries go to
  `bench/.deps/`; both are gitignored and never committed.

Reference dependency bootstrap:

- libuv is located from system `pkg-config libuv`, `/usr/include/uv.h` +
  `libuv.so`, or a pre-built `bench/.deps/libuv-<tag>/build/libuv.a`. If none is
  present it downloads a pinned tarball (`v1.51.0`, fallback `v1.48.0`) via
  `https://gh-proxy.com/https://github.com/libuv/libuv/archive/refs/tags/<tag>.tar.gz`
  and then direct GitHub, extracts it into `bench/.deps/libuv-<tag>/`, and
  builds a static `libuv.a` with CMake using the same compiler and C flags.
- Asio is located from `/usr/include/asio.hpp`, `/usr/include/boost/asio.hpp`,
  or `bench/.deps/asio-<tag>/asio/include/asio.hpp`. If missing it downloads
  standalone Asio `asio-1-30-2` (fallback `asio-1-28-0`) from the matching
  gh-proxy/direct URL into `bench/.deps/`. Boost.Asio is selected
  automatically when only Boost headers are present.
- The resolved libuv/Asio version, tag/source path and build status are
  recorded in the results JSON `deps`/`commits` blocks. No network access is
  needed for the measurement phase once dependencies are present.
- If a reference library still cannot be downloaded or a reference driver fails
  to compile, the harness records those rows with `status: "failed"` and a
  reason, and still builds/measures the anio rows. Missing or failed anio rows
  make the run exit non-zero.

Workloads implemented by this harness:

- **Loop/timer storm (one-shot):** schedule N one-shot timers due immediately
  (`--timers 100000` full, 200 quick), drive the loop until all fire, and report
  `timers/s` over the full schedule+run interval, plus p50/p99/max wake latency
  (`fire time - scheduled deadline`). `schedule_ns` is recorded separately in
  JSON.
- **Repeating timer storm (`timer_repeat`):** schedule N repeating timers
  (`--timers 10000`, `--repeat-ms 10`, `--fires 10` full; 50/2/3 quick), drive
  until every timer fires K times (stopping each on its K-th firing), and
  report ticks/s plus p50/p99/max per-tick latency against the ideal periodic
  deadline `initial_deadline + tick_index * repeat_ns`. All stacks use the
  same work loop; the anio driver stops each timer on its K-th firing so the
  tick count is exact.
- **Timer cancellation:** schedule N one-shot timers due one hour in the
  future, cancel every timer in creation order, verify none fire and record
  per-cancel call latency plus total cancel-phase throughput. JSON records
  `schedule_ns`, `drain_ns` (Asio's aborted-wait handler drain; anio/libuv
  verification poll), p50/p99/max cancel latency and `fired=0`. Full/matrix:
  10,000 timers.
- **TCP echo:** a single loop owns one loopback echo listener, N accepted
  server streams, and N client streams on `127.0.0.1`; each client keeps one
  payload-sized message in flight and RTT is measured from send to full echo
  receive. Full/matrix: connections `1`, `64`, `256` x payloads `64 B`,
  `4096 B`, 200 messages per connection, plus larger cells at `4096`
  connections x 20 messages x 64 B, `1` connection x 50 messages x 64 KiB and
  `64` connections x 20 messages x 64 KiB. Quick: core connection/payload cells
  with 1 message plus small `16`-connection and `1`-connection/64 KiB smoke
  cells. JSON rows also include `bytes_per_s`.
- **Pipelined request/response echo (`pipeline`):** one loop owns a listener,
  N accepted server streams and N clients; each client queues a full
  `depth * payload` byte pipeline in one contiguous write and the server echoes
  the stream back; the client records one latency sample per completed
  payload-sized frame from the common start timestamp. Full/matrix:
  `1000` connections x `256`-deep pipeline x `64 B` payload (messages must
  equal depth: one full pipeline fill per connection). Quick: `4` connections
  x `8`-deep x `64 B`. JSON rows include `bytes_per_s`.
- **Async file read/write (`file`):** positional `read` and `write`
  operations of `4 KiB`, `64 KiB` and `1 MiB` in sequential and deterministic
  pseudo-random offset patterns against a pre-sized temporary file. Full/matrix
  cells: all three sizes x `seq`/`rand` x `read`/`write` with `1024`/`256`/`64`
  operations respectively, `4` worker threads and `16` in-flight operations.
  Quick: `4 KiB` x `seq`/`rand` x `read`/`write`, 16 operations, 4 workers,
  4 in-flight. anio uses `anio.file` `submit_read_at`/`submit_write_at`
  (worker pool via `pread`/`pwrite`); libuv uses `uv_fs_read`/`uv_fs_write`
  on `UV_THREADPOOL_SIZE=4`; Asio uses a 4-thread `asio::thread_pool`
  completing blocking `pread`/`pwrite` back on `asio::io_context`. JSON rows
  include `bytes_per_s` (MB/s) and `validated=ops`.
- **UDP echo:** a single loop owns N connected loopback client/server UDP
  socket pairs on `127.0.0.1`; each client keeps one payload-sized datagram in
  flight, the server echoes it, and RTT is measured from send to receive.
  Full/matrix: connections `1`, `64`, `256` x payloads `64 B`, `4096 B`, 200
  messages per connection. libuv/Asio reference drivers use unconnected
  bound UDP sockets with `sendto`/`recvfrom` and reply to the received source
  address; anio's connected-pair implementation uses the existing connected
  `anio.udp` helpers with the same payloads and message counts.
- **DNS burst:** N concurrent A queries with unique host names are submitted
  at once through `anio.dns.submit_query` (one loop-owned connected UDP socket
  and transaction id per query), polled to completion, validated with
  `take_result` and parsed; the reference drivers build/validate the same
  DNS wire query/response over raw UDP sockets against the same local mock
  resolver. Full/matrix: 1,000 lookups. This compares the async query transport
  workload; `anio.dns` performs its AnLang wire parse while the reference
  drivers perform equivalent header/name/A-answer validation in C/C++.
- **DNS warm-cache lookups (`dns_cache`):** pre-populates the bounded
  `anio.dns` TTL cache with `entries` (64 full, 8 quick) real loopback mock
  resolver responses, then times `lookups` (1000 full, 16 quick)
  `resolve_with_cache` hits cycling over that working set and validates every
  parsed result. libuv/Asio expose no DNS TTL cache API, so their reference
  drivers implement the equivalent application-level workload: an in-process
  table of the same entries, per-lookup host formatting, linear cache lookup
  and wire response validation. This measures cache-hit/validation overhead,
  not cross-stack network cache parity (recorded in `unverified_workloads`).
- **RSS per 1k timers/connections:** explicit 1,000-timer and 1,000-connection
  cells (64 B, one message per connection) measure process max RSS via GNU
  time / `wait4`; JSON metrics include `rss_kb_per_1k_timers` and
  `rss_kb_per_1k_connections`. Timer/TCP/UDP rows also carry derived per-1k
  RSS metrics. RSS includes process/runtime baseline, so it is a same-machine
  relative comparison.
- Quick mode is a harness/functional smoke (1 repetition, tiny counts, runs
  both AnLang backends), not a Phase 1 acceptance result. Full/matrix modes
  default to 5 repetitions as required below. The expanded workload classes
  (repeating timers 10k, pipelined request/response, async file read/write,
  TCP 4096 connections / 64 KiB payloads and DNS warm-cache lookups) are
  implemented by `bench/run.sh` and smoke-validated by
  `make bench-workloads-test`; Unix-domain sockets, non-loopback workloads and
  the DNS warm-cache equivalent-cache reference caveat remain listed under
  `phase2.unverified_workloads`. Full acceptance numbers for the new classes
  require a quiet-host matrix run and are not claimed from smoke counts.

Linux io_uring vs epoll harness (`bench/run_uring.sh` / `bench/uring_runner.py`):

- Builds `bench/anl/anio_timer_bench.anl`, `bench/anl/anio_tcp_echo.anl`,
  `bench/anl/anio_op_bench.anl` and `bench/anl/anio_uring_probe.anl` with
  `anlangc build -O2` (pure AnLang; no C/C++ drivers) and runs every driver
  twice per cell with `ANIO_BACKEND=epoll` and `ANIO_BACKEND=io_uring`.
- Workloads: one-shot timer storm (`--timers`, `--delay-ms 0`); loopback TCP
  echo (`--connections`, `--messages`, `--payload`); operation-model lifecycle
  (`--ops`, `--batch`: `op_begin` + `op_finish` + state/result/error checks,
  batched completion-record verification/clear and one `poll(0)` per batch).
  TCP connections are capped at 1 and 16 in full mode because the current
  io_uring backend has 64 fd-registration slots (2 registered fds per
  connection plus the listener); timer/op full counts are 100000. Quick mode
  uses 20 timers, 1 connection x 1 message x 64 B, and 20 ops.
- Every driver prints one `BENCH_RESULT` line including `backend=` and
  `fallback_errno=`; the probe driver prints `URING_PROBE probe= raw=`.
  Results record raw repetitions, medians, p50/p99/max latency, throughput,
  CPU% and max RSS. Output is
  `bench/results/linux-<yyyy-mm-dd>-<tag>.json` (and a portable `.md`).
- The gate compares io_uring/epoll ratios per cell (default throughput >=
  0.97x, p50/p99 <= 1.05x; `--max-rss-ratio` optional). A failed threshold
  prints `GATE FAIL ...` with the measured epoll/io_uring values and exits
  non-zero after writing the JSON. The JSON also records the Phase 2 +30-50%
  evaluation (`phase2.met`/`status`) separately from the parity gate.
- If the probe reports io_uring unavailable (for example
  `ANIO_IO_URING_DISABLE=1` forces `ENOSYS(38)`) or a requested io_uring loop
  falls back to epoll (`fallback_errno > 0`), io_uring rows are recorded as
  `status: "skip"` with explicit `SKIP io_uring ... fallback=epoll` markers and
  no metrics; epoll rows still run and the gate reports `SKIP`. `--no-build`
  reuses drivers already built under `bench/build/uring/`.

Pure-AnLang SIMD scalar-vs-SIMD harness (`bench/simd_runner.py`, driver
`bench/anl/anio_simd_bench.anl`):

- Builds the driver with `anlangc build -O2 --cpu <profile>` for each
  requested profile (`baseline`, `x86-64-v2`, `x86-64-v3`, `native`) and runs
  it once with the SIMD dispatch path active (`ANIO_SIMD_DISABLE` unset,
  `path=1 features=7 width=32`) and once with the scalar reference path
  forced (`ANIO_SIMD_DISABLE=1`, `path=0 features=1 width=0`).
- Workloads (12): `find_byte`, `find_any`, `count_byte`, `find_newline`,
  `find_header_end`, `classify_mask`, `find_class`, `utf8_valid`, `copy_bytes`,
  `fill_bytes`, `fnv1a64`, `adler32` over deterministic ASCII/header buffers.
  Each row compares one canonical result with the public `scalar_*` reference
  (copy/fill destinations via scalar FNV-1a); the harness also requires
  identical `SIMD_BENCH_DIGEST`, `result` and `sink` values across paths,
  repetitions and CPU profiles.
- Quick mode: 8192 bytes x 16 iterations x 1 rep; full mode: 262144 bytes x
  128 iterations x 5 reps; `--bytes`, `--iterations`, `--reps` override. The
  runner pins itself and its children to the first allowed CPU
  (`pinned_cpu` in JSON) and interleaves scalar/SIMD repetitions so host
  frequency/core-migration drift affects both paths symmetrically.
  Output is `<date>-simd-<tag>.json` (schema 1, raw per-repetition timings,
  medians, throughput, caps, parity block, comparison cells, gate) plus `.md`.
- The gate compares SIMD/scalar throughput per `(cpu, workload)` cell and
  writes `throughput_ratio`, `throughput_pass` (bool) and `status` on every
  cell; the top-level gate records `status` (`PASS`/`FAIL`),
  `min_throughput_ratio`, the criterion text, and a `failed_cells` list. The
  default threshold is `0.97` (no-regression tolerance: SIMD must not be more
  than 3% slower than scalar in any cell); `--min-throughput-ratio` overrides
  it and must be a finite value `> 0` (zero/negative thresholds are rejected).
  The runner writes JSON/Markdown and exits non-zero on FAIL.
  Interpreter/native/`--cpu native`/scalar-forced/ASan parity is covered by
  `make simd-bench-test` (`tests/anio_simd_bench_smoke.py`), whose positive
  case runs the default gate and prints the threshold used, while the negative
  case uses an explicit unreachable threshold and asserts a non-empty
  `failed_cells` list with non-zero exit.

Interpreter vs native:

- Native anio rows are the performance comparison rows. Interpreter rows are
  provided for backend-parity smoke checks (`--anl-mode interpreter|both`). The
  AnLang interpreter in AnLangCode enforces a fixed evaluation step limit
  (1,000,000 steps), so full-size counts are native-only; `--quick
  --anl-mode both` is the supported way to exercise both backends.

Output and measurement details:

- Every driver prints one machine-readable line:
  `BENCH_RESULT key=value ...` with raw nanosecond timings, sample count, p50,
  p99 and max latency. The harness never fabricates rows.
- The harness pins itself and its children to the first allowed CPU via
  `sched_setaffinity` unless `--no-pin` is passed, and records `pinned_cpu`.
- CPU time comes from `wait4(2)` rusage of the timed process tree; max RSS
  comes from GNU `time` `%M` when available (otherwise `wait4(2)`
  `ru_maxrss`). Medians across repetitions are reported; raw per-run records
  are retained in JSON.
- Results are written to `bench/results/<yyyy-mm-dd>-<host>.json` (schema 2 in
  matrix/full/quick modes; includes raw per-repetition runs, kernel, compiler,
  flags, dependency commits, medians, Phase 1 gate and Phase 2 target
  evaluation) and a Markdown summary table to
  `bench/results/<yyyy-mm-dd>-<host>.md` (and printed to stdout). Published result JSON files are committed under
  `bench/results/`; build artifacts and downloaded dependencies remain
  generated and gitignored (`bench/build/`, `bench/.deps/`). The generated
  Markdown summary is local only; the published table is copied into this file
  when a validation phase completes.
- JSON contains at least: schema/date/host/kernel/arch/cpu/compiler/flags/
  command/pinned CPU, dependency versions/sources/tags, anio/libuv/Asio
  commits or tags, every workload row with params/status/reason/medians, raw
  per-repetition runs, a Phase 1 `gate` block and a `phase2` target block (with
  `unverified_workloads`). Failed rows carry an explicit `reason`.
- `make bench-matrix-test` (`tests/anio_bench_matrix_smoke.py`) runs the quick
  interpreter+native smoke first, then `bench/run.sh --matrix --reps 5`,
  recomputes medians and gate ratios from raw runs/metrics, checks Phase 1 and
  Phase 2 status consistency and unverified labels, and checks the generated
  Markdown. It does not require Phase 1/Phase 2 to pass; it requires the
  measured conclusion to be reported honestly and consistently. The harness
  exits non-zero if any anio row fails to run. Gate PASS/FAIL is recorded in
  the JSON/Markdown for CI or review gating; `BENCH_MATRIX_REPS` overrides the
  repetition count for local runs.

## Gate and target reporting

- **Phase 1 gate (`gate.status`):** per workload cell, anio throughput >=
  0.97x and p50/p99 latency <= 1.05x of the better of libuv/Asio; RSS cells
  require anio max RSS <= 1.05x of the better reference; overall geometric mean
  throughput >= 1.00x. Any failed/incomplete cell makes the gate FAIL.
- **Phase 2 evaluation (`phase2.status`):** recorded independently as `MET` or
  `NOT_MET` against the +30-50% criteria in `docs/ROADMAP.md`
  (geomean throughput uplift >= +30% with at least one workload class >= +50%
  and at least three classes >= +30%, or geomean p99 reduction >= 30% with at
  least three classes, with no class below Phase 1 parity). Incomplete or
  unimplemented workload classes are listed under `unverified_workloads`; they
  are never counted as passing. If Phase 1 parity fails, Phase 2 is NOT_MET
  by definition.

## Baseline stack (reference implementations)

- libuv 1.5x (v1.51.0 built from source with the same compiler and flags)
- Asio 1.3x standalone (`asio-1-30-2`) / Boost.Asio (header-only, same
  compiler/flags)
- anio: native build via `anlangc build -O2` (clang `-O2`); references use the
  same compiler with `-O2 -DNDEBUG`. `-O3`/LTO can be added only with a
  recorded, reproducible equivalent for all stacks.

All builds use the same compiler, same machine, same kernel, and the same
payload sizes. Runs are pinned to a CPU where the OS allows it; medians of at
least 5 repetitions are reported with p50/p99 latency, throughput, CPU time and
max RSS.

## Workload matrix

| Workload | Metric | Sizes |
| --- | --- | --- |
| Loop/timer storm | ticks/s, p99 wake latency | 100k one-shot timers, 10k repeating timers |
| TCP echo | msg/s, p50/p99 RTT, CPU%, RSS | 1 / 64 / 256 / 4096 connections, 64 B / 4 KiB / 64 KiB payloads (64 KiB cells at 1/64 connections) |
| Pipelined request/response | req/s, p99 | 256-deep pipeline, 1k connections |
| UDP echo | pkt/s, loss | 1 / 64 / 256 sockets (1k not yet run) |
| File read/write | MB/s, p99 latency | 4 KiB / 64 KiB / 1 MiB, random and sequential, read and write |
| DNS burst | resolves/s | 1k lookups, warm and cold |
| Cancellation stress | cancel latency, leak count | 10k in-flight cancels |

All matrix rows except Unix-domain sockets and 1k-UDP sockets are implemented
by the harness; the expanded rows are smoke-tested by
`make bench-workloads-test` and require a fresh full matrix run for
acceptance-scale results.

## Phase 1 acceptance

- "Not slower than libuv/Asio": for each workload cell, anio throughput ≥ 0.97×
  and p50/p99 latency ≤ 1.05× of the better reference (after noise), with
  geometric mean ≥ 1.00×; RSS per 1k timers/connections cells require max RSS
  ≤ 1.05× of the better reference where measured. Any miss is recorded with
  root cause and a follow-up issue.
- Functional and sanitizer gates are part of the same CI run; a benchmark run
  without green tests is not a result.

## Phase 2 targets (30–50% better)

- Geomean throughput uplift **+30% to +50%** over the best of libuv/Asio on the
  TCP echo, pipelined request/response and file I/O classes, **or** geomean
  p99 latency reduction of 30–50%, with no class below Phase 1 parity.
- Show contributions separately: Linux io_uring options (SQPOLL, multishot,
  provided buffers, registered files/buffers), Windows IOCP batching/
  `GetQueuedCompletionStatusEx`/pre-posted AcceptEx/RIO, kqueue batching, loop
  allocator/timer-wheel improvements, and SIMD scan/copy helpers (with scalar
  fallback measurements). The functional `anio.simd` slice
  (`src/anio_simd.anl`, `make simd-scan-test`) implements the scalar-referenced
  scan/copy/classification/UTF-8/checksum helpers and runtime
  `ANIO_SIMD_DISABLE` fallback. The scalar-vs-SIMD benchmark
  (`bench/anl/anio_simd_bench.anl`, `bench/simd_runner.py`, `make simd-bench`
  / `make simd-bench-test`, artifact
  `bench/results/2026-12-22-simd-zwy-unbuntu26.json`) now measures all 12
  helpers on Linux x86_64 with identical scalar/SIMD parity: native `--cpu
  native` speedups include `utf8_valid` 70.7x, `find_any` 37.7x,
  `find_newline` 25.5x, `copy_bytes` 20.0x, `fill_bytes` 18.4x,
  `find_class` 19.1x, `find_byte` 19.4x, `count_byte` 5.0x and
  `find_header_end` 3.48x (3.65x baseline) after inlining its SIMD newline
  scan to avoid per-line public-dispatch `env_get` overhead; `classify_mask`
  gains 1.21-1.29x and `fnv1a64`/`adler32` are ~1.0x. The default benchmark
  gate is a no-regression `min_throughput_ratio=0.97` per cell and PASSes all
  24 cells with no failed cells; no Phase 2 +30-50% target or non-Linux claim
  is made.
- Results stored under `bench/results/<yyyy-mm-dd>-<machine>.json` with kernel,
  compiler, flags, command line, dependency commits, raw runs and medians;
  summary table copied into this file. The matrix now covers one-shot and
  repeating timer storms, timer cancellation, TCP echo (including 4096
  connections and 64 KiB payloads), UDP echo, cold and warm DNS, pipelined
  request/response and async file read/write; the last two plus the expanded
  cells are implemented and smoke-tested, and need a fresh full matrix result
  before any Phase 2 claim.

## Reproducibility requirements

- `bench/run.sh` builds references and anio with identical flags and runs the
  matrix, writing JSON + a markdown table.
- No network access during measurement; results include commit SHAs of anio,
  libuv and Asio.
- Phase 2 optimizations merge only with before/after numbers from the same
  machine and kernel.
- `bench/results/<yyyy-mm-dd>-<machine>.json` records kernel, compiler, flags,
  command line, dependency commits, per-repetition raw runs and medians; a
  benchmark run without green functional tests is not an acceptance result.

## Current results

### Timer timing-wheel and expiry slice — 2026-12-22, zwy-unbuntu26

Status: **microbenchmark gate PASS under loose thresholds** (correctness and
interpreter/native parity pass, deterministic native A/B measured); **the full
Phase 1/2 acceptance matrix was not rerun by this slice, and the latest
published matrix gate remains Phase 1 gate FAIL (1k DNS burst cell) and Phase 2
NOT_MET — no new Phase 1 or Phase 2 pass is claimed.**

Optimization (pure AnLang in `src/anio.anl`, public API/ids/ready-event
semantics unchanged): the timer heap was replaced by a tickless hierarchical
timing wheel (6 levels x 64 buckets at 1 ms tick, saturating far-deadline
handling) with 32-byte slot records in a growable `bytes` table (free-list
reuse, 64 initial slots doubling up to 524288), an open-addressed id-hash
`bytes` table (128 entries doubling up to 1048576) for O(1) `timer_stop`
lookup/unlink (the previous implementation linearly scanned the heap), a FIFO
due list and lazy horizon recomputation. Ready entries remain preallocated and
written inline (at most 64 timer-ready entries per poll).

Commands run from the repository root:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make test
ANLANG_ROOT=/home/zwy/AnLangCode make perf-timer-test
# underlying test:
#   ANLANG_ROOT=/home/zwy/AnLangCode python3 tests/anio_perf_timer_smoke.py
```

`tests/anio_perf_timer_smoke.py` builds the same fixed workload against the
current tree and against the pre-wheel baseline source extracted from git
commit `98aa81c380fcc0e5340c439e2c7fd9fe716e9a51` (falling back to the archived
baseline JSON on shallow checkouts without that commit), runs them in
interleaved order 3 times and reports medians. Host/kernel/compiler as above
(2026-12-22 `zwy-unbuntu26`, Linux 7.3.0-15-generic x86_64, `anlangc 0.1.0`,
native `anlangc build -O2`; the host was shared/loaded, so small-workload
timings include noise). Raw output from the final run:

```text
PERF_TIMER_CURRENT native_one_total_ns=499157 native_one_rate_per_s=10016888.5 native_cancel_ns=69558 native_cancel_rate_per_s=71882457.8 native_repeat_total_ns=6180820
PERF_TIMER_BEFORE commit=98aa81c380fcc0e5340c439e2c7fd9fe716e9a51 one_total_ns=372524 cancel_ns=359191 repeat_total_ns=6174058
PERF_TIMER_AFTER  baseline=98aa81c380fcc0e5340c439e2c7fd9fe716e9a51 head=HEAD one_total_ns=537246 cancel_ns=158797 repeat_total_ns=6179358
PERF_TIMER_DELTA one_total_speedup=0.693x cancel_speedup=2.262x repeat_total_speedup=0.999x
PERF_TIMER_OK correctness=interpreter+native one_timers=5000 cancel_timers=5000 repeat_timers=32 repeat_fires=3 gate=PASS (loose floors 20000/s one-shot, 20000/s cancel)
```

Native A/B microbenchmark (3 interleaved repetitions, medians; artifact
`bench/results/2026-12-22-zwy-unbuntu26-timer-wheel.json`):

| Workload | Metric | Before (`98aa81c`) | After (wheel) | Change |
| --- | --- | ---: | ---: | ---: |
| 5,000 zero-delay one-shot timers (schedule+fire) | total ns | 372,524 | 537,246 | 0.693x (-30.7% throughput) |
| same | timers/s | 13,421,954.0 | 9,306,723.5 | -30.7% |
| 5,000 future timers scheduled then cancelled | cancel ns | 359,191 | 158,797 | 2.262x (+126.2% throughput) |
| same | cancels/s | 13,920,170.6 | 31,486,740.9 | +126.2% |
| 32 repeating timers x 3 fires x 2 ms | total ns | 6,174,058 | 6,179,358 | 0.999x (wait-bound ~6 ms) |

Honest notes: the measured gain is O(1) cancellation (2.26x on 5,000 cancels
in this run; 3.91x in an earlier 2,000-cancel sample), while the zero-delay
one-shot storm was ~31% slower in this small capture because every
`timer_start` now also inserts a slot into the id hash and free-list structure
instead of only appending to the heap; the repeat workload is dominated by the
6 ms of actual periodic waits (0.999x). Both current paths remain far above
the deliberately loose regression floors (20,000 one-shot/s and 20,000
cancel/s) and the microbenchmark gate is **PASS**, but this slice does not
claim an overall throughput win and the small-workload numbers vary with host
load. Correctness in interpreter and native modes passed for repeating timers,
cancellation, 96-timer batches, expiry ordering across wheel levels, mixed
cancellation and arbitrarily large deadlines (`PERF_TIMER_CORRECTNESS_OK`,
`PERF_TIMER_OK`). The published full matrix still has **Phase 1 gate FAIL**
at the 1k DNS burst cell (0.0742x throughput, 16.72x p99 against libuv/Asio;
all timer/timer_cancel/TCP/UDP/RSS cells pass) and **Phase 2 NOT_MET**; the
remaining items are the DNS burst engine follow-up (per-query 65,535-byte
receive allocation and linear op-table scans) and a fresh quiet-host full-matrix
rerun after this timer change. Other platforms remain unknown/unverified.

### Expanded bench workloads slice — 2026-12-22, zwy-unbuntu26

Status: **implemented and smoke-validated; no new full acceptance claim**.
The harness now includes pure-AnLang drivers with matching libuv/Asio
reference drivers for repeating timers (`timer_repeat`), pipelined
request/response echo (`pipeline`), positional async file read/write (`file`,
4 KiB/64 KiB/1 MiB x sequential/random x read/write) and warm-cache DNS
(`dns_cache`), larger TCP cells (4096 connections x 20 messages x 64 B, 1 and
64 connections x 64 KiB payloads) and the portable `anio.file`
`submit_read_at`/`submit_write_at` API (kinds `8201`/`8202`). `bench/runner.py`
adds the corresponding schema-2 rows/metrics (`bytes_per_s`, `validated`,
timer RSS) and updates Phase 2 target-class reporting. `make
bench-workloads-test` (`tests/anio_bench_workloads_smoke.py`) runs the quick
native harness, validates the new rows/metrics/Markdown/Phase 2 markers,
checks positional file read/write correctness in interpreter and native modes,
and verifies interpreter/native parity of the four new AnLang drivers. The
committed full-matrix artifact below predates these rows; it is retained as
historical evidence and no full acceptance result is claimed for the new
classes until a quiet-host `--matrix` run is published.

### Phase 1/2 acceptance matrix — 2026-12-22, zwy-unbuntu26

Status: **Phase 1 gate FAIL** for the measured matrix (only the 1k
concurrent DNS burst cell fails; every timer, cancellation, TCP echo,
UDP echo and RSS cell passes) and **Phase 2 NOT_MET**; see the gate and
target sections below. This run adds the UDP echo, timer cancellation,
DNS burst and RSS-per-1k workloads to the existing timer storm and TCP
echo cells; it does not change engine code and does not claim a Phase 1
or Phase 2 pass.

Result artifacts: `bench/results/2026-12-22-zwy-unbuntu26.json` (schema 2; raw per-repetition runs, dependency commits, measurement, Phase 1 gate and Phase 2 target blocks) and `bench/results/2026-12-22-zwy-unbuntu26.md`.

Commands run from the repository root:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make test
ANLANG_ROOT=/home/zwy/AnLangCode make bench-matrix-test
# test helper runs:
#   ./bench/run.sh --quick --anl-mode both
#   ./bench/run.sh --matrix --reps 5
```

Environment, versions and flags:

| Item | Value |
| --- | --- |
| Host / kernel / arch | `zwy-unbuntu26`; `Linux 7.3.0-15-generic #15-Ubuntu SMP PREEMPT_DYNAMIC Mon Nov 30 18:49:54 UTC 2026`; `x86_64` |
| CPU | Intel(R) Core(TM) i7-14700K (28 logical CPUs); pinned CPU 0 via `sched_setaffinity`; DNS mock on CPU 27 |
| Compiler | Ubuntu clang version 22.1.8 (1ubuntu1) (`clang` / `clang++`) |
| anio | commit `2fc4ba1c13889a04849eb6cb4b66d20bca3c0a1a`; `anlangc 0.1.0`; `anlangc build -O2 (emits clang -O2)` |
| libuv | 1.51.0, tag `v1.51.0`, commit `5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b`, from `bench/.deps/libuv-v1.51.0`; `cmake Release; CFLAGS=-O2 -DNDEBUG` |
| Asio | standalone `asio-1-30-2`, commit `12e0ce9e0500bf0f247dbd1ae894272656456079`, from `bench/.deps/asio-1-30-2`; `CXXFLAGS=-std=c++17 -O2 -DNDEBUG -DASIO_STANDALONE` |
| Repetitions | 5 per row; medians reported; raw runs retained in JSON |
| Measurement | wait4(2) rusage of timed process tree; max RSS GNU time %M (child max RSS) |

#### Loop/timer storm (100k one-shot timers) and timer cancellation

| Workload | Impl | Backend | Units | Status | Throughput (/s) | p50 | p99 | Max | CPU% | Max RSS | RSS/1k timers |
| --- | --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| timer storm | anio | anlang-native | 100000 | ok | 6,630,995.4 | 7.405 ms | 8.985 ms | 9.026 ms | 95.9% | 7.6 MiB | 78.12 KiB |
| timer storm | libuv | libuv-c | 100000 | ok | 3,114,320.4 | 26.643 ms | 30.226 ms | 30.282 ms | 96.8% | 19.9 MiB | 204.2 KiB |
| timer storm | asio | asio-cpp | 100000 | ok | 3,448,795.4 | 18.592 ms | 25.489 ms | 25.630 ms | 93.8% | 39.2 MiB | 401.28 KiB |
| timer cancel | anio | anlang-native | 10000 | ok | 8,138,563.9 | 59 ns | 92 ns | 15.67 us | 63.3% | 2.5 MiB | 259.2 KiB |
| timer cancel | libuv | libuv-c | 10000 | ok | 5,065,609.8 | 127 ns | 234 ns | 30.08 us | 90.4% | 4.2 MiB | 427.2 KiB |
| timer cancel | asio | asio-cpp | 10000 | ok | 4,777,933.6 | 78 ns | 122 ns | 4.22 us | 68.0% | 7.2 MiB | 736.8 KiB |

Timer cancel `fired=0` for every stack; the cancel-phase `drain_ns` and
`schedule_ns` medians are in the JSON (Asio drain = aborted-wait handler
dispatch, outside the timed cancel loop).

#### TCP echo

| Conns | Payload | Messages/conn | Impl | Backend | Status | Throughput (msg/s) | p50 RTT | p99 RTT | CPU% | Max RSS |
| ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 64 B | 200 | anio | anlang-native | ok | 236,249.4 | 3.94 us | 9.86 us | 51.3% | 1.9 MiB |
| 1 | 64 B | 200 | libuv | libuv-c | ok | 191,534.7 | 5.00 us | 10.71 us | 56.3% | 2.4 MiB |
| 1 | 64 B | 200 | asio | asio-cpp | ok | 226,895.5 | 4.07 us | 14.22 us | 57.6% | 4.3 MiB |
| 1 | 4096 B | 200 | anio | anlang-native | ok | 226,431.1 | 4.04 us | 9.11 us | 48.6% | 1.9 MiB |
| 1 | 4096 B | 200 | libuv | libuv-c | ok | 175,440.9 | 5.25 us | 15.55 us | 57.2% | 2.4 MiB |
| 1 | 4096 B | 200 | asio | asio-cpp | ok | 203,427.1 | 4.44 us | 14.96 us | 59.9% | 4.4 MiB |
| 64 | 64 B | 200 | anio | anlang-native | ok | 248,340.2 | 255.73 us | 301.44 us | 97.2% | 2.1 MiB |
| 64 | 64 B | 200 | libuv | libuv-c | ok | 212,607.9 | 295.95 us | 427.58 us | 96.9% | 2.6 MiB |
| 64 | 64 B | 200 | asio | asio-cpp | ok | 220,153.3 | 286.34 us | 349.40 us | 96.5% | 4.4 MiB |
| 64 | 4096 B | 200 | anio | anlang-native | ok | 215,581.6 | 293.09 us | 338.91 us | 97.3% | 2.1 MiB |
| 64 | 4096 B | 200 | libuv | libuv-c | ok | 173,917.9 | 363.62 us | 432.29 us | 97.7% | 3.5 MiB |
| 64 | 4096 B | 200 | asio | asio-cpp | ok | 186,167.9 | 339.86 us | 401.61 us | 97.3% | 5.0 MiB |
| 256 | 64 B | 200 | anio | anlang-native | ok | 228,878.3 | 1.112 ms | 1.239 ms | 98.7% | 2.4 MiB |
| 256 | 64 B | 200 | libuv | libuv-c | ok | 188,469.1 | 1.346 ms | 1.527 ms | 99.2% | 3.5 MiB |
| 256 | 64 B | 200 | asio | asio-cpp | ok | 201,552.3 | 1.259 ms | 1.458 ms | 99.1% | 4.8 MiB |
| 256 | 4096 B | 200 | anio | anlang-native | ok | 195,909.3 | 1.301 ms | 1.450 ms | 99.1% | 2.3 MiB |
| 256 | 4096 B | 200 | libuv | libuv-c | ok | 153,208.9 | 1.655 ms | 1.963 ms | 99.3% | 6.5 MiB |
| 256 | 4096 B | 200 | asio | asio-cpp | ok | 167,123.5 | 1.514 ms | 1.771 ms | 99.1% | 6.7 MiB |

#### UDP echo

| Conns | Payload | Messages/conn | Impl | Backend | Status | Throughput (pkt/s) | p50 RTT | p99 RTT | CPU% | Max RSS |
| ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 64 B | 200 | anio | anlang-native | ok | 296,942.1 | 3.17 us | 4.04 us | 82.3% | 1.9 MiB |
| 1 | 64 B | 200 | libuv | libuv-c | ok | 212,570.6 | 4.48 us | 8.70 us | 50.7% | 2.4 MiB |
| 1 | 64 B | 200 | asio | asio-cpp | ok | 256,766.4 | 3.65 us | 9.45 us | 50.7% | 4.4 MiB |
| 1 | 4096 B | 200 | anio | anlang-native | ok | 270,371.8 | 3.49 us | 7.42 us | 86.0% | 1.9 MiB |
| 1 | 4096 B | 200 | libuv | libuv-c | ok | 193,521.7 | 4.88 us | 9.20 us | 51.7% | 2.4 MiB |
| 1 | 4096 B | 200 | asio | asio-cpp | ok | 242,944.3 | 3.76 us | 17.09 us | 52.9% | 4.4 MiB |
| 64 | 64 B | 200 | anio | anlang-native | ok | 315,752.4 | 201.63 us | 235.51 us | 97.1% | 2.1 MiB |
| 64 | 64 B | 200 | libuv | libuv-c | ok | 223,925.3 | 281.95 us | 318.91 us | 96.9% | 2.6 MiB |
| 64 | 64 B | 200 | asio | asio-cpp | ok | 253,164.7 | 251.34 us | 290.10 us | 98.1% | 4.3 MiB |
| 64 | 4096 B | 200 | anio | anlang-native | ok | 280,553.5 | 225.00 us | 263.38 us | 96.2% | 2.1 MiB |
| 64 | 4096 B | 200 | libuv | libuv-c | ok | 194,957.2 | 322.87 us | 387.84 us | 97.3% | 3.7 MiB |
| 64 | 4096 B | 200 | asio | asio-cpp | ok | 225,496.0 | 281.54 us | 336.16 us | 97.3% | 5.0 MiB |
| 256 | 64 B | 200 | anio | anlang-native | ok | 291,486.2 | 866.73 us | 984.21 us | 98.9% | 2.3 MiB |
| 256 | 64 B | 200 | libuv | libuv-c | ok | 206,953.1 | 1.224 ms | 1.365 ms | 99.2% | 3.5 MiB |
| 256 | 64 B | 200 | asio | asio-cpp | ok | 232,688.4 | 1.092 ms | 1.261 ms | 99.1% | 4.7 MiB |
| 256 | 4096 B | 200 | anio | anlang-native | ok | 242,999.0 | 1.045 ms | 1.187 ms | 98.8% | 2.3 MiB |
| 256 | 4096 B | 200 | libuv | libuv-c | ok | 169,772.4 | 1.488 ms | 1.841 ms | 99.1% | 7.5 MiB |
| 256 | 4096 B | 200 | asio | asio-cpp | ok | 190,778.5 | 1.324 ms | 1.582 ms | 98.8% | 6.8 MiB |

#### DNS burst (local UDP mock resolver, 1000 concurrent lookups)

| Impl | Backend | Status | Throughput (resolves/s) | p50 | p99 | Max | CPU% | Max RSS |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| anio | anlang-native | ok | 7,941.6 | 62.599 ms | 88.481 ms | 88.939 ms | 98.7% | 65.1 MiB |
| libuv | libuv-c | ok | 107,011.5 | 4.010 ms | 5.445 ms | 5.479 ms | 61.2% | 3.5 MiB |
| asio | asio-cpp | ok | 105,500.6 | 3.603 ms | 5.292 ms | 5.357 ms | 65.2% | 5.6 MiB |

#### RSS per 1k timers and 1k connections

| Kind | Units | Impl | Backend | Status | Max RSS | RSS/1k | CPU% |
| --- | ---: | --- | --- | --- | ---: | ---: | ---: |
| timers | 1000 | anio | anlang-native | ok | 1.9 MiB | 1.9 MiB | 60.4% |
| timers | 1000 | libuv | libuv-c | ok | 2.7 MiB | 2.7 MiB | 64.2% |
| timers | 1000 | asio | asio-cpp | ok | 4.6 MiB | 4.6 MiB | 77.4% |
| connections | 1000 | anio | anlang-native | ok | 1.9 MiB | 1.9 MiB | 92.1% |
| connections | 1000 | libuv | libuv-c | ok | 3.7 MiB | 3.7 MiB | 91.8% |
| connections | 1000 | asio | asio-cpp | ok | 5.6 MiB | 5.6 MiB | 93.3% |

#### Phase 1 gate

Overall: **FAIL** — geomean throughput ratio 1.0261x, geomean p99 ratio 0.8906x. Failing cell(s):

- DNS burst `1000 lookups`: throughput ratio 0.0742x (libuv), p50 ratio 17.3735x (asio), p99 ratio 16.7198x (asio).

| Workload | Params | Status | Throughput/RSS ratio (better ref) | p50 ratio | p99 ratio |
| --- | --- | --- | ---: | ---: | ---: |
| timer | `{"delay_ms": 0, "timers": 100000}` | ok | 1.9227x (asio) | 0.3983x (asio) | 0.3525x (asio) |
| timer_cancel | `{"timers": 10000}` | ok | 1.6066x (libuv) | 0.7564x (asio) | 0.7541x (asio) |
| tcp | `{"connections": 1, "messages": 200, "payload": 64}` | ok | 1.0412x (asio) | 0.9681x (asio) | 0.9201x (libuv) |
| tcp | `{"connections": 1, "messages": 200, "payload": 4096}` | ok | 1.1131x (asio) | 0.9098x (asio) | 0.6088x (asio) |
| tcp | `{"connections": 64, "messages": 200, "payload": 64}` | ok | 1.1280x (asio) | 0.8931x (asio) | 0.8628x (asio) |
| tcp | `{"connections": 64, "messages": 200, "payload": 4096}` | ok | 1.1580x (asio) | 0.8624x (asio) | 0.8439x (asio) |
| tcp | `{"connections": 256, "messages": 200, "payload": 64}` | ok | 1.1356x (asio) | 0.8833x (asio) | 0.8495x (asio) |
| tcp | `{"connections": 256, "messages": 200, "payload": 4096}` | ok | 1.1722x (asio) | 0.8593x (asio) | 0.8186x (asio) |
| udp | `{"connections": 1, "messages": 200, "payload": 64}` | ok | 1.1565x (asio) | 0.8694x (asio) | 0.4646x (libuv) |
| udp | `{"connections": 1, "messages": 200, "payload": 4096}` | ok | 1.1129x (asio) | 0.9283x (asio) | 0.8057x (libuv) |
| udp | `{"connections": 64, "messages": 200, "payload": 64}` | ok | 1.2472x (asio) | 0.8022x (asio) | 0.8118x (asio) |
| udp | `{"connections": 64, "messages": 200, "payload": 4096}` | ok | 1.2442x (asio) | 0.7992x (asio) | 0.7835x (asio) |
| udp | `{"connections": 256, "messages": 200, "payload": 64}` | ok | 1.2527x (asio) | 0.7938x (asio) | 0.7808x (asio) |
| udp | `{"connections": 256, "messages": 200, "payload": 4096}` | ok | 1.2737x (asio) | 0.7889x (asio) | 0.7500x (asio) |
| dns | `{"lookups": 1000}` | fail | 0.0742x (libuv) | 17.3735x (asio) | 16.7198x (asio) |
| rss | `{"delay_ms": 0, "kind": "timers", "timers": 1000}` | ok | rss 0.7048x (libuv) | - | - |
| rss | `{"connections": 1000, "kind": "connections", "messages": 1, "payload": 64}` | ok | rss 0.5058x (libuv) | - | - |

#### Phase 2 target (+30–50%)

Overall: **NOT_MET** — measured-cell geomean throughput uplift +0.0261, geomean p99 reduction +0.1094; classes with >= +30% uplift: 2, >= +50%: 2. Phase 1 parity did not pass and the
pipelined request/response and file I/O target classes are unverified, so no
Phase 2 claim is made.

| Workload class | Cells | Geomean throughput ratio | Uplift | Geomean p99 ratio | p99 reduction | Phase 1 parity |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| dns | 1 | 0.0742x | -0.9258 | 16.7198x | -15.7198 | fail |
| tcp | 6 | 1.1239x | +0.1239 | 0.8106x | +0.1894 | pass |
| timer | 1 | 1.9227x | +0.9227 | 0.3525x | +0.6475 | pass |
| timer_cancel | 1 | 1.6066x | +0.6066 | 0.7541x | +0.2459 | pass |
| udp | 6 | 1.2131x | +0.2131 | 0.7201x | +0.2799 | pass |

Unverified workload classes in that historical artifact (the expanded slice
above now implements repeating timers, pipelined request/response, file
read/write, larger TCP cells and warm-cache DNS lookups; the artifact itself
predates those drivers):

- pipelined request/response (no bench driver in that run; workload class unverified)
- file read/write (no async file module in that tree snapshot; workload class unverified)
- repeating timers 10k (driver not implemented in that run; unverified)
- TCP 4096 connections / 64 KiB payloads (cells not in that run; unverified)
- DNS warm-cache lookups (cache benchmark not compared in that run; unverified)

Notes, root cause and gaps:

- **DNS burst regression is real, not noise**: anio 7,941.6 resolves/s
  (62.599 ms p50) vs libuv 107,011.5/s and Asio 105,500.6/s;
  anio max RSS is 65.1 MiB vs 3.5 MiB/5.6 MiB. The measured submit phase alone takes
  35.274 ms for 1000 queries vs 4.213 ms/5.294 ms for the references. Observed causes to
  investigate in the engine lane: `anio.dns.submit_query` allocates a
  65,535-byte receive buffer per in-flight query and the op model scans
  its slot table linearly per `op_begin`/dispatch/completion; the DNS
  driver consumes completion records by index (no per-op polling loop)
  so the driver itself does not add table scans. This needs an engine
  follow-up before a Phase 1 DNS parity claim; no engine changes were
  made in this benchmark-only change.
- **TCP/UDP echo**: all 12 full-size TCP and UDP cells pass throughput,
  p50 and p99 in this run; the earlier 2026-12-22 reruns and baseline
  show that the 1-connection p99 cells are sensitive to host/CPU tail
  noise and have failed in other runs (reported, not hidden).
- **RSS cells**: anio is below both references on the 1,000-timer and
  1,000-connection cells (see table); RSS numbers include
  runtime/process baseline.
- **Unverified classes and platforms (historical run)**: repeating timers
  (10k), pipelined request/response, file I/O, Unix sockets, TCP 4096
  connections / 64 KiB payloads, DNS warm-cache lookups and a sanitizer gate
  were unimplemented/unverified in that run; the expanded slice implements the
  first five and smoke-tests them, while Unix sockets, non-loopback workloads,
  sanitizer gates and other platforms remain unverified; only Linux x86_64
  epoll was measured here, other platforms remain unknown.

### Phase 1 baseline — 2026-12-21, zwy-unbuntu26

Status: **PASS** for the workload classes implemented by `bench/run.sh`
(one-shot loop/timer storm and loopback TCP echo) against libuv 1.51.0 and
standalone Asio 1.30.2. This is **not** a full Phase 1 acceptance across the
entire matrix: repeating timers, pipelined request/response, UDP echo, file
I/O, DNS burst, cancellation stress and the larger connection/payload cells
are not implemented by the harness yet (see the workload matrix above and
gaps below).

Result artifact: `bench/results/2026-12-21-zwy-unbuntu26.json` (schema 1;
includes raw per-repetition records, dependency commits, measurement method
and the computed gate block).

Commands run from the repository root (measured code at anio commit
`13147a4eae52aefaeffad408bcbb2f2c7d865f24`):

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make test
ANLANG_ROOT=/home/zwy/AnLangCode make tcp-test
ANLANG_ROOT=/home/zwy/AnLangCode make op-test
ANLANG_ROOT=/home/zwy/AnLangCode make udp-test
ANLANG_ROOT=/home/zwy/AnLangCode make bench-test
ANLANG_ROOT=/home/zwy/AnLangCode ./bench/run.sh --full --reps 9
```

Environment, versions and flags:

| Item | Value |
| --- | --- |
| Host / kernel / arch | `zwy-unbuntu26`; `Linux 7.3.0-15-generic #15-Ubuntu SMP PREEMPT_DYNAMIC Mon Nov 30 18:49:54 UTC 2026`; `x86_64` |
| CPU | Intel(R) Core(TM) i7-14700K (28 logical CPUs); pinned CPU 0 via `sched_setaffinity` |
| Compiler | Ubuntu clang version 22.1.8 (1ubuntu1) (`clang` / `clang++`) |
| anio | commit `13147a4eae52aefaeffad408bcbb2f2c7d865f24`; `anlangc 0.1.0`; `anlangc build -O2` (emits clang `-O2`) |
| libuv | 1.51.0, tag `v1.51.0`, commit `5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b` (built from source by harness, CMake Release, same clang, `-O2 -DNDEBUG`) |
| Asio | standalone `asio-1-30-2` (header-only), commit `12e0ce9e0500bf0f247dbd1ae894272656456079`, same `clang++`, `-std=c++17 -O2 -DNDEBUG -DASIO_STANDALONE` |
| Repetitions | 9 per row; medians reported; raw runs retained in JSON |
| Measurement | CPU from `wait4(2)` rusage; max RSS from GNU time `%M`; pinned CPU inherited by driver children |

Harness fixes made while producing this baseline: the libuv timer driver now
measures wake latency against the same `clock_gettime(CLOCK_MONOTONIC)`
scheduling deadline as the anio and Asio drivers instead of libuv's internal
millisecond/coarse loop clock (which inflated libuv latency by ~1.4 ms in the
quick smoke); `bench/run.sh` records resolved reference commits in metadata;
`bench/runner.py` records the commit hashes and computes the Phase 1 gate.

#### Loop/timer storm (one-shot timers)

| Impl | Backend | Timers | Status | Throughput (timers/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | Notes |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| anio | anlang-native | 100000 | ok | 5,329,334.5 | 9.578 ms | 12.104 ms | 12.145 ms | 94.6% | 7.2 MiB | |
| libuv | libuv-c | 100000 | ok | 3,256,119.0 | 25.327 ms | 28.662 ms | 28.725 ms | 94.0% | 19.9 MiB | |
| asio | asio-cpp | 100000 | ok | 3,826,414.1 | 16.847 ms | 22.767 ms | 22.884 ms | 93.2% | 39.2 MiB | |

Timer deadlines are captured per timer during the scheduling loop and the loop
is drained after all 100,000 timers are scheduled; latency therefore includes
the scheduling time of the remaining timers, identically for all three stacks.
`schedule_ns` is recorded in the JSON.

#### TCP echo

| Conns | Payload | Messages/conn | Impl | Backend | Status | Throughput (msg/s) | p50 RTT | p99 RTT | CPU% | Max RSS | Notes |
| ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 64 B | 200 | anio | anlang-native | ok | 266,561.8 | 3.65 us | 5.00 us | 82.8% | 1.9 MiB | |
| 1 | 64 B | 200 | libuv | libuv-c | ok | 215,988.1 | 4.32 us | 8.39 us | 50.3% | 2.4 MiB | |
| 1 | 64 B | 200 | asio | asio-cpp | ok | 237,204.6 | 3.95 us | 13.24 us | 53.9% | 4.3 MiB | |
| 1 | 4096 B | 200 | anio | anlang-native | ok | 233,455.3 | 4.05 us | 6.38 us | 49.6% | 1.9 MiB | |
| 1 | 4096 B | 200 | libuv | libuv-c | ok | 179,464.3 | 5.11 us | 16.43 us | 57.0% | 2.4 MiB | |
| 1 | 4096 B | 200 | asio | asio-cpp | ok | 205,028.3 | 4.40 us | 9.99 us | 59.8% | 4.3 MiB | |
| 64 | 64 B | 200 | anio | anlang-native | ok | 258,245.6 | 244.29 us | 309.01 us | 96.8% | 1.9 MiB | |
| 64 | 64 B | 200 | libuv | libuv-c | ok | 213,539.9 | 294.30 us | 395.78 us | 98.1% | 2.6 MiB | |
| 64 | 64 B | 200 | asio | asio-cpp | ok | 226,900.3 | 277.03 us | 359.28 us | 97.0% | 4.3 MiB | |
| 64 | 4096 B | 200 | anio | anlang-native | ok | 220,578.9 | 286.26 us | 342.85 us | 97.5% | 1.9 MiB | |
| 64 | 4096 B | 200 | libuv | libuv-c | ok | 183,165.9 | 345.91 us | 432.20 us | 97.7% | 3.5 MiB | |
| 64 | 4096 B | 200 | asio | asio-cpp | ok | 195,199.8 | 323.12 us | 388.19 us | 98.0% | 5.0 MiB | |
| 256 | 64 B | 200 | anio | anlang-native | ok | 234,592.6 | 1.084 ms | 1.223 ms | 99.1% | 2.3 MiB | |
| 256 | 64 B | 200 | libuv | libuv-c | ok | 182,326.9 | 1.373 ms | 1.697 ms | 99.1% | 3.5 MiB | |
| 256 | 64 B | 200 | asio | asio-cpp | ok | 203,981.5 | 1.248 ms | 1.412 ms | 99.1% | 4.7 MiB | |
| 256 | 4096 B | 200 | anio | anlang-native | ok | 192,998.8 | 1.312 ms | 1.473 ms | 99.1% | 2.3 MiB | |
| 256 | 4096 B | 200 | libuv | libuv-c | ok | 142,582.7 | 1.786 ms | 2.053 ms | 99.1% | 6.6 MiB | |
| 256 | 4096 B | 200 | asio | asio-cpp | ok | 162,290.2 | 1.562 ms | 1.879 ms | 99.3% | 6.7 MiB | |

Byte throughput (`bytes_per_s`) is recorded in the JSON for every TCP row.

#### Phase 1 gate

Overall: **PASS** — every measured cell meets throughput >= 0.97x and
p50/p99 latency <= 1.05x of the better reference, and geomean throughput is
1.1773x (>= 1.00x). Geomean p99 ratio is 0.7240x.

| Workload | Params | Status | Throughput ratio (better ref) | p50 ratio | p99 ratio |
| --- | --- | --- | ---: | ---: | ---: |
| timer | `{"delay_ms":0,"timers":100000}` | ok | 1.3928x (asio) | 0.5685x (asio) | 0.5316x (asio) |
| tcp | `{"connections":1,"messages":200,"payload":64}` | ok | 1.1238x (asio) | 0.9253x (asio) | 0.5954x (libuv) |
| tcp | `{"connections":1,"messages":200,"payload":4096}` | ok | 1.1386x (asio) | 0.9196x (asio) | 0.6387x (asio) |
| tcp | `{"connections":64,"messages":200,"payload":64}` | ok | 1.1381x (asio) | 0.8818x (asio) | 0.8601x (asio) |
| tcp | `{"connections":64,"messages":200,"payload":4096}` | ok | 1.1300x (asio) | 0.8859x (asio) | 0.8832x (asio) |
| tcp | `{"connections":256,"messages":200,"payload":64}` | ok | 1.1501x (asio) | 0.8689x (asio) | 0.8663x (asio) |
| tcp | `{"connections":256,"messages":200,"payload":4096}` | ok | 1.1892x (asio) | 0.8405x (asio) | 0.7837x (asio) |

Ratios are `anio / better of (libuv, asio)` per metric; better throughput is
the maximum, better latency the minimum. p50 and p99 are both checked against
the 1.05x bound. Quick-mode rows are smoke checks only and are not used for
the gate.

#### Noise, gaps and follow-ups (2026-12-21 baseline)

- **Tail-latency noise**: an earlier `./bench/run.sh --full` (5 repetitions,
  same commit) passed throughput and p50 on every cell but showed p99 ratios
  of 1.12x and 1.11x on the two 256-connection cells (anio p99 1.53 ms vs
  Asio 1.36 ms on 256 x 64 B). The host carried desktop background load
  (loadavg ~3-4) and pinned CPU 0 shares a core with sibling CPU 1; with
  51,200 messages per run, one ~1 ms host preemption moves ~1% of samples.
  Eight standalone reruns of the 256-connection 64 B drivers pinned to CPU 0
  were stable (anio p99 1.16-1.36 ms, libuv 1.33-1.63 ms, Asio 1.29-1.55 ms).
  The published result uses 9 repetitions for a more stable median; a quiet,
  CPU-isolated host remains a follow-up for tail-latency claims and Phase 2.
- **Functional/sanitizer gates**: `make test`, `tcp-test`, `op-test`,
  `udp-test` pass in interpreter and native modes, and `make bench-test`
  (`--quick --anl-mode both`) passes with both anio backends plus libuv/Asio
  rows. The repository CI (`.github/workflows/ci.yml`) currently runs only
  `tests/anio_timer_smoke.py` and defines no sanitizer job, so no sanitizer
  result is claimed here; adding a sanitizer gate before full Phase 1
  acceptance remains required.
- **Unimplemented harness rows (at the 2026-12-21 baseline)**: repeating timers
  (10k), pipelined request/response, UDP echo, file I/O, DNS burst,
  cancellation stress, and TCP cells at 4096 connections / 64 KiB payloads.
  The 2026-12-22 matrix above added UDP echo, DNS burst and timer cancellation;
  repeating timers, pipelined request/response, file I/O, 4096-connection / 64
  KiB cells and DNS warm-cache lookups remain unverified.
- **Unverified platforms**: only Linux x86_64 was measured; other platforms
  remain unknown. Phase 2 tuning started with the engine hot-path slice below;
  the later opt-in Phase 2 io_uring slice is documented at the end of this file.

### Rerun evidence — 2026-12-22, zwy-unbuntu26

Two full reruns were archived on the same host/compiler stack at anio engine
commit `b39852f92b27fcf8e05e834b19e4261a61d4123a` (`anio_src_sha256`
`a9c524bac5b9384b9761d27c8b92287bdc715e15f588e09751cf2ea076a10e50`):

| Run | Command | Result artifacts | Gate |
| --- | --- | --- | --- |
| 1 | `./bench/run.sh --full --reps 5` | `docs/evidence/bench-2026-12-22-reps5.json` / `.md`; `docs/evidence/bench-2026-12-22.log` | FAIL (geomean tput 1.1349x, p99 0.9492x; TCP 1x64 B p99 ratio 2.5277x) |
| 2 | `./bench/run.sh --full --reps 9` | `docs/evidence/bench-2026-12-22-reps9.json` / `.md` (archived from `bench/results/2026-12-22-zwy-unbuntu26.*` before the matrix run); `docs/evidence/bench-2026-12-22-reps9.log` | FAIL (geomean tput 1.1700x, p99 0.8612x; TCP 1x4096 B p99 ratio 1.1655x) |

Both runs are published; the failing cell differs between them, consistent
with host/VM tail-latency noise on CPU 0 rather than a stable regression. The
2026-12-21 baseline above still records its PASS; this rerun does **not** claim
a Phase 1 PASS and makes no Phase 2 claim. Full per-cell tables and raw
repetitions are in the JSON/Markdown artifacts and the cross-platform evidence
document `docs/evidence/ANIO_EVIDENCE.md`.

### Phase 2 evidence slice — Linux io_uring vs epoll — 2026-12-22, zwy-unbuntu26

Status: **Phase 2 +30–50% target NOT MET; parity/regression gate FAIL**.
Published as measured, with no claim of improvement. Result artifact:
`bench/results/linux-2026-12-22-zwy-unbuntu26.json` (schema 1, raw per-run
records, gate and phase2 blocks) and its `.md` summary. Measured code is anio
engine commit `61934d02b36a9ae2a97e4c7cde00bef5bfb6617d`; this changeset adds
only benchmark drivers/harness/tests/docs (no engine changes).

Commands run from the repository root:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode ./bench/run_uring.sh --full --reps 5
ANLANG_ROOT=/home/zwy/AnLangCode make uring-bench-test
```

The full command exited non-zero because the default parity gate failed on the
TCP cells; the JSON/Markdown artifacts were still written and are the source
of the tables below.

Environment and flags:

| Item | Value |
| --- | --- |
| Host / kernel / arch | `zwy-unbuntu26`; `Linux 7.3.0-15-generic #15-Ubuntu SMP PREEMPT_DYNAMIC Mon Nov 30 18:49:54 UTC 2026`; `x86_64` |
| CPU | Intel(R) Core(TM) i7-14700K (28 logical CPUs); pinned CPU 0 via `sched_setaffinity` |
| anio | commit `61934d02b36a9ae2a97e4c7cde00bef5bfb6617d`; `anlangc 0.1.0`; `anlangc build -O2` (emits clang `-O2`) |
| io_uring probe | `URING_PROBE probe=0 raw=0` (available; real kernel io_uring) |
| Workloads | timer 100000 one-shot; TCP 1/16 conns x 64B/4096B x 200 msgs; op 100000 (`batch=2048`) |
| Repetitions | 5 per row; medians reported; raw runs retained in JSON |
| Measurement | CPU from `wait4(2)` rusage; max RSS from GNU time `%M`; pinned CPU inherited by driver children |

#### Loop/timer storm (one-shot timers)

| Backend | Timers | Status | Throughput (timers/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | IO/e ratio tput / p50 / p99 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| epoll | 100000 | ok | 6,012,407.3 | 8.132 ms | 9.922 ms | 9.968 ms | 92.1% | 7.7 MiB | - |
| io_uring | 100000 | ok | 6,139,246.1 | 8.002 ms | 9.640 ms | 9.687 ms | 90.8% | 7.8 MiB | 1.0211x / 0.9841x / 0.9716x |

`schedule_ns` medians are 6,573,210 ns (epoll) and 6,616,121 ns (io_uring).

#### Loopback TCP echo

| Backend | Conns | Payload | Msgs/conn | Status | Throughput (msg/s) | p50 RTT | p99 RTT | Max RTT | CPU% | Max RSS | IO/e ratio tput / p50 / p99 |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| epoll | 1 | 64 B | 200 | ok | 225,271.9 | 4.19 us | 11.84 us | 27.25 us | 58.3% | 1.9 MiB | - |
| io_uring | 1 | 64 B | 200 | ok | 164,925.2 | 5.62 us | 12.84 us | 26.95 us | 61.6% | 1.9 MiB | 0.7321x / 1.3418x / 1.0847x |
| epoll | 1 | 4096 B | 200 | ok | 177,747.3 | 5.11 us | 12.69 us | 29.05 us | 62.0% | 1.9 MiB | - |
| io_uring | 1 | 4096 B | 200 | ok | 137,539.0 | 6.75 us | 13.47 us | 31.58 us | 68.6% | 1.9 MiB | 0.7738x / 1.3220x / 1.0613x |
| epoll | 16 | 64 B | 200 | ok | 231,816.4 | 67.17 us | 92.21 us | 128.08 us | 91.9% | 1.9 MiB | - |
| io_uring | 16 | 64 B | 200 | ok | 180,074.8 | 84.10 us | 146.31 us | 156.44 us | 94.3% | 1.9 MiB | 0.7768x / 1.2520x / 1.5867x |
| epoll | 16 | 4096 B | 200 | ok | 199,672.0 | 78.05 us | 111.77 us | 143.56 us | 95.6% | 1.9 MiB | - |
| io_uring | 16 | 4096 B | 200 | ok | 160,402.8 | 96.30 us | 133.88 us | 179.14 us | 94.7% | 1.9 MiB | 0.8033x / 1.2340x / 1.1979x |

#### Operation model lifecycle

| Backend | Ops | Status | Throughput (ops/s) | p50 | p99 | Max | CPU% | Max RSS | IO/e ratio tput / p50 / p99 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| epoll | 100000 | ok | 7,069,376.5 | 46 ns | 55 ns | 22.95 us | 89.3% | 2.8 MiB | - |
| io_uring | 100000 | ok | 7,262,188.4 | 45 ns | 49 ns | 25.88 us | 91.2% | 2.7 MiB | 1.0273x / 0.9783x / 0.8909x |

#### Gate and Phase 2 assessment

Gate criteria: per-cell io_uring/epoll throughput >= 0.97x and p50/p99 ratio
<= 1.05x. Overall: **FAIL** on all four TCP cells (throughput 0.73–0.80x,
p50 1.23–1.34x, p99 1.06–1.59x); timer and op cells pass. Geomean ratios:
throughput 0.8476x, p50 1.1755x, p99 1.1123x, max RSS 1.0049x.

Phase 2 +30–50% target: **NOT MET**. Measured geomean throughput uplift is
**-15.24%** (0.8476x) and the best cell is **+2.73%** (op lifecycle); geomean
p99 ratio is 1.1123x (**11.23% worse**, not reduced) and geomean p50 is
17.55% worse. Neither target branch (geomean uplift >= +30% with at least one
workload >= +50%, or geomean p99 reduction >= 30% without throughput
regression) is met. Timer and op cells keep RSS parity (geomean RSS 1.0049x).

#### Comparison with existing libuv/Asio data and difference sources

The existing libuv 1.51.0 / standalone Asio 1.30.2 rerun on this same host
(2026-12-22, 9 reps, engine commit `b39852f`) measured anio epoll native at:
timer 4,384,413.3 timers/s, p50 11.620 ms, p99 14.610 ms, 7.2 MiB RSS;
TCP 1x64 B 199,540.3 msg/s, p50 4.75 us, p99 9.64 us; TCP 1x4096 B
166,573.8 msg/s, p50 5.45 us, p99 14.69 us; TCP 64x64 B 219,116.4 msg/s,
p50 287.08 us, p99 358.60 us; TCP 64x4096 B 193,913.5 msg/s, p50 325.90 us,
p99 401.15 us. In that run libuv/Asio were slower on throughput and higher on
RSS (for example timer: libuv 2,672,938.4/s, 19.9 MiB; Asio 3,209,600.5/s,
39.2 MiB; TCP 1x64 B: libuv 155,698.5 msg/s, Asio 157,098.7 msg/s).

- **Cross-run numbers are not apples-to-apples**: the 2026-12-22 rerun used
  `bench/run.sh --full --reps 9` and its own epoll numbers already vary from
  this 5-rep io_uring slice (timer 4.38M vs 6.01M/s, TCP 1x64 B 199.5k vs
  225.3k msg/s) on the shared CPU-0 host; only same-run epoll/io_uring ratios
  are used for the gate. The new harness caps TCP at 16 connections because
  the io_uring backend has 64 fd-registration slots; there is no 64/256-cell
  comparison in this artifact.
- **anio epoll vs libuv/Asio**: the anio loop is a single-threaded polling
  loop with pre-sized arena tables, a binary-heap timer array, direct epoll
  readiness dispatch and pre-allocated op/completion records, while libuv and
  Asio carry general handle/allocator layers; this is visible in lower RSS
  (1.9 MiB TCP, 2.8 MiB op, 7.7 MiB 100k timers) and the timer throughput
  lead in the Phase 1 baseline.
- **io_uring vs epoll in this slice**: shared loop/timer/op bookkeeping makes
  timer and generic op cells near parity (1.02x/1.03x throughput). The TCP
  gap comes from the current Phase 1 io_uring mapping: `add_fd` arms one
  `IORING_OP_POLL_ADD` per registration and re-arms after every delivery,
  `poll` submits/harvests through `io_uring_enter`/`io_uring_peek` with
  tracked internal timeout SQEs, and requests use ring-owned buffers and
  bounded 128-slot/64-fd tables; there is no multishot accept/recv, provided
  buffer ring, SQPOLL, registered files/buffers or batched submission yet.
  That re-arm and SQE/CQE round-trip per echo readiness explains the 0.73–0.80x
  TCP throughput and 1.06–1.59x p99 regression; Phase 2 tuning was not
  implemented in that slice (the later Phase 2 engine hot-path and opt-in
  Phase 2 io_uring slices are documented below). Other platforms remain
  unverified.

### Phase 2 engine hot-path slice — 2026-12-22, zwy-unbuntu26

Status: **measured** before/after on the same host, kernel, compiler and
benchmark command (`./bench/run.sh --full --reps 9 --anl-mode native`, medians
of 9 repetitions, native anio rows). Before artifact:
`bench/results/2026-12-22-zwy-unbuntu26-perf-before.json` (measured at commit
`9fd8312`); after artifact: `bench/results/2026-12-22-zwy-unbuntu26-perf-after.json`
(measured at commit `ca230be`). These slice artifacts are kept separate from
the 2026-12-22 `bench/results/2026-12-22-zwy-unbuntu26.json/.md` matrix result
measured on `main` (arena/io_uring/DNS/TLS/UDP harness) above. Both artifacts
retain raw per-repetition runs and the Phase 1 gate block.

Optimizations in this slice (all pure AnLang in `src/anio.anl`):

- 24-byte timer heap records (dropped unused reserved word), geometric heap
  growth via `bytes.reserve` + `bytes.set_len` instead of per-byte
  `bytes.append_u8` loops, and an immediate-deadline fast path for zero-delay
  timers (no clock read per `timer_start`).
- Inline ready-entry writes in `fire_due`/`collect_io`, clearing IOCP metadata
  only when that buffer exists, and avoiding double metadata clears.
- 96-byte op records (dropped four reserved words) and geometric op-table
  growth up to 16384 slots.
- Idle-loop `poll` fast path: skip clock read, wait computation, timer/op
  scans and ready op-dispatch when there are no timers and no pending ops, plus
  pending-count guards on op deadline/readiness scans.
- Leaner ready accessors (inlined 16-byte entry stride); loop validity in the
  merged tree keeps the arena handle's `bytes.is_live`/self-handle/magic check
  so stale/forged handle rejection is unchanged.

#### Loop/timer storm (one-shot timers)

| Metric | Before (`9fd8312`) | After (`ca230be`) | Change |
| --- | ---: | ---: | ---: |
| Throughput (timers/s) | 4,937,514.5 | 16,738,553.2 | 3.39x (+239.0%) |
| Schedule time (`schedule_ns`) | 7.263 ms | 3.465 ms | -52.3% |
| p50 latency | 10.112 ms | 3.004 ms | -70.3% |
| p99 latency | 12.878 ms | 5.917 ms | -54.1% |
| Max latency | 12.922 ms | 5.974 ms | -53.8% |
| CPU% | 92.0% | 82.2% | -10.6% |
| Max RSS | 7.2 MiB | 6.4 MiB | -11.8% |

#### TCP echo (loopback, 200 messages/connection)

| Conns | Payload | Throughput before (msg/s) | Throughput after (msg/s) | Δ throughput | p50 before | p50 after | p99 before | p99 after |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 64 B | 244,264.9 | 262,665.1 | +7.5% | 3.97 us | 3.67 us | 7.50 us | 6.71 us |
| 1 | 4096 B | 206,711.1 | 221,075.1 | +6.9% | 4.38 us | 4.10 us | 10.21 us | 9.13 us |
| 64 | 64 B | 234,406.5 | 249,077.3 | +6.3% | 270.02 us | 253.69 us | 323.08 us | 301.18 us |
| 64 | 4096 B | 204,160.4 | 217,067.7 | +6.3% | 309.78 us | 291.61 us | 371.59 us | 340.98 us |
| 256 | 64 B | 209,842.8 | 224,761.8 | +7.1% | 1.208 ms | 1.129 ms | 1.470 ms | 1.350 ms |
| 256 | 4096 B | 173,401.4 | 188,567.9 | +8.7% | 1.465 ms | 1.341 ms | 1.723 ms | 1.538 ms |

Max RSS for every TCP cell was 1.9 MiB (256 connections: 2.4 MiB before,
2.3 MiB after). The Phase 1 gate against libuv 1.51.0 and Asio 1.30.2 was
**PASS** for both artifacts: geomean throughput ratio 1.1894x -> 1.4006x and
geomean p99 ratio 0.8076x -> 0.7088x (anio / better reference).

Host background load during these runs averaged ~4-5 (shared desktop host), so
the full-suite TCP deltas include noise. An interleaved direct A/B of the native
TCP driver binaries on CPU 0 (11 runs each, alternating order) measured median
elapsed time 1,076,035 -> 1,048,144 ns (-2.6%) at 1 connection x 64 B and
54,301,963 -> 52,618,618 ns (-3.1%) at 64 connections x 64 B; the full-suite
medians above moved in the same direction across every cell. A `strace -c`
sample of the 1-connection driver shows `sendto` (4000), `recvfrom` (4000) and
`epoll_wait` (4001) dominate wall time, so large TCP gains still require
io_uring/IOCP batching, multishot and buffer-reuse work rather than loop-only
tuning. This slice does not claim the Phase 2 +30-50% target across the full
matrix; it records measured engine-level improvements without fabricating
results. The table above records the slice's same-host before/after artifacts
as measured before merging with the arena/io_uring/DNS/TLS work; the merged
tree preserves the optimizations with arena-backed tables and is checked by
`make perf-test`.

### Phase 2 opt-in io_uring slice — 2026-12-22, zwy-unbuntu26 (native)

Status: **measured sample archived; comparison gate PASS under the stated
criteria; no Phase 2 +30–50% target claim**. Artifact:
`bench/results/linux-uring-opt-2026-12-22-zwy-unbuntu26.json` (schema 1,
per-batch raw latencies, per-feature capability probe block, comparison ratio
cells, `gate` and fixed-criteria `parity_gate` blocks). Driver:
`bench/anl/anio_uring_opt_bench.anl`; test/gate harness:
`tests/anio_uring_opt_smoke.py` (`make uring-opt-test`).

Command run from the repository root:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode python3 tests/anio_uring_opt_smoke.py \
  --results-dir /tmp/opt_doc_results --tag zwy-unbuntu26 \
  --bench-batches 32 --min-throughput-ratio 0.97 --max-latency-ratio 1.05
```

Environment: `zwy-unbuntu26`, `Linux 7.3.0-15-generic #15-Ubuntu SMP
PREEMPT_DYNAMIC ... x86_64`, `anlangc 0.1.0`, native `anlangc build -O2`;
capability probe reported mask `63` (`batch/files/buffers/sqpoll/
multishot_accept/multishot_recv` all supported, each capability errno `0`).
Functional parity (`interpreter == native` output) passed for all six
features, explicit epoll fallback (`ANIO_IO_URING_DISABLE=1`,
`ANIO_IO_URING_OPT_DISABLE=8`), and unsupported-feature SKIP reporting.
`--bench-batches 32` = 32 batches per workload; 8,192 `op` pairs, 512
`nop_batch` ops, 256 `fixed_io` read ops.

| Exec mode | Backend | Workload | Count | Throughput | p50 | p99 | Max batch | Batch latencies |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| native | epoll | op | 8192 | 29,050,263.5 /s | 8.76 us | 10.00 us | 13.95 us | 32 |
| native | io_uring (opt batch 16) | op | 8192 | 29,085,641.4 /s | 8.77 us | 9.23 us | 14.55 us | 32 |
| native | io_uring_batch1 | nop_batch | 512 | 2,269,835.6 /s | 6.65 us | 15.47 us | 21.83 us | 32 |
| native | io_uring_batch16 | nop_batch | 512 | 2,718,242.5 /s | 5.72 us | 9.05 us | 17.41 us | 32 |
| native | io_uring_fixed | fixed_io | 256 | 851,825.6 /s | 9.21 us | 12.98 us | 19.12 us | 32 |

Comparison cells (`min_throughput_ratio=0.97`, `max_latency_ratio=1.05`):

| Cell | Baseline -> candidate | Throughput ratio | p50 ratio | p99 ratio | Gate |
| --- | --- | ---: | ---: | ---: | --- |
| `op_io_uring_vs_epoll` | epoll -> io_uring opt | 1.001218x | 1.001485x | 0.923862x | PASS |
| `nop_batch16_vs_batch1` | io_uring batch1 -> batch16 | 1.197550x | 0.859312x | 0.585063x | PASS |

Honest notes: the `op` cell is shared op-model loop bookkeeping and is near
parity (throughput +0.12%, p50 +0.15%, p99 -7.6% in this run); the
batching comparison shows batch16 vs batch1 NOP submit/harvest throughput
+19.8% and p99 -41.5% on this host, but this is a small 32-batch microbenchmark
and varies between runs (a separate 32-batch run with strict negative
thresholds recorded op ratio 0.9636x/p99 1.639x and batch ratio 1.186x in the
negative-gate check, so no stable performance claim beyond the archived
sample and no libuv/Asio or +30–50% claim is made). Interspersed 8,192-op
`op` numbers in the strict negative run are recorded in
`tests/anio_uring_opt_smoke.py` stdout; the archived JSON is the source for
this table. The default `make uring-opt-test` uses 16 batches with a lenient
positive gate and reports a separate fixed-criteria (`0.97`/`1.05`) `PARITY`
assessment that can flake to `FAIL` on a loaded host (observed p99 noise on
`nop_batch16_vs_batch1`) while the archived 32-batch sample above passes; both
are printed truthfully and neither is hidden. On hosts where io_uring or a
requested feature is rejected, the
driver emits `status=skip` rows with `SKIP:io_uring_fallback=epoll` and
fallback reason/errno (never fabricated metrics); the test asserts this under
`ANIO_IO_URING_DISABLE=1`.

### Phase 2 multishot accept/recv + provided-buffer slice — 2026-12-22, zwy-unbuntu26 (native)

Status: **slice target PASS under the stated criteria; no full Phase 2 claim**
(varies by host; two workload classes only). Artifact:
`bench/results/linux-uring-multishot-2026-12-22-zwy-unbuntu26.json` (schema 1,
per-repetition raw latencies/counts, capability and provided-buffer mode
probes, comparison cells, `target` block). Driver:
`bench/anl/anio_uring_multishot_bench.anl`; test/harness:
`tests/anio_uring_multishot_smoke.py` (`make uring-multishot-test`).

Command run from the repository root (same machine/kernel as the other
2026-12-22 slices; native `anlangc build -O2`):

```sh
ANLANG_ROOT=/home/zwy/AnLangCode python3 tests/anio_uring_multishot_smoke.py \
  --results-dir bench/results --tag zwy-unbuntu26
```

Environment: `zwy-unbuntu26`, `Linux 7.3.0-15-generic` x86_64, `anlangc
0.1.0`. Probe: io_uring available, multishot accept/recv supported (errno `0`),
provided buffer selection default mode `1` (`IORING_REGISTER_PBUF_RING`);
legacy `IORING_OP_PROVIDE_BUFFERS` mode `2` verified via
`ANIO_IO_URING_PBUF_LEGACY=1`. Configuration: 11 repetitions, 64 loopback
connections per accept repetition, 4096 bytes per recv repetition with 64-byte
recv chunks / 64 provided buffers (entries). Throughput metrics are medians of
the per-repetition throughput samples (`count * 1e9 / rep_elapsed_ns`);
latencies are per-repetition elapsed times, not per-syscall latencies.

| Variant | Workload | Count | Median throughput | Total elapsed | p50 rep | p99 rep |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `io_uring_before` (per-op submit/re-arm) | accept | 704 | 165,915.3 conns/s | 4.820 ms | 385.74 us | 691.69 us |
| `io_uring_after` (one armed multishot accept) | accept | 704 | 359,639.5 conns/s | 2.025 ms | 177.96 us | 250.57 us |
| `io_uring_before` (per-op submit_recv) | recv | 45,056 B | 48,034,524.8 B/s | 1.105 ms | 85.27 us | 244.10 us |
| `io_uring_after` (one armed multishot recv, PBUF_RING) | recv | 45,056 B | 704,991,394.1 B/s | 0.083 ms | 5.81 us | 24.03 us |

Comparison cells and target criteria (per-workload ratio >= 1.30, geometric
mean >= 1.30, at least one workload >= 1.50):

| Cell | Throughput ratio | Baseline -> candidate | Result |
| --- | ---: | --- | --- |
| `accept_multishot_vs_per_op` | 2.1676x (+116.8%) | 165,915.3 -> 359,639.5 conns/s | PASS |
| `recv_multishot_vs_per_op` | 14.6768x (+1367.7%) | 48.03 -> 704.99 MB/s | PASS |
| overall | geomean 5.6403x, best 14.6768x | two workload classes | PASS (slice) |

Honest notes: `tests/anio_uring_multishot_smoke.py` also verified functional
parity (interpreter == native), epoll fallback consistency, per-operation
fallback with recorded errno/count, cancellation/close cleanup and negative
cases before the benchmark ran. The recv cell is a small 4 KiB/tiny-chunk
microbenchmark where eliminating per-chunk submit+wait syscalls dominates; the
accept cell is loopback connection setup over 64 connections/rep and varies
with noise (repeated runs observed roughly 1.5-2.2x). The full Phase 2
acceptance in `docs/ROADMAP.md` still requires at least three independent
workload classes and end-to-end TCP echo/pipelined/file comparisons against
libuv/Asio, so `phase2_full_claim` is `false`; no broader claim is made from
this slice.

### anio.simd scalar-vs-SIMD slice — 2026-12-22, zwy-unbuntu26 (native)

Status: **measured before/after on the same host, kernel and compiler;
scalar/SIMD parity PASS for all 12 workloads and both CPU profiles; default
no-regression gate (`min_throughput_ratio=0.97`) PASS for all 24 cells with no
failed cells; no full Phase 2 +30-50% claim**. Artifacts:
`bench/results/2026-12-22-simd-zwy-unbuntu26.json` (schema 1; raw
per-repetition timings, medians, caps, canonical results/sinks, parity block,
comparison cells and gate) and
`bench/results/2026-12-22-simd-zwy-unbuntu26.md`. Driver:
`bench/anl/anio_simd_bench.anl` (pure AnLang); harness:
`bench/simd_runner.py`; test/gate: `tests/anio_simd_bench_smoke.py`
(`make simd-bench-test`).

Command run from the repository root:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make simd-bench
# equivalent (uses the default min-throughput-ratio 0.97):
ANLANG_ROOT=/home/zwy/AnLangCode python3 bench/simd_runner.py --mode full \
  --reps 5 --cpus baseline,native --results-dir bench/results \
  --tag zwy-unbuntu26
```

Environment: `zwy-unbuntu26`, `Linux 7.3.0-15-generic` x86_64, `anlangc 0.1.0`,
`Ubuntu clang version 22.1.8`, native `anlangc build -O2 --cpu <profile>` for
`baseline` and `native`. Configuration: deterministic 262144-byte buffers
(header buffer 262107 bytes) x 128 iterations x 5 repetitions per path/profile,
pinned to CPU 0 with scalar/SIMD repetitions interleaved; the scalar baseline is the public dispatch path with `ANIO_SIMD_DISABLE=1`
(not the private `scalar_*` helper, so both paths pay the runtime dispatch
check). All rows report `parity=ok`; the canonical digest
`3480736796330590685` is identical across SIMD/scalar, repetitions and both
CPU profiles.

| Workload | Baseline scalar MB/s | Baseline SIMD MB/s | Baseline ratio | Native scalar MB/s | Native SIMD MB/s | Native ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `find_byte` | 3,944.60 | 47,448.62 | 12.029x | 3,985.46 | 77,160.04 | 19.360x |
| `find_any` | 1,483.18 | 35,510.79 | 23.942x | 1,492.49 | 56,314.78 | 37.732x |
| `count_byte` | 3,121.72 | 21,780.02 | 6.977x | 12,054.86 | 60,582.44 | 5.026x |
| `find_newline` | 2,678.24 | 39,224.90 | 14.646x | 2,719.52 | 69,398.03 | 25.518x |
| `find_header_end` | 1,929.65 | 7,033.70 | 3.645x | 1,981.13 | 6,900.53 | 3.483x |
| `classify_mask` | 202.87 | 262.18 | 1.292x | 216.04 | 262.26 | 1.214x |
| `find_class` | 4,078.74 | 49,233.69 | 12.071x | 4,111.57 | 78,431.19 | 19.076x |
| `utf8_valid` | 995.40 | 48,252.47 | 48.475x | 1,101.47 | 77,838.97 | 70.668x |
| `copy_bytes` | 2,574.69 | 52,312.49 | 20.318x | 2,489.91 | 49,881.94 | 20.034x |
| `fill_bytes` | 2,524.18 | 44,833.99 | 17.762x | 2,500.82 | 45,995.09 | 18.392x |
| `fnv1a64` | 1,073.83 | 1,097.21 | 1.022x | 1,113.28 | 1,115.23 | 1.002x |
| `adler32` | 1,145.44 | 1,177.61 | 1.028x | 1,128.94 | 1,182.06 | 1.047x |

Gate: **PASS** with the default `min_throughput_ratio=0.97`: every
`(cpu, workload)` cell has `throughput_pass=true` and `failed_cells` is empty.
The earlier `find_header_end` regression (0.37-0.38x) was fixed in
`src/anio_simd.anl`: `find_header_end` now scans CR/LF inline with `u8x32`
blocks instead of calling the public `find_newline` dispatch (which re-read
`ANIO_SIMD_DISABLE` via `env_get`) once per header line, lifting it to
3.48-3.65x on the many-short-line header buffer. `classify_mask` is limited by
one public dispatch call per 32-byte block; `fnv1a64`/`adler32` are
8-byte-block scalar loops rather than vector reductions and show ~1.0x within
noise; all 24 cells remain above the 0.97 floor. No Phase 2 +30-50% acceptance
claim is made. Interpreter, native baseline, native `--cpu native`,
scalar-forced parity and ASan/LSan are covered by `make simd-bench-test`;
non-x86_64 platforms remain unverified.

### Phase 1/2 acceptance matrix — 2026-12-23, zwy-unbuntu26

Status: **Phase 1 gate FAIL**. Timer repeat now passes all gate cells
(throughput 975,671 ticks/s vs best reference 968,348; p50 0.69 ms vs 1.01 ms;
p99 1.68 ms vs 3.30 ms; RSS 3.9 MiB vs 8.0 MiB) and DNS burst peak RSS is
within parity (3.3 MiB vs 3.6 MiB). The remaining failures are the documented
file/DNS/DNS-cache exceptions below plus one small-payload TCP cell that
fluctuated in this run (`1 conn / 64 B`: throughput 0.815x, p99 1.11x; other
TCP cells passed in the same run).

Command (from the repository root; raised descriptor limit for the 4096-conn
cells):

```sh
ulimit -n 65536
ANLANG_ROOT=$HOME/AnLangCode bash bench/run.sh --matrix --reps 5 \
  --results-dir bench/results
```

Artifacts: `bench/results/2026-12-23-zwy-unbuntu26.json` and
`bench/results/2026-12-23-zwy-unbuntu26.md`. This matrix was produced after the
repeating-timer fixed-rate change (`ebd88f8`), DNS per-query receive-buffer
sizing (`ece3e8b`) and the lowercase-host fast path in `normalize_host` (same
tree). Environment: `zwy-unbuntu26`, Linux `7.3.0-15-generic` x86_64, native
`anlangc build -O2`, CPU pinned to CPU 0, 5 repetitions.

| Workload | Cells | Result | Notes |
| --- | ---: | --- | --- |
| timer | 1 | PASS | throughput 2.74x, p99 0.26x |
| timer_cancel | 1 | PASS | throughput 2.10x, p99 0.20x |
| timer_repeat | 1 | PASS | throughput 0.999x vs Asio, p99 0.62x, p50 0.19x |
| tcp 64 B / 4096 B, 1/16/64 conns | 8 | 7 PASS, 1 FAIL | one 64 B cell 0.815x throughput / 1.11x p99; fluctuation across runs |
| pipeline | 1 | PASS | throughput 1.03x, p99 0.97x |
| udp | 6 | PASS | geomean throughput 1.23x |
| file | 12 | FAIL (known exception) | 0.16-0.45x throughput, 4-11x p99, RSS 85-90 MiB at 1 MiB |
| dns burst (1000) | 1 | FAIL (known exception) | 31,220 resolves/s vs 128,066 libuv best; p50 15.0 ms vs 3.2 ms; p99 23.5 ms vs 4.2 ms; RSS 3.3 MiB (pass) |
| dns warm cache (64 entries) | 1 | FAIL (known exception) | 2.01M lookups/s vs 10.73M Asio; p50 388 ns vs 74 ns |

#### Known Phase 1 exceptions (documented per #7/#8/#10 expectations)

- **Async file I/O (`file`) — worker-pool ceiling, issue #7.** `anio.file`
  runs blocking `pread`/`pwrite` on a bounded 4-thread `anio.file` pool whose
  job ring is mutex-protected and whose jobs copy payload/result buffers
  through AnLang heap allocations (`job slot` payload, completion buffers);
  libuv's `uv_fs_*` uses its global threadpool with request structs and no
  per-job AnLang bytes copies, and Asio's 4-thread `thread_pool` posts
  callbacks directly. At 1 MiB cells the per-op copies and per-worker job
  buffers also raise RSS to 85-90 MiB (references 3.5-18.6 MiB). This is a
  known worker-pool design ceiling, not a missing functional path; closure
  requires a dedicated io_uring fixed-file/fixed-buffer route or a
  zero-copy request queue and is tracked by issue #7.
- **DNS burst — AnLang parsing/allocations, issue #8.** The burst path opens
  one connected UDP socket per lookup and each completion goes through
  `op_response`/`take_result` (`parse_response` allocates a 4,224-byte result
  handle, a 320-byte scratch buffer and packet/temporary strings) whereas
  libuv/Asio drivers only validate the A reply. Sizing each receive buffer to
  the negotiated payload cut peak RSS from ~66 MiB to 3.3 MiB and raised
  throughput from ~6.8k to ~31k lookups/s; the remaining ~4x gap is the
  per-query AnLang parser/allocation and socket/dispatch overhead. Follow-up:
  reusable parse buffers / pooled receive buffers / shared resolver socket,
  tracked by issue #8.
- **DNS warm cache — equivalent reference semantics, issue #8.** libuv/Asio
  have no DNS cache API; their drivers use an in-process cache table that
  returns a pointer/handle without DNS wire parsing, while
  `resolve_with_cache` copies the cached wire response and calls
  `parse_response` per hit. The lowercase-host fast path removed the
  normalization allocation/copy; the remaining gap is the per-hit wire parse
  and result-handle allocation (2.01M vs 10.73M lookups/s). Cross-stack
  network-cache parity is unverified and should be read as an equivalent-work
  comparison.
- **io_uring backend — Phase 1 mapping ceiling, issue #10.** The io_uring
  vs epoll gate remains a documented opt-in exception from the
  `linux-2026-12-22` run: geomean throughput 0.848x with TCP echo
  0.73-0.80x; the current mapping arms one `IORING_OP_POLL_ADD` per
  registration and re-arms after each delivery, using per-op SQE/CQE
  round-trips; Phase 2 multishot/provided-buffer/SQPOLL features exist only
  as opt-in slices. The backend stays opt-in; Phase 2 work is tracked by
  issue #10 and the opt-in evidence in the sections above.
