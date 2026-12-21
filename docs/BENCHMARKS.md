# Benchmarks — harness, methodology and reporting

No performance claim is accepted without a result file and a reproducible
command. This file defines the methodology and the executable harness in
`bench/`. Results are published as phases complete; see [Current results](#current-results).

## Harness usage

Prerequisites:

- AnLang toolchain with `std.os` (`ANLANG_ROOT`, default `$HOME/AnLangCode`;
  the harness uses `$ANLANG_ROOT/build/anlangc` and imports from
  `$ANLANG_ROOT/anlang/lib`).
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

# Full matrix (100k one-shot timers; TCP 1/64/256 connections x 64 B/4 KiB,
# 5 repetitions per row by default):
ANLANG_ROOT=$HOME/AnLangCode ./bench/run.sh --full

# Options:
./bench/run.sh --full --reps 3 --no-pin --timeout 900
./bench/run.sh --quick --anl-mode interpreter
```

What the harness builds:

- anio drivers: `bench/anl/anio_timer_bench.anl` and
  `bench/anl/anio_tcp_echo.anl`, using `src/anio.anl` and `src/anio_tcp.anl`.
  Native mode is built with the project's `anlangc build -O2` (which emits
  clang `-O2`); interpreter mode runs the same source with `anlangc run`.
- Reference drivers: `bench/ref/uv_timer_bench.c`, `bench/ref/uv_tcp_echo.c`
  (C, libuv) and `bench/ref/asio_timer_bench.cpp`,
  `bench/ref/asio_tcp_echo.cpp` (C++17, standalone Asio or Boost.Asio).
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
  JSON. Repeating timers (10k) remain on the matrix below but are not yet
  implemented by the harness.
- **TCP echo:** a single loop owns one loopback echo listener, N accepted
  server streams, and N client streams on `127.0.0.1`; each client keeps one
  payload-sized message in flight and RTT is measured from send to full echo
  receive. Full: connections `1`, `64`, `256` x payloads `64 B`, `4096 B`, 200
  messages per connection. Quick: same connection/payload cells with 1 message
  per connection. JSON rows also include `bytes_per_s`.
- Quick mode is a harness/functional smoke (1 repetition, tiny counts), not a
  Phase 1 acceptance result. Full mode defaults to 5 repetitions as required
  below. The other rows of the workload matrix (pipelined request/response, UDP
  echo, file I/O, DNS burst, cancellation stress) are not yet implemented by
  `bench/run.sh`; the matrix and acceptance gates below remain the target.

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
- Results are written to `bench/results/<yyyy-mm-dd>-<host>.json` and a
  Markdown summary table to `bench/results/<yyyy-mm-dd>-<host>.md` (and
  printed to stdout). Results and build artifacts are generated files and are
  not committed; publish a result by copying the JSON and table into this file
  when a validation phase completes.
- JSON contains at least: schema/date/host/kernel/arch/cpu/compiler/flags/
  command/pinned CPU, dependency versions/sources/tags, anio/libuv/Asio
  commits or tags, every workload row with params/status/reason/medians, and
  raw per-repetition runs. Failed rows carry an explicit `reason`.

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
| TCP echo | msg/s, p50/p99 RTT, CPU%, RSS | 1 / 64 / 4096 connections, 64 B / 4 KiB / 64 KiB payloads |
| Pipelined request/response | req/s, p99 | 256-deep pipeline, 1k connections |
| UDP echo | pkt/s, loss | 1k sockets |
| File read/write | MB/s, p99 latency | 4 KiB / 64 KiB / 1 MiB, random and sequential |
| DNS burst | resolves/s | 1k lookups, warm and cold |
| Cancellation stress | cancel latency, leak count | 10k in-flight cancels |

## Phase 1 acceptance

- "Not slower than libuv/Asio": for each workload, anio throughput ≥ 0.97× and
  latency ≤ 1.05× of the better reference (after noise), with geometric mean
  ≥ 1.00×. Any miss is recorded with root cause and a follow-up issue.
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
  fallback measurements).
- Results stored under `bench/results/<yyyy-mm-dd>-<machine>.json` with kernel,
  compiler, flags, command line and medians; summary table copied into this file.

## Reproducibility requirements

- `bench/run.sh` builds references and anio with identical flags and runs the
  matrix, writing JSON + a markdown table.
- No network access during measurement; results include commit SHAs of anio,
  libuv and Asio.
- Phase 2 optimizations merge only with before/after numbers from the same
  machine and kernel.

## Current results

No Phase 1 or Phase 2 acceptance result has been published yet. The harness has
been executed for real (`make bench-test` and `--quick`), and each run writes
its JSON/Markdown under `bench/results/`; quick smoke rows use tiny counts and
one repetition and are not acceptance evidence. Run
`ANLANG_ROOT=$HOME/AnLangCode ./bench/run.sh --full` with green functional and
sanitizer gates, then copy the resulting JSON metadata and summary table here.
