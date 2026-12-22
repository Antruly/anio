# anio roadmap

`anio` is the cross-platform asynchronous I/O runtime used by AnLang (the
standard library wraps it as the `anio` module / `std.anio`). It is a standalone
repository: the engine is AnLang source in this repository; the standard library imports it, and only syscall-thin `std.os` wrappers live in AnLangCode.

Reference designs: libuv (event loop, cross-platform handles and tests) and
Asio (proactor/executor composition, composed operations). `anio` does not copy
their code; it keeps the public surface small and explicit and targets better
measured performance on modern kernels. See [REFERENCE_IMPLS.md](REFERENCE_IMPLS.md)
for the concrete lessons borrowed, pitfalls to avoid, AnLang adaptation rules,
and the behavioral/performance validation plan against both libraries.

## Phase 0 — AnLang foundation (current)

- Engine implemented in AnLang: `src/anio.anl` (loop state, tickless
  hierarchical timing-wheel timers with O(1) id-hash cancellation, ready
  events, wakeup handling, stop/free) using only `bytes` buffers, a
  per-loop `std.mem` arena (`arena_new`/`arena_alloc`/`arena_free`),
  `std.time.monotonic_ns` and syscall-thin `std.os` wrappers.
- Loop state, ready/op/completion and IOCP tables live in the per-loop
  `std.mem` arena; the timer table reuses its growable slot capacity and id
  hash. Loop handles
  are generation-tagged with a validated self handle, so `loop_free` releases
  the arena and timer/receive buffers with zero tombstone retention while
  stale/forged handles are rejected (`make mem-test`). The normative loop
  state-block layout, 64-slot opaque handle table, timer-wheel expiry rules,
  pending-op/completion lifecycle and migration gates are specified in
  [LOOP_STATE.md](LOOP_STATE.md) (validated by `make loop-state-spec-test`).
- `std.os` syscall primitives (epoll, eventfd, fd helpers, errno) added to
  AnLangCode with compiler, interpreter, LLVM backend, docs and dual-mode tests.
- Polling/event-iteration API (`poll` + `ready_token/ready_events`) until AnLang
  has first-class closures; interpreter and native smoke tests pass.
- C++20 prototype archived at the `cpp-prototype` tag/branch as behavioral
  reference; no C/C++ loop logic remains on the main line.
- Linux CI; documentation, contribution gates and security policy matching the
  other AnLang repositories.

## Phase 1 — feature parity, not slower than libuv / Asio

Goal: every capability AnLang's standard library needs is implemented on every
supported platform in AnLang, and every benchmark is **at least as fast as
libuv and Asio** under identical conditions (no scenario > 5% slower after noise;
geometric mean ≥ 1.00×; regressions require a recorded justification).

Engine parity must be reached in AnLang modules (`src/*.anl`), with `std.os`
supplying only platform syscall/ABI wrappers. The C++ prototype is not the
reference implementation and must not be extended.

### Capabilities

| Area | Phase 1 scope |
| --- | --- |
| Loop | `run`, `run_once`, `poll`, `stop`, thread-safe `wakeup`, idle/prepare/check hooks (implemented in pure AnLang: ordered static-callback hook slots plus hooked `run`/`run_once`; `make loop-hooks-test`) |
| Timers | monotonic one-shot and repeating timers, millisecond and nanosecond resolution, cancel from callbacks |
| TCP | listen, accept, connect, read/write, shutdown, half-close, dial by hostname (resolver integration) |
| UDP | bind, sendto, recvfrom, multicast basics |
| Pipes & Unix sockets | anonymous pipe, named pipe, Unix domain stream sockets (where the OS supports them) |
| Async filesystem | open/read/write/close, stat, rename, unlink, mkdir; completes without blocking loop threads |
| DNS | asynchronous host→address resolution through a bounded worker pool or platform API |
| TLS hook | opaque transport callbacks so OpenSSL/mbedTLS can be driven without copying buffers |
| Thread pool | bounded fallback for platforms/operations without native async completion |
| Cancellation | cancel pending timers, read/write/connect/accept/fs requests; deterministic close semantics |
| Handles | explicit ownership, close-while-pending rules, invalid-handle rejection, leak checks |

UDP slice status: `anio.udp` implements connected datagram helpers and the
unconnected path `socket_v4`/`bind_v4` -> `sendto`/`recvfrom` with per-datagram
destination and `recvfrom_peer_ip`/`recvfrom_peer_port` source reporting,
EAGAIN/event readiness and connected-API regression coverage. IPv4 multicast
is implemented with real `set_membership_v4`/`join_membership_v4`/
`leave_membership_v4` and `set_multicast_ttl`/`set_multicast_loop` plus
`get_multicast_ttl`/`get_multicast_loop` readback, delegating to AnLangCode
`std.os` `setsockopt_ip_mreq`/`setsockopt_ip_u8`/`getsockopt_ip_u8` with
`224.0.0.0/4` group and interface/bound-state validation, kernel errno
preservation (duplicate join `EADDRINUSE`, leave non-member `EADDRNOTAVAIL`)
and state preservation on failure. `make udp-multicast-test` exercises real
local loopback group send/receive, join/leave, TTL/loopback readback and
negative cases in interpreter/native parity with ASan/LSan.

- io_uring/interpreter deadline-race fix: `poll` now harvests and dispatches
  epoll readiness, IOCP completions and io_uring CQEs before `op_expire_due`
  (commit `2262d84` in `src/anio.anl`), so a DNS reply already queued
  when interpreter latency crosses the operation deadline wins over expiry
  instead of triggering the `E_CONTROL_FLOW [EVAL]` assertion abort that
  blocked `dns-cache-test` and dependent cancellation slices. Covered by the
  deterministic `tests/anio_uring_eval_abort_smoke.py` /
  `make uring-eval-abort-test` (epoll + io_uring, interpreter + native) which
  also runs as part of `make dns-cache-test`; raw post-fix lines:
  `anio uring eval abort smoke ok (interpreter + native, backends=[1, 3],
  backend runs=[1, 1, 3, 3], mock queries=4, silent queries=4)` and
  `anio dns cache smoke ok (interpreter + native, backends=[1, 3], mock
  queries=88, dropped=12, silent queries=8)`. No blocked lane remains for
  this item.
Evidence refresh status (2026-12-22 attempt 2, main baseline
`063d9926a3b059d27d2f8afb808386a019bdb6fc`): `docs/evidence/ANIO_EVIDENCE.md`
records local commands, exit codes, raw markers and commit SHAs for loop
idle/prepare/check hooks, unconnected UDP, IPv4 multicast UDP, io_uring
registered fixed-file reuse, the negative-case/error-code matrix and the
deterministic op-model parity fuzz; `make dns-cache-test` regressed
at the `063d992` snapshot with `E_CONTROL_FLOW [EVAL]` on the io_uring/
interpreter path and is recorded as `未验证（失败）` for that snapshot; it is
resolved on current main by `2262d84`/`2789fa4` (see the deadline-race fix
below).
Evidence refresh status (2026-12-22 attempt 3, baseline
`5922b27521c13f6d5200233f31e15d92ae93d779`): `docs/evidence/ANIO_EVIDENCE.md`
adds the `make uring-batch-test` slice evidence (`URING_BATCH_PASS case=...` /
`URING_BATCH_OK`, raw log `docs/evidence/linux-uring-batch.log`) and moves
`make dns-cache-test` from the attempt-2 failed record to local-measured pass
(`anio dns cache smoke ok (interpreter + native, backends=[1, 3], mock
queries=88, dropped=12, silent queries=8)`, raw log
`docs/evidence/linux-dns-cache.log`); `tests/anio_evidence_refresh_smoke.py`
now reports `failed_slices=0` while keeping the historical failure markers for
traceability. Docs/evidence/test only; no engine or public API change.
Evidence refresh status (2026-12-22 attempt 4, baseline
`dcbfc5444ae8901cc8297a103c515f10735eaf5f`, including merged slices
`18b06e96`, `754ba802`, `98aa81c3`/`dcbfc544`, `823c3017` and
`124cf4be`/`59c76ae5`): `docs/evidence/ANIO_EVIDENCE.md` adds raw
logs/markers/commands for cancellation semantics (`make cancel-semantics-test`,
`CANCEL_SEMANTICS_OK cases=41`, `docs/evidence/linux-cancel-semantics.log`),
fire-and-forget CQE_SKIP_SUCCESS (`make uring-cqe-skip-test`,
`URING_CQE_SKIP_OK`, `docs/evidence/linux-uring-cqe-skip.log`), SIMD scan/copy
(`make simd-scan-test`, `SIMD_SCAN_CAPS`, `docs/evidence/linux-simd-scan.log`)
and expanded benchmark workloads (`make bench-workloads-test`,
`anio bench workloads smoke ok`, `docs/evidence/linux-bench-workloads.log`).
`tests/anio_evidence_refresh_smoke.py` now reports `slices=21
failed_slices=0` and requires the refresh-4 baseline, merged slice commits and
raw logs; no merged slice is stale or failed. Docs/evidence/test only; no
engine or public API change.

### Benchmark workload slice (2026-12-22)

The benchmark harness now implements the previously missing workload classes
with pure-AnLang drivers plus matching libuv/Asio references:
`timer_repeat` (10k repeating timers, 10 fires each, exact tick count),
`pipeline` (1k connections x 256-deep request/response echo), `file`
(4 KiB/64 KiB/1 MiB sequential/random positional read/write, 4 workers),
larger TCP cells (4096 connections x 64 B, 1/64 connections x 64 KiB) and
`dns_cache` (1k warm-cache lookups over a 64-entry TTL cache). To support
random positional file I/O without mutating the shared fd offset,
`anio.file` adds `submit_read_at`/`submit_write_at` (kinds `8201`/`8202`,
worker-pool `pread`/`pwrite`, `kind_read_at`/`kind_write_at`). `bench/runner.py`
records the new rows/metrics and Phase 2 target classes; the quick harness and
driver parity are validated by `make bench-workloads-test`
(`tests/anio_bench_workloads_smoke.py`). Unix-domain sockets and non-loopback
workloads remain unverified, and a fresh quiet-host full matrix run is still
required before any new Phase 1/Phase 2 acceptance claim.
DNS slice status: `anio.dns` implements the wire codec (A/AAAA/CNAME,
compressed names, TTL/TC/rcode, EDNS(0) OPT requests with default UDP payload
1232 and configurable payload, response OPT/extended-rcode/DO parsing),
multi-nameserver resolver configuration/resolv.conf options, bounded TTL/LRU
cache, and async connected-UDP queries on the op model. Truncated (TC=1)
replies are retried over DNS-over-TCP to the same IPv4 nameserver through
`anio.dns_tcp` (`src/anio_dns_tcp.anl`: 2-byte length prefix,
connect/send/recv deadlines, 65535 response cap, connection close, mapped
`last_errno()` codes) using `anio.op_tcp` action ops on epoll, io_uring and
`ANIO_IO_URING_DISABLE=1` fallback (`make dns-tcp-test`). DNS-over-TLS,
search-domain application, `/etc/hosts` and IPv6 resolver transport remain
future work.

### Platform backends

- **Linux:** `epoll` + `eventfd`/`timerfd` baseline; `io_uring` selected when
  available (`IORING_SETUP_COOP_TASKRUN`/`SINGLE_ISSUER` where supported), with
  clean fallback to epoll when the kernel or sandbox rejects setup.
- **macOS / BSD:** `kqueue` (`EVFILT_READ/WRITE/TIMER/USER/PROC/EXIT`) with a
  batched `kevent` changelist.
- **Windows:** IOCP with overlapped I/O (`AcceptEx`/`ConnectEx`/`DisconnectEx`,
  `WSARecv`/`WSASend`, `ReadFileEx`/`WriteFileEx`) and a self-pipe style wakeup
  using `PostQueuedCompletionStatus`.

### Acceptance gates

1. Functional matrix: loop, timer (one-shot/repeat/cancel), TCP echo, UDP echo,
   Unix socket/pipe, file read/write, DNS, TLS-hook, cancellation, stress
   (10k+ concurrent sockets/timers), cross-backend parity (epoll vs io_uring).
2. Memory and concurrency: ASan/UBSan clean, TSan clean for wakeup/cancel,
   leak check after loop destroy (loop arena, timer table/hash and owned buffers are
   released; `tests/anio_mem_smoke.py` runs a native LeakSanitizer pass).
3. Portability: Linux x86_64, Linux aarch64 (CI), macOS arm64/x86_64, Windows
   x64 build and smoke tests; backend names and fallbacks asserted.
4. Performance parity matrix against **libuv 1.5x** and **Asio 1.3x/standalone**
   on the same machine, same compiler flags, same payload sizes:
   - loop overhead / timer storm (100k timers)
   - TCP echo throughput and p50/p99 latency (1, 64, 4k concurrent connections)
   - pipelined request/response (standalone frame echo)
   - file read/write 4 KiB / 64 KiB / 1 MiB
   - DNS burst and thread-pool fallback
   - RSS per 1k connections and per 1k timers
5. Report format: `bench/results/<date>-<machine>.json` + table in
   `docs/BENCHMARKS.md`, with kernel version, compiler, flags and noise (median
   of repeated runs; no cherry-picking).

## Phase 2 — outperform libuv and Asio by 30–50%

Target: **throughput +30–50%** and/or **p50/p99 latency −30–50%** versus libuv
and Asio on the same workload matrix, with at least three independent workload
classes showing the gain and no class regressing below Phase 1 parity. Every
optimization must be isolated behind a benchmark result and merged only if it
keeps the functional/security gates green.

### Linux / io_uring

- Multishot accept, multishot recv, provided-buffer rings; avoid per-op syscalls.
  Implemented in the pure-AnLang opt-in io_uring slice (`loop_new_uring_opts`
  bits `16`/`32`): one armed request reuses `F_MORE` completions, provided
  buffers select PBUF_RING or legacy PROVIDE_BUFFERS per kernel support with
  recorded mode/counters, kernel rejection degrades to per-operation submit
  with recorded errno/count, and cancellation/close cleanup is covered by
  `make uring-multishot-test` (see `docs/BENCHMARKS.md` for the two-class
  before/after slice result; full Phase 2 still requires the remaining bullets
  and three workload classes).
- `SQPOLL` where permitted (with explicit fallback), `SINGLE_ISSUER`, deferred
  taskrun; registered files and registered buffers for filesystem and sockets.
  Implemented in the pure-AnLang opt-in loop-option slice (`loop_new_uring_opts`
  bits `8`/`64`/`128` with idle setup, recorded `EPERM`/`ENOSYS`/`EINVAL`
  rejection counters and standard-submit-path degradation, covered by
  `make uring-sqpoll-test`); registered files/buffers are in the Phase 2 opt-in
  slice above.
- Batch submission and completion harvesting; coalesce `io_uring_enter` calls.
  Implemented in the pure-AnLang opt-in batch slice (no C/C++ engine code):
  queued SQEs on the raw opt ring and high-level ring are coalesced into one
  `io_uring_enter` per flush/poll (including `IOSQE_IO_LINK` chain members),
  with bounded partial-submission/`EINTR`/`EBUSY` retries, single-enter
  multi-CQE harvesting, new `uring_batch_enters`/`uring_batch_submitted`/
  `uring_batch_coalesced`/`uring_batch_rejected` counters (plus existing
  `uring_batch_submits`/`uring_batch_harvests`/`uring_batch_cqes`), unchanged
  single-SQE flow/fd invariants and zero-coalescing epoll/
  `ANIO_IO_URING_DISABLE=1` fallback semantics, covered by
  `make uring-batch-test` (`tests/anio_uring_batch_smoke.py`, interpreter +
  native ASan/LSan, raw `URING_BATCH_PASS`/`URING_BATCH_OK` markers).
- `IOSQE_IO_LINK` chains for write→shutdown→close; `IOSQE_CQE_SKIP_SUCCESS`.
  Implemented in the pure-AnLang link slice (chains plus explicit SQE flags,
  `make uring-link-test`) and the opt-in fire-and-forget CQE_SKIP_SUCCESS
  slice: `uring_set_cqe_skip(loop, 0/1)` switch, fire-and-forget
  `submit_nop_cqe_skip`/`submit_write_cqe_skip`/`submit_close_cqe_skip`
  submissions (no op/request slot, no success completion/ready entry),
  `uring_cqe_skip_requested/submitted/rejected` counters and recorded
  rejection errno, kernel-unsupported degradation to normal submissions
  (probe failure, diagnostic env switches or async `EINVAL`/`ENOSYS`/
  `EOPNOTSUPP` CQE resubmitted unflagged), and exact epoll /
  `ANIO_IO_URING_DISABLE=1` fallback parity, covered by
  `make uring-cqe-skip-test` (`tests/anio_uring_cqe_skip_smoke.py`,
  interpreter + native ASan/LSan, raw `URING_CQE_SKIP_PASS case=...` /
  `URING_CQE_SKIP_OK` markers).
- File operations directly through io_uring (no thread pool in the common path).
  Implemented in the pure-AnLang regular-file slice: `anio.file` `open`/`read`/
  `write`/`close`/`stat` submit raw opt-ring SQEs (kinds `25..29`) on io_uring
  loops with capability probing (`io_uring_file_probe`/
  `io_uring_file_capabilities`/`io_uring_file_capability_error`), explicit
  epoll/worker-pool fallback counters (`uring_file_fallback_count`/`error`/
  `reason`, `ANIO_IO_URING_FILE_DISABLE`), covered by `make uring-file-test`.
  Registered-file fixed-file reuse (`IORING_REGISTER_FILES`, 64 slots,
  `IOSQE_FIXED_FILE` read/write with slot reuse, close-time slot release,
  default enabled on io_uring loops, kernel-unsupported/slots-full/update-
  failure worker fallback reasons `7`/`8`/`9`, probes `io_uring_file_fixed_probe`/
  `uring_file_fixed_slots` and `uring_file_fixed_*` counters, diagnostic
  `ANIO_IO_URING_FILE_FIXED_DISABLE`) is implemented in the regular-file fixed
  slice and covered by `make uring-file-fixed-test`. Full Phase 2 benchmark
  parity remains future work.
- Adaptive polling (busy-poll window when latency-sensitive and permitted).
  Implemented as a pure-AnLang bounded user-space busy-poll window in the
  io_uring loop (`uring_set_busy_poll` / `uring_busy_poll_max_us`,
  `uring_busy_poll_window/requested/spins/hits/misses`, facade `anio.uring`
  forwarders): before a blocking `poll` wait the loop spins for at most the
  clamped window (<= 1000 us) using non-blocking
  `io_uring_enter(GETEVENTS, min_complete=0)` plus mapped CQ tail/head checks on
  the raw ring (and non-blocking submit + `io_uring_peek` on the high-level
  ring), skips the blocking wait on a hit (incrementing `hits`) and falls
  through unchanged on a miss (`misses`); window 0 or unset preserves the
  existing path. This is user-space polling only — it does not enable, require
  or claim kernel `IORING_SETUP_SQPOLL`/`SO_BUSY_POLL` privileges, which
  remain a separate opt-in feature bit with their own probe and fallback. On
  epoll/IOCP loops the setter returns `ENOSYS` (or `EBADF` for freed/stale
  loops) and counters read 0; `ANIO_IO_URING_DISABLE=1` fallback loops keep
  epoll semantics. Covered by `tests/anio_uring_busypoll_smoke.py`
  (`make uring-busypoll-test`) in interpreter and native modes with
  ASan/LSan when available. Full Phase 2 still requires the remaining bullets
  and three workload classes.
- Benchmark workload expansion slice: pure-AnLang drivers and libuv/Asio
  references for repeating timers, pipelined request/response echo, positional
  async file read/write (4 KiB/64 KiB/1 MiB x sequential/random), 4096-connection
  and 64 KiB TCP cells, and warm-cache DNS lookups; `anio.file`
  `submit_read_at`/`submit_write_at` (kinds `8201`/`8202`); Phase 2 target
  classes `pipelined_request_response` and `file_io` marked measured in the
  harness schema; `make bench-workloads-test`
  (`tests/anio_bench_workloads_smoke.py`) validates quick harness rows,
  positional file API correctness in interpreter+native modes and
  interpreter/native driver parity. Only the existing local benchmarks are
  claimed; full matrix acceptance for the new classes awaits a quiet-host run.
- Deterministic randomized op-model parity fuzz: `bench/anl/anio_parity_fuzz.anl`
  executes the same fixed-seed pseudo-random operation sequence on an epoll
  loop and an io_uring loop (or `ANIO_IO_URING_DISABLE=1` epoll fallback) and
  compares per-step ready/completion digests, error codes, timer/op counters
  and fd-leak invariants. `make parity-fuzz-test` covers the full 16-seed x
  104-step corpus natively (`PARITY_FUZZ seeds=16 steps=1664 mismatches=0`),
  an interpreter/native parity prefix (4 seeds x 12 steps, bounded by the
  evaluator's 1,000,000-step limit), and the explicit epoll fallback path. The
  op model excludes direct drains of a registered fd between readiness polls
  because io_uring one-shot `POLL_ADD` latches readiness in a queued CQE while
  epoll re-evaluates level-triggered readiness after a drain; registered-fd
  readiness is observed through explicit poll steps. This is a functional
  conformance gate for the Phase 2 io_uring opt-in path, not a new performance
  claim.

### Windows / IOCP + WinAPI

- `GetQueuedCompletionStatusEx` batch dequeue; one completion port per loop,
  optional per-core ports with `FILE_SKIP_COMPLETION_PORT_ON_SUCCESS`.
- Pre-posted `AcceptEx` pool with recycled sockets (`DisconnectEx` with
  `TF_REUSE_SOCKET`); batched `WSARecv`/`WSASend` with pre-registered buffers.
- `RIO` (Registered I/O) for small-message high-connection echo workloads,
  with classic overlapped I/O fallback.
- Coalesced wakeups via `PostQueuedCompletionStatus`; avoid per-op heap
  allocation; I/O completion buffer slab per loop.

### macOS / BSD / kqueue

- Batched `kevent` registration/dequeue; `EVFILT_USER` wakeup; timer coalescing
  through `EVFILT_TIMER`; optional dispatch integration without extra queues.
- Zero-copy socket buffer handoff where available (`sendfile` for file→socket).

### Architecture-level optimizations

- Intrusive handles and slab allocators; zero heap allocation on the hot path
  after warm-up; per-loop arenas (loop state/fixed tables now use a
  `std.mem` arena; further timer/op slab tuning remains).
- Hierarchical timing wheel for timers; O(1) cancel. Implemented in the
  pure-AnLang timer slice in `src/anio.anl`: tickless 6-level x 64-bucket
  timing wheel (1 ms tick, saturating far-deadline handling), 32-byte slot
  records with free-list reuse in a growable `bytes` table, open-addressed id
  hash for O(1) `timer_stop`, FIFO due list and incremental horizon
  maintenance; public timer API/semantics unchanged. Covered by
  `make perf-timer-test` (`tests/anio_perf_timer_smoke.py`: correctness in
  interpreter and native modes, deterministic same-workload A/B
  microbenchmark against the pre-wheel commit, loose regression floors and
  `PERF_TIMER_OK` marker). Same-host numbers and the current Phase 1/Phase 2
  gate status are recorded in [BENCHMARKS.md](BENCHMARKS.md). Same-host native
  A/B medians (3 interleaved reps): 5,000-timer cancellation 359,191 ns ->
  158,797 ns (2.26x), 5,000 zero-delay one-shot storm 372,524 ns -> 537,246 ns
  (0.69x, hash/slot bookkeeping overhead), repeating storm 6.174 ms -> 6.179 ms
  (wait-bound, 0.999x); interpreter+native correctness passed and the
  microbenchmark gate is PASS under loose floors (20,000/s), while this slice
  claims no overall throughput win. The full matrix was not rerun by this
  slice, so the latest published Phase 1 gate remains FAIL at the 1k DNS burst
  cell and Phase 2 remains NOT_MET (no new Phase 1 or Phase 2 pass is claimed).
- Lock-free single-threaded loop core with explicit cross-thread wakeup queue.
- Registered buffer pool and scatter/gather vectored I/O; resource recycling.
- **SIMD (SSE2/AVX2 on x64, NEON on arm64):** buffer classification and
  framing scans, small-buffer copy/fill, UTF-8 validation and newline/header
  boundary search used by the AnLang stdlib adapters; batched checksum/hash
  helpers. Each SIMD path has a scalar reference and a runtime feature check.
  Implemented in the pure-AnLang `anio.simd` slice (`src/anio_simd.anl`):
  `find_byte`/`find_any`/`count_byte`, `find_newline`/`find_header_end`,
  class masks / `find_class`, strict UTF-8 validation, `copy_bytes`/
  `fill_bytes`, and `fnv1a64`/`adler32`, each with a public `scalar_*`
  reference (or `byte_in_class`) and the `ANIO_SIMD_DISABLE` runtime feature
  check (`features()`/`available()`/`vector_width()`/`path()`). Acceleration
  uses AnLang Core `simd.*` `u8x32` primitives, lowered according to `--cpu`
  (baseline legalizes to SSE2/scalar helpers, `x86-64-v3`/`native` emits
  AVX2; interpreter evaluates identical semantics); no host CPUID probe or
  platform speedup is promised. Covered by `make simd-scan-test`
  (`tests/anio_simd_scan_smoke.py`, interpreter/native/`--cpu native`/
  ASan/LSan/scalar-forced parity) and `make simd-bench-test`
  (`tests/anio_simd_bench_smoke.py`, benchmark driver
  `bench/anl/anio_simd_bench.anl`, runner `bench/simd_runner.py`). The
  2026-12-22 scalar-vs-SIMD artifact
  (`bench/results/2026-12-22-simd-zwy-unbuntu26.json`) measures all 12 helpers
  on Linux x86_64 with parity PASS: native `--cpu native` speedups reach
  70.7x (`utf8_valid`), 37.7x (`find_any`), 25.5x (`find_newline`), 20.0x
  (`copy_bytes`), 18.4x (`fill_bytes`), 19.1x (`find_class`), 19.4x
  (`find_byte`), 5.0x (`count_byte`), 3.48x (`find_header_end`) and
  1.21x (`classify_mask`), while `fnv1a64`/`adler32` are ~1.0x
  (1.002x/1.047x native, 1.022x/1.028x baseline). `find_header_end` now scans
  CR/LF inline with `u8x32` blocks instead of paying a public-dispatch
  `env_get` per header line, fixing the earlier 0.37-0.38x regression. The
  benchmark gate defaults to a no-regression `min_throughput_ratio=0.97`
  per `(cpu, workload)` cell; the 2026-12-22 artifact reports gate PASS with
  all 24 cells passing and `failed_cells` empty. No Phase 2 +30-50% or
  non-Linux claim is made.
- Profile-guided measurements before/after each change; reject changes that
  trade latency for throughput unless the benchmark class explicitly targets it.

### Phase 2 acceptance

- Reproducible benchmark scripts in `bench/` build libuv and Asio with the same
  compiler and run the same workloads against `anio`.
- Published report in `docs/BENCHMARKS.md` with per-workload median and p99,
  CPU usage and RSS, on Linux (io_uring and epoll) and Windows (IOCP), plus
  macOS (kqueue) parity checks.
- Target line: geometric mean throughput uplift ≥ +30% and at least one workload
  ≥ +50%; or geometric mean latency reduction ≥ 30% with no regression in the
  other dimension beyond noise. If a target is missed, the report says so with
  the measured numbers — no claim without a result file.

### Phase 2 evidence

Observed on Linux 7.3.0-15-generic (2026-12-22), interpreter + native:
`make parity-fuzz-test` runs the native full corpus with
`PARITY_BACKEND requested=3 actual=3 fallback_errno=0`,
`PARITY_FUZZ seeds=16 steps=1664 mismatches=0`, then verifies
interpreter/native output equality on the bounded 4x12 prefix corpus and the
`ANIO_IO_URING_DISABLE=1` fallback (`requested=3 actual=1 fallback_errno=38`,
same zero-mismatch scoreboard). This is parity/robustness evidence only;
performance targets remain in `docs/BENCHMARKS.md`.

## AnLang integration

See [STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) for the agreed boundary: anio owns async transport/engine (op ids, completion queue, polling, callbacks, cancellation, timers); coroutines and synchronous I/O stay in the standard library; `std.anio` is a thin vendored adapter over anio with acyclicity `std.os <- anio <- std.anio`.

1. `anio` is imported by the AnLang standard library as `.anl` modules; no C
   ABI or shared-library boundary is required for AnLang callers.
2. AnLangCode `std.os` provides syscall-thin platform wrappers (epoll/eventfd
   initially, then io_uring/kqueue/IOCP); the engine in this repository uses
   them through normal AnLang imports.
3. The standard library wraps the polling loop (and its event tokens) in the
   coroutine scheduler and provider layer; `ANLANG_ASYNC_BACKEND=anio` selects
   it once Phase 1 conformance and parity pass.
4. The existing fallback provider stays default for platforms where an `anio`
   backend is absent, so `make test` remains green everywhere.
5. Before vendoring, publish `docs/STABLE_API.md` listing the public functions,
   types, error codes and semantics `std.anio` depends on, plus versioning rules.
   (Done: [STABLE_API.md](STABLE_API.md).)
