# Benchmarks — plan and reporting

No performance claim is accepted without a result file and a reproducible
command. This file defines the methodology and will publish results as phases
complete.

## Baseline stack (reference implementations)

- libuv 1.5x (latest 1.5x release built from source with the same compiler)
- Asio 1.3x standalone / Boost.Asio (header-only, same compiler/flags)
- anio: release build (`-O3 -DNDEBUG`, LTO where supported)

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
