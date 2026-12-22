# Reference implementations: libuv and Asio

`anio` is an original AnLang implementation. libuv and Asio are used as
**reference implementations**: study their documented semantics, failure modes,
test matrix and performance methodology, adapt the useful ideas to AnLang's
syntax and runtime, and compare against them in the final validation stage.
Their source code is not copied. Respect their licenses (libuv: MIT; Asio:
Boost Software License 1.0) and keep anio's implementation independent.

## What to borrow, and what to avoid

### libuv lessons (event loop, handles, cross-platform behavior)

- **Single-threaded loop rule**: callbacks run on the loop thread and must not
  block; cross-thread interaction is limited to explicit wakeup/post
  (`anio` uses eventfd wakeup / op queue). Never call loop/backend functions
  concurrently without an explicit wakeup or ownership rule.
- **Handle lifetime is asynchronous**: a handle/operation may still have
  pending requests while closing. Mirror libuv's discipline — cancel or wait
  for pending operations, reject reuse of a closing handle, and only release
  loop/op state after close completion. In AnLang terms: generation-stamped
  handles/live checks, a `closing` state, close-while-pending rules, and stale
  handle rejection on every API.
- **Timers**: no wall-clock exactness promise; ordering by deadline/insertion;
  canceled timers are removed or marked so they never fire; repeating timers
  reschedule relative to the intended expiry, not callback completion; a zero
  timeout is still queued, not run inside timer creation. Document whether
  firing is per-loop tick and test cancel/self-cancel/cross-thread cancel.
- **fd watchers and readiness**: readiness is a hint, not a guarantee. On
  level-triggered epoll, operations must handle `EAGAIN`, short reads/writes and
  `EINTR`; drain acceptance in a bounded loop to avoid starving timers; never
  assume one event equals one operation. Handle `EMFILE`/`ENFILE` on accept
  explicitly (reserve-fd / idle-fd pattern or documented backoff) and keep the
  error visible to callers.
- **Write queues and backpressure**: a write completes only when its bytes are
  consumed/handed to the kernel (for AnLang: until the caller's `bytes` range
  can be released). Caller buffers must remain live and unmodified while
  pending; queued bytes must be drained in order; provide high-water marks,
  half-close (`shutdown write`), graceful close, and deterministic
  close-while-pending behavior. Do not grow an unbounded user-space queue.
- **Blocking work belongs off the loop**: DNS and legacy filesystem calls use a
  bounded worker pool (with queue limits and per-loop ownership) rather than
  blocking the poll thread. Never run blocking `std.os` file/DNS calls directly
  inside loop callbacks; io_uring/IOCP native completions are preferred where
  available. Avoid thread-pool starvation from callbacks that themselves block.
- **Error model**: return a stable negative error code or explicit result; map
  platform errnos at the boundary (`std.os`), never leak platform-specific
  values into the public API. Distinguish cancellation, timeout, EOF, already
  completed, invalid handle and unsupported operation.
- **Loop phases**: libuv's timers -> pending -> idle -> prepare -> poll ->
  check -> close-callbacks ordering is a useful documented model. At minimum
  define when deadlines/timers are expired relative to I/O events, keep
  completion delivery deterministic, and bound per-poll work.
- **Signals/fork/platform**: keep platform-specific mechanisms (signalfd/pipe,
  kqueue EVFILT, IOCP overlapped) inside backends; never expose them in the
  public API. Testable clock hook for timers/deadlines.

### Asio lessons (proactor, composition, cancellation, allocation)

- **Operation + completion model**: Asio's proactor (initiating function ->
  pending operation -> completion handler) maps directly to anio's stable
  op-id/token + completion queue/poll model. Separate initiation from
  completion; every operation has a well-defined completion point and exactly
  one completion (or cancellation outcome), never double-complete.
- **Cancellation is per-operation and typed**: support cancel/timeout/deadline
  deterministically for not-started vs in-flight vs completed operations; a
  unique op-id survives until completion is consumed; cancelling a completed
  op returns false, cancelling twice is harmless. Provide a per-op deadline and
  an explicit timeout error code. Closed handles cancel/reject pending ops
  according to documented close-while-pending rules.
- **No blocking/exceptional handlers**: completion handlers must not throw or
  block; errors are delivered as values/error codes. Defer heavy work, and
  keep handler execution context explicit (loop thread or worker) — in AnLang,
  callbacks are `(fnref NAME)` + `ctx u64` on the loop thread; coroutines are
  resumed by the stdlib scheduler outside anio.
- **Composed operations and buffer lifetimes**: composed ops (connect + write +
  read, TLS handshake, framing) own intermediate state and must keep buffers
  alive until the final completion; ownership transfers only at the documented
  completion point. Provide scatter/gather (multi-span bytes) and avoid a
  per-read immutable `string` allocation on hot paths (AnLang does not reclaim
  strings); expose `bytes` handle + offset/length (`read_into`/`write_from`,
  `recv_into`/`send_from`) and a buffer pool.
- **Allocation strategy**: Asio's associated allocator exists because per-op
  heap allocation dominates high-connection workloads. In anio use pre-sized
  op/completion tables, arenas/slabs (`std.mem` arena/hslot), and per-loop
  free lists; measure allocation count and RSS per 1k connections/timers.
- **Serialization without locks**: Asio uses strands to serialize handlers
  sharing an object. anio's default is single-threaded loop ownership; for
  multi-threaded use (thread-per-core / worker pools with `std.thread`), make
  ownership explicit and only allow cross-thread post/wakeup or per-loop work
  assignment. Do not silently make the loop thread-safe.
- **Graceful shutdown**: stop accepting, drain/flush queued writes (bounded),
  then shutdown write and close; define whether pending reads/writes/accepts
  are cancelled or allowed to finish. Match Asio's clarity about shutdown and
  cancellation side effects.
- **Timers and cancellation race**: expiry vs cancel vs completion must be
  resolved in one place (the loop's poll/timer expiry step) so tests can assert
  deterministic outcomes.

## Adapting to AnLang (not C++)

- Public API is plain functions (`module anio`, `anio.tcp`, ...) over opaque
  ids/handles (`i64`/`u64`), with explicit generation/liveness validation and
  stable numeric error codes in `docs/STABLE_API.md`. No C++ classes, templates
  or exceptions; effects (`io`, `alloc`, `unsafe`) are declared in signatures.
- Callbacks use existing static function values `(fnref NAME)` + `ctx u64` and
  indirect calls; the op-id/completion-queue/poll path is always available and
  closures can be added later without breaking it. Coroutine scheduling stays
  in the standard library (`std.coro`/`std.async`).
- Buffers are AnLang `bytes` handles with offset/length spans; raw pointers and
  `(unsafe ...)` are only used at syscall boundaries inside `std.os`/runtime.
  Keep allocation explicit via `std.mem` arenas/slot tables where useful.
- Platform primitives stay syscall-thin in AnLangCode `std.os`; anio contains
  all policy/state machines. Dependency direction: `std.os <- anio <- std.anio`
  (vendored snapshot + thin adapter). Sync I/O stays in `std.net`/`std.fs`.
- Interpreter and native backends must both pass every test; tests are AnLang
  programs run under both backends, with ASan/UBSan and negative cases
  (stale/forged ids, invalid offsets, closed loops).

## Validation against the references

1. **Behavioral conformance**: maintain anio tests for the documented libuv /
   Asio behaviors above — timer order/cancel/self-cancel, deadline/timeout,
   cancel pending/completed/unknown, close-while-pending, half-close, write
   queue/backpressure and watermarks, EAGAIN/short I/O, EMFILE/accept backoff,
   graceful shutdown, invalid/stale handles, multiple loops/threads, and
   loopback TCP/UDP/pipe/Unix/file/DNS/TLS-hook paths. Tests are original
   AnLang programs, not copied reference test code.
2. **Differential checks**: where practical, run the same scenario against a
   small libuv/Asio reference driver and compare observable outcomes (bytes,
   ordering, error class, completion counts), not implementation details.
3. **Performance parity and target**: build libuv 1.5x and Asio 1.3x/standalone
   with the same compiler/flags on the same machine and run the matrix in
   `docs/BENCHMARKS.md` (loop/timer, TCP echo, pipelined request/response,
   UDP echo, file I/O, DNS burst, cancellation stress). Phase 1 gate:
   throughput >= 0.97x and latency <= 1.05x of the better reference, geomean
   >= 1.00x. Phase 2 target: +30-50% throughput or -30-50% p99 latency on at
   least three workload classes with no Phase 1 regression, isolating each
   optimization (io_uring multishot/SQPOLL/provided buffers/registered files,
   IOCP batching/AcceptEx/RIO, kqueue batching, timer wheel, slabs/arenas,
   SIMD helpers with scalar fallback).
4. **No claim without evidence**: record commit SHAs, compiler/kernel flags,
   medians/p99/CPU/RSS in `bench/results/` and `docs/BENCHMARKS.md`; a
   benchmark run without green functional tests/sanitizers is not a result.

**Measured status (2026-12-21):** the harness baseline at anio commit
`13147a4eae52aefaeffad408bcbb2f2c7d865f24` measured the two workload classes
currently implemented by `bench/run.sh` (100k one-shot timer storm and
loopback TCP echo at 1/64/256 connections x 64 B/4 KiB) with libuv 1.51.0
(commit `5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b`) and standalone Asio 1.30.2
(commit `12e0ce9e0500bf0f247dbd1ae894272656456079`). The Phase 1 gate passed on
all measured cells: throughput geomean 1.1773x of the better reference and
p99 geomean 0.7240x, with per-cell details and raw repetitions in
`bench/results/2026-12-21-zwy-unbuntu26.json` and `docs/BENCHMARKS.md`. The
remaining matrix classes (repeating timers, pipelined request/response, UDP
echo, file I/O, DNS burst, cancellation stress, larger connection/payload
cells) and a sanitizer gate remain open; no Phase 2 claim has been made.

**Rerun status (2026-12-22):** two full reruns at anio engine commit
`b39852f` (`--reps 5` and `--reps 9`) on the same host produced geometric mean
throughput 1.1349x / 1.1700x and p99 0.9492x / 0.8612x, but each run failed the
Phase 1 gate on one tail-latency cell (1x64 B p99 ratio 2.53x; 1x4096 B p99
ratio 1.17x). Both results are archived honestly in
`docs/evidence/ANIO_EVIDENCE.md`; no Phase 1 PASS or Phase 2 claim is made from
these loaded-host reruns.

**Workload expansion status (2026-12-22):** the harness now implements the
previously missing workload classes with pure-AnLang drivers plus libuv/Asio
reference drivers: repeating timers (10k timers, 10 fires each), pipelined
request/response echo (1k connections x 256-deep), positional async file
read/write (4 KiB/64 KiB/1 MiB sequential/random; libuv `uv_fs_*` threadpool
vs Asio `asio::thread_pool` completions vs `anio.file.submit_read_at`/
`submit_write_at`), larger TCP cells (4096 connections and 64 KiB payloads),
and DNS warm-cache lookups (libuv/Asio have no DNS cache API, so their
reference drivers implement an equivalent in-process cache table and response
validation, recorded explicitly as a caveat). `make bench-workloads-test`
(`tests/anio_bench_workloads_smoke.py`) validates the quick harness rows,
metrics/Markdown/Phase 2 markers, positional file API in interpreter+native
modes and interpreter/native parity of the new AnLang drivers. The full
matrix was not rerun for these new classes on a quiet host, so no Phase 1/2
acceptance claim is added; Unix-domain sockets and non-loopback workloads
remain unverified.

**Matrix status (2026-12-22):** the expanded `bench/run.sh --matrix --reps 5`
matrix at anio engine commit `2fc4ba1` (result artifact
`bench/results/2026-12-22-zwy-unbuntu26.json`, schema 2) compares timer storm
(100k), timer cancellation (10k), TCP echo, UDP echo, a 1k concurrent DNS burst
against a local mock resolver, and RSS per 1k timers/connections against libuv
1.51.0 and Asio 1.30.2 with the same compiler/flags. Phase 1 gate: **FAIL**
(geomean throughput 1.0261x, p99 0.8906x; failing cell: 1k concurrent DNS
burst 0.074x throughput / 16.72x p99 latency at 65.1 MiB RSS; all timer,
cancellation, TCP echo, UDP echo and RSS cells pass in that run). Phase 2:
**NOT_MET** (+2.6% geomean throughput uplift, +10.9% p99 reduction) with
pipelined request/response, file I/O, repeating timers, larger
TCP cells and DNS warm-cache lookups marked unverified. No Phase 1/Phase 2
claim is made; the full tables are in `docs/BENCHMARKS.md`.

**SIMD benchmark status (2026-12-22):** `anio.simd` has a reproducible
pure-AnLang scalar-vs-SIMD benchmark driver (`bench/anl/anio_simd_bench.anl`),
harness (`bench/simd_runner.py`, `make simd-bench`) and smoke/gate test
(`tests/anio_simd_bench_smoke.py`, `make simd-bench-test`). The archived
artifact `bench/results/2026-12-22-simd-zwy-unbuntu26.json` (Linux x86_64,
native `baseline` and `native` CPU profiles, 256 KiB x 128 iterations x 5
repetitions) reports scalar/SIMD parity PASS for all 12 workloads and large
measured gains on scan/copy/fill/UTF-8 helpers (native `utf8_valid` 70.7x,
`find_any` 37.7x, `find_newline` 25.5x, with double-digit gains on the other
scan/copy/fill helpers), 3.48x on `find_header_end` after removing per-line
public-dispatch env checks, 1.21-1.29x on `classify_mask`, and ~1.0x on
`fnv1a64`/`adler32`. The default
gate is a no-regression `min_throughput_ratio=0.97` per `(cpu, workload)` cell
and PASSes all 24 cells; no Phase 2 +30-50% or non-Linux claim is made.
