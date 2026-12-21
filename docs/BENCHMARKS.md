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
  printed to stdout). Published result JSON files are committed under
  `bench/results/`; build artifacts and downloaded dependencies remain
  generated and gitignored (`bench/build/`, `bench/.deps/`). The generated
  Markdown summary is local only; the published table is copied into this file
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

#### Noise, gaps and follow-ups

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
- **Unimplemented harness rows**: repeating timers (10k), pipelined
  request/response, UDP echo (UDP helpers exist in `src/anio_udp.anl` and
  pass `make udp-test`, but no harness driver exists), file I/O, DNS burst,
  cancellation stress, and TCP cells at 4096 connections / 64 KiB payloads.
- **Unverified platforms**: only Linux x86_64 was measured; other platforms
  remain unknown. Phase 2 tuning started with the engine hot-path slice below.

### Phase 2 engine hot-path slice — 2026-12-22, zwy-unbuntu26

Status: **measured** before/after on the same host, kernel, compiler and
benchmark command (`./bench/run.sh --full --reps 9 --anl-mode native`, medians
of 9 repetitions, native anio rows). Before artifact:
`bench/results/2026-12-22-zwy-unbuntu26-before.json` (measured at commit
`9fd8312`); after artifact: `bench/results/2026-12-22-zwy-unbuntu26.json`
(measured at commit `ca230be`). Both artifacts retain raw per-repetition runs
and the Phase 1 gate block.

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
- Single-word loop validity through `backend_tag` and leaner ready accessors.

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
results.
