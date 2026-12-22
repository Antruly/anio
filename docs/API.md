# API overview

Normative stable surface and versioning rules: [STABLE_API.md](STABLE_API.md).
Loop state-block layout, opaque handle encoding, capacity limits and
timer/op/completion lifecycle design: [LOOP_STATE.md](LOOP_STATE.md).
Operation-model design (states, ids, deadlines, completions, bounds):
[OP_MODEL.md](OP_MODEL.md); async file operations on that model are described in
its file-operation section and implemented in `src/anio_file.anl`
(module `anio.file`, see the section below). TCP operation helpers on the op
model: [OP_TCP.md](OP_TCP.md). Async DNS wire/query helpers live in module
`anio.dns` (`src/anio_dns.anl`, see the section below); DNS-over-TCP framing
for truncated UDP fallback lives in module `anio.dns_tcp`
(`src/anio_dns_tcp.anl`, see the section below). The asynchronous TLS
transport over `std.tls` stepwise handles lives in module `anio.tls`
(`src/anio_tls.anl`, see the section below). The Linux io_uring provider facade
lives in module `anio.uring` (`src/anio_uring.anl`, see the section below); the
additive Phase 2 opt-in io_uring surface (capability probing, batched
submit/harvest with SQE coalescing, partial/EINTR/EBUSY retry semantics and
batch/enter/submitted/coalesced/rejected counters, registered files/buffers,
optional SQPOLL with idle/fallback handling, SINGLE_ISSUER, deferred taskrun
and persistent multishot accept/recv with provided buffer ring, truthful
per-operation fallback and explicit epoll fallback, and the bounded user-space
adaptive busy-poll window, and the opt-in fire-and-forget
`IOSQE_CQE_SKIP_SUCCESS` slice) is exported by module `anio`; the
multishot/provided-buffer, busy-poll, fire-and-forget CQE-skip and
regular-file fixed-file subsets are also forwarded by module `anio.uring`. Regular-file
async operations (`anio.file`) additionally route `open`/`read`/`write`/
`close`/`stat` through the raw opt ring (request kinds `25..29`,
`IORING_OP_OPENAT`/`READ`/`WRITE`/`CLOSE`/`STATX`) when the loop backend is
io_uring, with `io_uring_file_probe()`/`io_uring_file_capabilities()`/
`io_uring_file_capability_error(feature)` probing (bits `1`/`2`/`4`/`8`/`16`,
`uring_file_feature_*`/`uring_file_all()`), `uring_file_check(loop)` preflight,
explicit epoll/worker-pool fallback accounting through
`uring_file_fallback_count`/`uring_file_fallback_error`/
`uring_file_fallback_reason` (reasons `1` non-io_uring backend, `2` capability
probe failed, `3` raw ring setup failed, `4` `ANIO_IO_URING_FILE_DISABLE`,
`5` raw submission rejected, `6` composed whole-file helper, `7` fixed-file
registration unsupported/disabled, `8` fixed-file slots full, `9` fixed-file
slot update failed), and `ANIO_IO_URING_DISABLE=1` fallback. On io_uring loops
the file route enables a 64-slot `IORING_REGISTER_FILES` table by default
(reusing `uring_register_file`'s slot lifecycle and teardown unregister):
read/write SQEs bind the target fd to a free slot (reusing an existing slot
for the same fd) and submit with `IOSQE_FIXED_FILE`, while successful close
completion releases the slots bound to that fd before dropping the table
reference and closing the fd. `io_uring_file_fixed_probe()` and
`uring_file_fixed_slots()` report raw support and the `64` slot capacity;
`uring_file_fixed_active`/`uring_file_fixed_slots_used`/`uring_file_fixed_ops`
expose table state and fixed-SQE counts on a loop, and
`ANIO_IO_URING_FILE_FIXED_DISABLE=1` is a diagnostic switch simulating
fixed-file unavailable (reason `7`/`EOPNOTSUPP` worker-pool fallback). Slot
full (`8`/`EMFILE`) and slot update failures (`9`) explicitly fall back that
operation to the worker pool without changing `anio.file` results, fd
lifecycle or epoll/disable semantics; a bad target fd (`EBADF`) keeps the
ordinary non-fixed SQE error path. `make uring-file-test`
(`tests/anio_uring_file_smoke.py`) covers interpreter+native parity, epoll and
io_uring backends, fallback, fd leak and boundary/negative cases;
`make uring-file-fixed-test` (`tests/anio_uring_file_fixed_smoke.py`) covers
fixed read/write slot reuse, `slots_full_fallback`, `file_disable`,
`ring_disable`, `fixed_unsupported`, fd leaks and interpreter/native parity
with raw `URING_FILE_FIXED_CAP`/`URING_FILE_FIXED_PASS` markers.
POSIX signal-to-loop integration lives in module `anio.signal`
(`src/anio_signal.anl`, see the section below); it uses the thin AnLangCode
`std.process.signal_watch`/`signal_unwatch` self-pipe primitive.

Authoritative AnLang module: `src/anio.anl` (module `anio`). It imports the
syscall wrappers from `std.os` (AnLangCode). API is polling/event-iteration
based until AnLang gains first-class closures. Worker-loop helpers live in
`src/anio_worker.anl` (module `anio.worker`); each loop is owned by one thread
and other threads interact through the thread-safe `loop_post` /
`loop_post_cancel` / `loop_post_stop` / `loop_wake` paths.

Cross-platform verification status, raw logs, Windows VM screenshot and
benchmark reruns: [evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md).
Linux epoll is verified in interpreter and native modes; Windows IOCP is
verified in interpreter mode on the Windows 10 VM for the implemented
overlapped subset; Linux io_uring is verified in interpreter and native modes;
kqueue remains unverified (no backend in this tree). The 2026-12-22 slice
refresh adds local command/exit-code/raw-marker/commit-SHA evidence for
io_uring multishot/provided buffers, `IO_LINK` + `CQE_SKIP_SUCCESS`,
`SQPOLL`/`SINGLE_ISSUER`/deferred taskrun, busy-poll, DNS cache, signal
wakeup, net-advanced, TLS transport, async file and the bench-matrix
Phase 1 FAIL / Phase 2 NOT_MET conclusion, with explicit unverified items
(macOS/BSD kqueue, Windows IOCP real paths for the new slices, Windows native
codegen and the unrun benchmark/sanitizer paths). Attempt 3 adds the
`uring-batch-test` slice evidence (raw `URING_BATCH_PASS case=...` /
`URING_BATCH_OK`, `docs/evidence/linux-uring-batch.log`) and records
`dns-cache-test` as local-measured pass after the `2262d84` expiry-vs-harvest
fix (`docs/evidence/linux-dns-cache.log`). Attempt 4 adds local
command/exit-code/raw-marker/commit-SHA evidence for cancellation semantics
(`make cancel-semantics-test`, `CANCEL_SEMANTICS_OK cases=41`,
`docs/evidence/linux-cancel-semantics.log`), fire-and-forget CQE_SKIP_SUCCESS
(`make uring-cqe-skip-test`, `URING_CQE_SKIP_OK`,
`docs/evidence/linux-uring-cqe-skip.log`), SIMD scan/copy
(`make simd-scan-test`, `SIMD_SCAN_CAPS`, `docs/evidence/linux-simd-scan.log`)
and expanded benchmark workloads (`make bench-workloads-test`,
`anio bench workloads smoke ok`, `docs/evidence/linux-bench-workloads.log`).
`make evidence-test` checks those artifacts (including
`tests/anio_evidence_refresh_smoke.py`).
The benchmark acceptance matrix (`make bench-matrix-test`, see
[BENCHMARKS.md](BENCHMARKS.md)) now covers 100k-timer storm, 10k timer
cancellation, TCP echo, UDP echo, 1k DNS burst and RSS per 1k
timers/connections against libuv 1.51.0 and Asio 1.30.2 on the same machine;
its 2026-12-22 result records **Phase 1 gate FAIL** (only the 1k concurrent
DNS burst cell fails; all timer, cancellation, TCP, UDP and RSS cells pass in
that run) and **Phase 2 NOT_MET**, with unimplemented workloads labeled
unverified. No public API changed for this benchmark slice.
The Linux io_uring vs epoll benchmark harness lives in `bench/run_uring.sh`
(`bench/uring_runner.py`, pure-AnLang drivers under `bench/anl/`); it writes
`bench/results/linux-<date>-<tag>.json` and `make uring-bench-test` checks its
positive JSON, threshold-gate failure, and `ANIO_IO_URING_DISABLE` skip/fallback
behavior. Benchmark drivers report `backend` and `fallback_errno` from
`loop_backend`/`loop_fallback_error` so fallback is never reported as
io_uring.

Deterministic op-model parity fuzzing lives in
`bench/anl/anio_parity_fuzz.anl` and is run by `make parity-fuzz-test`
(`tests/anio_parity_fuzz_smoke.py`). Each fixed seed expands to the same
pseudo-random operation sequence on an epoll loop and a requested io_uring loop
(falling back to epoll with a recorded errno when `ANIO_IO_URING_DISABLE=1` or
io_uring is unavailable); per-step trace records compare operation outcomes,
ready-event/completion digests, error codes, timer/pending counters and fd
leak invariants, and the scoreboard prints
`PARITY_FUZZ seeds=<N> steps=<M> mismatches=0`. The smoke test runs the full
16x104 corpus natively, compares interpreter and native stdout on a bounded
4x12 prefix (the interpreter evaluator caps execution at 1,000,000 steps), and
checks the explicit epoll fallback path. The fuzz model applies one documented
operation rule: direct drains of a registered fd are deferred because io_uring
one-shot `POLL_ADD` latches readiness in a queued CQE while epoll re-evaluates
level-triggered readiness after a drain; readiness for registered fds is
observed through explicit poll steps. No public API changed for this slice.

## Types and conventions

- Loop handle: opaque positive `i64` returned by `loop_new_with_backend()` or
  `loop_new()` (0 invalid, stale/freed handles rejected). `loop_backend(loop)`
  reports `1` for Linux epoll, `2` for Windows IOCP, `3` for Linux io_uring and
  `0` for invalid/freed loops.
- Provider selection: `loop_new()` reads `ANIO_BACKEND` — unset/`epoll` selects
  epoll (Windows IOCP only on `ENOSYS`), `io_uring`/`uring` tries io_uring and
  falls back to epoll recording the failing OS errno, `auto` tries io_uring
  then epoll, `iocp` selects IOCP, unknown values fail explicitly (`0` with
  `EINVAL`). `ANIO_IO_URING_DISABLE=1` is a diagnostic/test switch that makes
  io_uring probe return `ENOSYS` so the fallback path can be exercised on hosts
  where io_uring works. `loop_fallback_error(loop)` reports the recorded
  positive errno (`0` when no fallback), `loop_fallback_reason(loop)` reports
  the reason code (0 none, 1 probe/io_uring unavailable, 2 high-level ring
  setup failed, 3 raw opt ring setup/mmap failed, 4 raw opt ring setup failed
  with SQPOLL requested, 5
  registered files unsupported, 6 registered buffers unsupported, 7 provided
  buffer ring unsupported, 8 multishot accept unsupported, 9 multishot recv
  unsupported, 10 feature disabled by `ANIO_IO_URING_OPT_DISABLE`), and
  `loop_provider_requested(loop)` reports the requested provider id. Opt-in
  Phase 2 features are requested with `loop_new_uring_opts(features,
  batch_size)` where feature bits are 1 batching, 2 registered files, 4
  registered buffers, 8 SQPOLL, 16 multishot accept, 32 multishot recv, 64
  SINGLE_ISSUER and 128 deferred taskrun (`IORING_SETUP_DEFER_TASKRUN`, which
  implies `SINGLE_ISSUER`). Kernel rejection of
  SQPOLL/SINGLE_ISSUER/deferred-taskrun setup (`EPERM`/`ENOSYS`/`EINVAL` or
  another positive errno, including the incompatible SQPOLL+deferred-taskrun
  combination) does not fail loop creation: the loop stays io_uring on the
  standard userspace submit path, clears the rejected option bit from the
  active mask, and records `loop_opt_fallback_count(loop)` /
  `loop_opt_fallback_error(loop)` plus per-option
  `loop_sqpoll_fallback_error`/`loop_single_issuer_fallback_error`/
  `loop_defer_taskrun_fallback_error`; `loop_sqpoll_active(loop)`,
  `loop_single_issuer(loop)` and `loop_defer_taskrun(loop)` report the flags
  actually active on the raw opt ring. `ANIO_IO_URING_SQPOLL_IDLE` sets the
  SQPOLL thread idle timeout in milliseconds (default `1000`); the diagnostic
  `ANIO_IO_URING_SQPOLL_FORCE_ERRNO`,
  `ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO` and
  `ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO` switches simulate kernel setup
  rejection with a positive errno for capability/fallback tests. Unavailable
  registered/ring features or features disabled by `ANIO_IO_URING_OPT_DISABLE`
  (`all` = 255) make the constructor fall back explicitly to epoll with the
  positive errno and reason recorded.
  `loop_opt_features(loop)` returns the active mask (0 for epoll/IOCP or
  standard io_uring loops) and `loop_batch_size(loop)` the configured batch
  size (0 when not applicable). Multishot accept/recv reuse one armed request
  across `F_MORE` completions; a duplicate arm on the same fd is rejected
  `EBUSY`, and cancellation queues `IORING_OP_ASYNC_CANCEL` with dead-letter
  reclamation. Provided buffers use `IORING_REGISTER_PBUF_RING` (mode `1`) when
  the kernel accepts it, falling back to legacy `IORING_OP_PROVIDE_BUFFERS`
  (mode `2`) on `ENOSYS`/`EINVAL`/`EOPNOTSUPP` (or when
  `ANIO_IO_URING_PBUF_LEGACY=1` is set); `uring_pbuf_mode(loop)` reports the
  active mechanism. On this host (`Linux 7.3.0-15-generic`, x86_64) the probe
  reports multishot accept/recv supported, PBUF_RING accepted (default mode
  `1`), and legacy PROVIDE_BUFFERS mode `2` verified via the env switch. If
  multishot is unavailable on an io_uring loop (`ENOSYS`/`EINVAL`/missing
  active feature bit), `submit_accept_multi`/`submit_recv_multi` degrade to
  per-operation `submit_accept`/`submit_recv` submissions and record
  `uring_multishot_fallback_count`/`uring_multishot_fallback_error` instead of
  failing silently. On epoll/IOCP they return `-1`/`ENOSYS` (boolean
  registration helpers `false`/`ENOSYS`) with zero fallback counters.
- Timer id: positive `i64`.
- Operation id (`op_id`): positive `i64` from `op_begin`, monotonic per loop
  and never reused for the loop lifetime. Operation states: 0 free/unknown,
  1 pending, 2 completed, 3 cancelled. Tokens are any `u64` at the op layer
  (including 0); kinds are any `u32`.
- Completion index: `u64` in `[0, completion_count(loop))`; out-of-range
  indexes return 0.
- Deadline timeout error code: `err_timeout()` = `110`.
- Event mask: `u32` bits — 1 read, 2 write, 4 error/hangup, 8 timer, 16 signal.
- Reserved token 0 is used internally by the wakeup path (eventfd on epoll,
  an internal wake-eventfd poll SQE on io_uring, `PostQueuedCompletionStatus`
  key 0 on IOCP), by the epoll/io_uring post-queue pipe and by the loop-owned
  signal self-pipe, and is never returned in ready events; `add_fd` rejects it.
  The op layer allows token 0.
- Threading: loops are single-threaded owners; loop-mutating functions
  (`poll`, `op_*`, `timer_*`, `add_fd`, `signal_start`, `signal_stop`,
  `loop_shutdown`, `loop_free`, ...) are loop-thread only. Other threads may
  call `loop_post`, `loop_post_cancel`, `loop_post_stop`, `loop_wake` and
  `loop_stop` while the loop remains valid. POSIX signal handlers installed by
  `std.process.signal_watch` only write one byte to the loop-owned nonblocking
  self-pipe; all watch completion/callback dispatch happens on the loop thread.
  Multiple workers use one independent loop per `std.thread` thread.
- Multi-listener / `SO_REUSEPORT`: multiple listeners are supported on
  distinct ports (bind `port 0` to allocate ephemeral ports). Same-port
  multi-listener binding with `SO_REUSEPORT` is **not** provided because
  AnLangCode `std.os` does not expose `setsockopt`/`SO_REUSEPORT`; this remains
  a documented gap (see `docs/STDLIB_CONTRACT.md`).
- Ready entry metadata: `ready_result`/`ready_error`/`ready_op`/`ready_data`
  expose completion result, mapped error, bound op id and received bytes for
  IOCP and io_uring completions; they are `0`/empty for timers and epoll
  readiness entries (io_uring legacy `submit_recv` fills `ready_data`).
- Negative validation and error codes: validation failures in the loop module
  (invalid/freed/forged loop handles, unknown/negative timer ids or op ids,
  duplicate/zero fd registration arguments) return their documented sentinel
  (`0`, `-1` or `false`) without setting errno. OS-backed failures preserve the
  positive errno (`EINVAL=22`, `EBADF=9`, `ENOENT=2`, `EEXIST=17`,
  `ENOSYS=38`), completion errors carry `err_timeout()=110` or the positive
  POSIX errno, and io_uring operations on an epoll loop fail with `-1`/`false`
  and `ENOSYS` (invalid feature masks/backends fail with `0`/`EINVAL`).
  `make negative-matrix-test` verifies the table-driven matrix and records
  each case as `NEG_CASE ok=<api>.<case> errno=<n>` plus
  `NEG_MATRIX_OK cases=N`.

## Functions

| Function | Description |
| --- | --- |
| `loop_new() -> i64` | Create a loop selected by `ANIO_BACKEND` (default epoll + wakeup eventfd on Linux, IOCP completion port on Windows; `io_uring`/`auto` try io_uring with explicit fallback). Returns a positive generation-tagged handle, or 0 on failure (`errno` preserved/EINVAL for unknown provider). |
| `loop_new_with_backend(backend u32) -> i64` | Create a loop for provider id `0` auto (io_uring then epoll), `1` epoll, `2` IOCP, `3` io_uring with epoll fallback. Invalid ids return `0` with `EINVAL`. |
| `loop_fallback_error(loop i64) -> i64` | Positive OS errno recorded when a requested io_uring/auto backend failed setup and fell back to epoll; `0` when no fallback or invalid/freed loop. |
| `loop_provider_requested(loop i64) -> u32` | Provider id requested at loop creation (`0` auto, `1` epoll, `2` IOCP, `3` io_uring); `0` invalid/freed. |
| `backend_auto()/backend_epoll()/backend_iocp()/backend_io_uring() -> u32` | Pure constants `0/1/2/3`. |
| `io_uring_probe_raw() -> i64` | Probe raw `io_uring_setup`/`io_uring_enter`/`io_uring_register`; `0` available or positive OS errno (`ENOSYS` when `ANIO_IO_URING_DISABLE=1`). |
| `io_uring_probe() -> i64` | Probe full io_uring availability (raw probe plus mapped ring init/destroy); `0` available or positive OS errno. |
| `loop_free(loop i64) -> unit` | Release backend resources and loop-owned buffers/arena. Safe on 0, stale or freed loop; stale handles are rejected afterwards. |
| `loop_wake(loop i64) -> unit` | Wake a blocked `poll` without stopping the loop (eventfd signal on epoll/io_uring / IOCP `PostQueuedCompletionStatus` key 0). |
| `loop_stop(loop i64) -> unit` | Set stop flag and wake a blocked `poll` via `loop_wake`. |
| `loop_stopped(loop i64) -> bool` | Query stop flag. |
| `loop_shutdown(loop i64) -> u64` | Gracefully shut down on the loop thread: cancel all pending operations without completions, clear pending timers, set the stop flag and wake a blocked `poll`. Returns the number of cancelled operations; `0` on invalid/freed/already-stopped loops. |
| `loop_post(loop i64, token u64, events u32) -> bool` | Thread-safe: enqueue a ready event (nonzero token and events) and wake a blocked `poll`; delivered by the next `poll` as ready entries (bounded post queue, events beyond the 128-entry ready cap are retained for later polls). `false` on invalid/freed/stopped loop, zero token/events or full queue. Epoll/io_uring write a 32-byte record to a loop-owned nonblocking pipe; IOCP uses `iocp_post`. |
| `loop_post_cancel(loop i64, op i64) -> bool` | Thread-safe request to cancel pending `op` on the loop thread; processed by the next `poll` via `op_cancel` (unregistering action fds/freeing owned buffers). `false` on invalid/freed/stopped loop, non-positive op, full queue or IOCP in this slice (epoll/io_uring supported). |
| `loop_post_stop(loop i64) -> bool` | Thread-safe request to stop the loop; processed by the next `poll` (sets stop flag, clears ready state, returns `0`). `false` on invalid/freed/already-stopped loop, full queue or IOCP in this slice (epoll/io_uring supported). |
| `loop_backend(loop i64) -> u32` | Backend id: 1 epoll (Linux), 2 IOCP (Windows), 3 io_uring (Linux), 0 invalid/freed. |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | Schedule timer; `repeat_ms == 0` is one-shot. Returns id, 0 on failure/stopped. |
| `timer_stop(loop i64, id i64) -> bool` | Cancel a pending timer via O(1) id-hash lookup and unlink from the timing wheel/due list. |
| `timer_count(loop i64) -> i64` | Pending timer count. |
| `poll(loop i64, timeout_ms i64) -> i64` | One loop iteration. `timeout_ms` < 0 waits for I/O/wakeup, 0 non-blocking, > 0 max wait; the wait is shortened to the earliest timer or pending operation deadline. Fires due timers, collects I/O readiness/completions, dispatches ready entries to pending event-driven ops (kind `anio.op_tcp` helpers), and then expires still-pending operations whose deadline passed (up to 64 per poll, deterministic order; a completion observed in the same poll wins over an elapsed deadline) before returning. Returns ready-event count or -1 on syscall error. |
| `hook_prepare()/hook_idle()/hook_check() -> u32` | Pure hook-kind constants `1`/`2`/`3`. |
| `loop_hook_register(loop i64, kind u32, ctx u64) -> i64` | Register an ordered hook slot for `kind` (`1` prepare, `2` idle, `3` check) with user `ctx`. Returns a positive loop-tagged handle, or `0` for invalid/freed/stopped loop, invalid kind, duplicate active `(kind, ctx)`, full 64-slot table or allocation failure. |
| `loop_hook_unregister(loop i64, handle i64) -> bool` | Remove an active hook slot; `true` when removed, `false` for invalid/freed loop or unknown/stale/already-removed/cross-loop handle. |
| `loop_hook_count(loop i64, kind u32) -> u64` | Active hooks for `kind`; `0` for invalid kind/loop. |
| `loop_hook_total(loop i64) -> u64` | Total active hooks on the loop; `0` invalid/freed. |
| `loop_hook_handle(loop i64, kind u32, index u64) -> i64` | Handle of the `index`-th active hook of `kind` in registration order; `0` out of range/invalid. |
| `loop_hook_ctx(loop i64, handle i64) -> u64` | Stored user ctx for an active handle; `0` invalid/stale. |
| `loop_hook_kind(loop i64, handle i64) -> u32` | Hook kind `1`/`2`/`3` for an active handle; `0` invalid/stale. |
| `loop_hook_valid(loop i64, handle i64) -> bool` | True when `handle` is an active hook on `loop`; false invalid/freed/stale/cross-loop. |
| `run_once(loop i64, timeout_ms i64, prepare_cb fn, idle_cb fn, check_cb fn) -> i64` | Run one hooked iteration: prepare hooks in registration order at start; when there are no pending timers and no ready events and idle hooks exist, invoke idle hooks in order and poll non-blocking (`0`), otherwise poll with `timeout_ms` (bounded by timers/deadlines); then invoke check hooks in order. Callbacks have type `(fn (params u64) (ret unit) (effects io alloc abort))` and receive each registered slot's `ctx`. Returns ready-event count, `-1` on invalid/freed loop, nested reentry or syscall error, `0` when stopped (stopped loops short-circuit without invoking hooks). |
| `run(loop i64, timeout_ms i64, prepare_cb fn, idle_cb fn, check_cb fn) -> i64` | Drive `run_once` iterations until the loop is stopped or an iteration fails; returns the summed ready-event count, `-1` on invalid/freed loop, nested reentry or syscall error. Stops requested in prepare/idle skip poll and check for that iteration; a stop requested during poll still runs the check phase before the loop exits. |
| `ready_count(loop i64) -> i64` | Events stored by the last poll. |
| `ready_token(loop i64, index u64) -> u64` | Event token (timer id for timers, user token for I/O); 0 out of range. |
| `ready_events(loop i64, index u64) -> u32` | Event mask; 0 out of range. |
| `ready_result(loop i64, index u64) -> i64` | Completion result (bytes for send/recv, new fd for accept, 0 otherwise); 0 out of range. |
| `ready_error(loop i64, index u64) -> i64` | Completion error (mapped AnLang errno, 0 success); 0 out of range. |
| `ready_op(loop i64, index u64) -> i64` | Operation id bound to an IOCP/io_uring completion ready entry; 0 for timers/epoll/out of range. |
| `ready_data(loop i64, index u64) -> string` | Received bytes for an IOCP/io_uring legacy recv ready entry (copy valid until next poll); empty otherwise. |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | Register `fd` with mask `events` (1 read, 2 write) and nonzero `token`. Epoll registers readiness; io_uring arms a poll_add SQE per registration and re-arms on delivery; IOCP associates the fd with completion key = fd and stores token/interest. Rejects invalid loops, negative fds, zero token, zero mask and duplicate active registration. |
| `event_read() -> u32` | 1 |
| `event_write() -> u32` | 2 |
| `event_error() -> u32` | 4 |
| `event_timer() -> u32` | 8 |
| `event_signal() -> u32` | 16 |
| `signal_kind() -> u32` | Reserved signal-watch op kind `4120`. |
| `signal_start(loop i64, sig i64, token u64, ctx u64) -> i64` | Register a one-shot POSIX signal watch (SIGINT/SIGTERM/SIGUSR1/etc.; `1..64`, excluding SIGKILL/SIGSTOP) with token and user `ctx`. Returns positive watch op id or `0` on invalid/freed/stopped loop, invalid signal, unsupported backend or failure. |
| `signal_stop(loop i64, watch i64) -> bool` | Cancel a pending signal watch without a completion; `false` when unknown, not kind `4120`, or already terminal. |
| `signal_count(loop i64) -> u64` | Pending signal-watch op count; `0` for invalid/freed loops. |
| `remove_fd(loop i64, fd i64) -> bool` | Unregister `fd` from the loop. On IOCP also cancels a pending submission on that fd; on io_uring drops the registration and marks any in-flight poll_add completion dead-letter. False on invalid loop/fd, unknown registration or backend error. |

Loop hooks follow the existing static-callback convention (`(fnref NAME)` +
`ctx u64`, as in `anio.signal.dispatch` / `std.sched.run_once`): AnLang v1
function values cannot be stored in `bytes` state, so the loop stores ordered
hook slots (`kind`, `ctx`) and `run`/`run_once` take the per-phase callback
function values, invoking them once per registered slot in registration order
with that slot's `ctx`. Registration/iteration are reentrancy-safe: hooks added
during a phase become visible on the next phase/iteration and hooks removed
during a phase are skipped before invocation; nested `run`/`run_once` on the
same loop returns `-1` without corrupting state. Hook handles are loop-tag,
slot and order tagged, so stale, forged and cross-loop handles are rejected.
The lazy per-loop 64-slot table is released by `loop_free`. `make
loop-hooks-test` covers order, idle/timeout semantics, unregister/stale/query
cases, reentrancy/stop/wakeup, epoll + io_uring + `ANIO_IO_URING_DISABLE=1`
fallback parity, `/proc/self/fd` leak checks and ASan/LSan.

## POSIX signal integration (`anio.signal`, `src/anio_signal.anl`)

Thin facade over module `anio` signal watches. Each watch is a one-shot pending
operation of kind `4120` backed by a lazily created loop-owned nonblocking
self-pipe. `signal_start` installs the AnLangCode `std.process.signal_watch`
self-pipe handler for the loop's write fd (up to 8 watcher fds per signal;
duplicate watch idempotent). When a watched signal is delivered, the handler
writes one byte (the signal number) to the pipe; the next `poll` drains it on
the loop thread, completes every pending watch for that signal with
`result = sig`, `error = 0`, appends a completion record and a ready entry with
`events = event_signal()` (`16`), `token = watch op id`, `ready_result = sig`,
and `ready_op = watch op id`. The last pending watch for a signal removes its
watcher and restores the previous disposition. Cancelling a watch before or
after the signal was raised (but before delivery is drained) suppresses its
completion/callback; `loop_shutdown` cancels pending signal watches and
`loop_free` unwatches them and closes the self-pipe. IOCP/non-POSIX hosts have
no signal self-pipe (`signal_start` returns `0`).

| Function | Description |
| --- | --- |
| `kind() -> u32` | Reserved signal-watch op kind `4120`. |
| `event_signal() -> u32` | Signal ready-event bit `16`. |
| `sig_int() / sig_term() / sig_usr1() -> i64` | Signal numbers `2` / `15` / `10` (Linux/POSIX). |
| `start(loop i64, sig i64, token u64, ctx u64) -> i64` | Register one-shot watch; returns watch op id or `0`. `ctx` is stored in op `aux1`. |
| `stop(loop i64, watch i64) -> bool` | Cancel a pending watch without completion; alias `cancel`. |
| `count(loop i64) -> u64` | Pending watch count. |
| `dispatch(loop i64, cb (fn (params i64 u64) ...)) -> u64` | Call `cb(sig, ctx)` on the loop thread for each signal ready entry from the last `poll`; returns callback count. Call immediately after `poll` on the loop thread. |

## io_uring operations (Linux)

These additive helpers require the io_uring backend (id `3`); on epoll/IOCP
they return `-1` with `errno = ENOSYS` for the new operations, while the
legacy `submit_recv`/`submit_send`/`submit_accept`/`submit_connect` helpers
dispatch to IOCP or io_uring depending on the loop backend and return `-1` on
epoll. Each submission begins a stable op id (kinds `1..4` legacy and
`10 read`, `11 write`, `12 poll`, `13 close`, `14 timeout`), queues an SQE
through `std.os` io_uring primitives, and completes through the loop
completion queue and ready metadata.

| Function | Description |
| --- | --- |
| `submit_read(loop, fd, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | Queue `IORING_OP_READ` into caller `bytes` buffer `buf[0..len)` (zero-copy; buffer must stay live and unmodified until completion). `offset = 0xFFFFFFFFFFFFFFFF` means current offset. Completion result is bytes read (0 EOF) or `-1` with positive errno. |
| `submit_write(loop, fd, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | Queue `IORING_OP_WRITE` from caller `bytes` buffer `buf[0..len)` (zero-copy; caller keeps it live). Completion result is bytes written or `-1` with errno. |
| `submit_poll(loop, fd, events u32, token u64, deadline_ms i64) -> i64` | Queue `IORING_OP_POLL_ADD` for unified mask `1..7`; completion result is raw kernel `revents` (or `-1` with errno) and ready events map to loop read/write/error bits. |
| `submit_close(loop, fd, token u64, deadline_ms i64) -> i64` | Queue `IORING_OP_CLOSE`. On successful submission ownership of `fd` transfers to the kernel/ring; callers must not close it again even if the op is later cancelled. Completion result `0` or `-1` with errno. |
| `submit_timeout(loop, timeout_ms u64, token u64) -> i64` | Queue `IORING_OP_TIMEOUT` (`timeout_ms > 0`). Completion on expiry is `result 0`, `error err_timeout()` (`110`), ready event timer (`8`). |
| `io_uring_cq_harvested(loop) -> u64` | Number of completion-queue entries harvested into the loop model; `0` for non-io_uring/invalid loops. |
| `io_uring_dead_letters(loop) -> u64` | Number of stale/cancelled/late completions discarded; `0` for non-io_uring/invalid loops. |
| `io_uring_pending_requests(loop) -> u64` | Request slots currently active, deferred or dead-draining; `0` for non-io_uring/invalid loops. |
| `io_uring_cancels(loop) -> u64` | Pending io_uring operations marked cancelled/dead-letter (`op_cancel`/deadline). |
| `io_uring_loop_timeouts(loop) -> u64` | Internal wait-timeout SQEs submitted by `poll`. |

Legacy `submit_recv`/`submit_send`/`submit_accept`/`submit_connect` on io_uring
use kinds `1..4`, copy recv/send data into ring-owned buffers, and fill
`ready_result`/`ready_error`/`ready_op`/`ready_data` for completed legacy
recv operations. `submit_accept` returns a non-blocking close-on-exec accepted
fd in the completion result.

### Phase 2 io_uring optimization operations (Linux, additive)

These opt-in helpers are exported by module `anio`; they require the io_uring
backend (id `3`) and an appropriate active feature bit from
`loop_new_uring_opts`, returning `-1` with `errno = ENOSYS` on epoll/IOCP or
when the feature is not active (boolean registration helpers return `false`
with errno). Unsupported kernel features are reported truthfully by capability
probing; no caller should assume a host supports them.

| Function | Description |
| --- | --- |
| `uring_opt_batch()`, `uring_opt_files()`, `uring_opt_buffers()`, `uring_opt_sqpoll()`, `uring_opt_multishot_accept()`, `uring_opt_multishot_recv()`, `uring_opt_single_issuer()`, `uring_opt_defer_taskrun()` `-> u32` | Pure feature-bit constants `1/2/4/8/16/32/64/128`. |
| `uring_opt_all() -> u32` | All feature bits (`255`). |
| `io_uring_opt_capabilities() -> u64` | Probe host support for all Phase 2 features; returns the supported feature-bit mask (`0` when io_uring is unavailable; honours `ANIO_IO_URING_OPT_DISABLE`). |
| `io_uring_opt_capability_error(feature u32) -> i64` | Probe one single-bit feature; `0` when supported, else positive errno (`ENOSYS` io_uring unavailable, `EOPNOTSUPP` opcode/flag/feature unsupported or env-disabled, `EINVAL` invalid feature bit, or the actual syscall errno; honors the diagnostic `ANIO_IO_URING_*_FORCE_ERRNO` switches). |
| `loop_new_uring_opts(features u32, batch_size u32) -> i64` | Create a Linux loop requesting the feature mask; `features == 0` means batching only; `batch_size` 0 defaults to 32 and is clamped to 1..64. SQPOLL/SINGLE_ISSUER/deferred-taskrun setup rejections degrade to the standard submit path with `loop_opt_fallback_count`/`loop_opt_fallback_error` and per-option errors recorded instead of failing loop creation; unavailable registered/ring features or env-disabled features fall back explicitly to epoll recording `loop_fallback_error`/`loop_fallback_reason`; unknown feature bits fail with `0`/`EINVAL`. |
| `loop_fallback_reason(loop) -> u32` | Recorded fallback reason code (table above); `0` for no fallback or invalid/freed loops. |
| `loop_opt_features(loop) -> u32` | Active feature mask for an opt-in io_uring loop (rejected option bits cleared); `0` for epoll/IOCP/standard io_uring or invalid/freed loops. |
| `loop_batch_size(loop) -> u32` | Configured batch size (queued SQEs/harvest peek cap); `0` for epoll/IOCP or invalid/freed. |
| `loop_sqpoll_active(loop) -> bool` | True when the loop's raw opt ring is actually using `IORING_SETUP_SQPOLL` (false after rejection/degradation or on epoll/IOCP/invalid/freed). |
| `loop_single_issuer(loop) -> bool` | True when the raw opt ring is actually using `IORING_SETUP_SINGLE_ISSUER` (explicit bit 64 or implied by deferred taskrun). |
| `loop_defer_taskrun(loop) -> bool` | True when the raw opt ring is actually using `IORING_SETUP_DEFER_TASKRUN`. |
| `loop_opt_fallback_count(loop) -> u64` | Number of SQPOLL/SINGLE_ISSUER/deferred-taskrun option setup rejections recorded on this loop; `0` non-io_uring/invalid/freed or none. |
| `loop_opt_fallback_error(loop) -> i64` | Positive OS errno recorded for the last rejected option setup (`EPERM`/`ENOSYS`/`EINVAL`/...); `0` when none or non-io_uring/invalid/freed. |
| `loop_sqpoll_fallback_error(loop) -> i64`, `loop_single_issuer_fallback_error(loop) -> i64`, `loop_defer_taskrun_fallback_error(loop) -> i64` | Per-option positive OS errno recorded for the last rejection/degradation; `0` when none or non-io_uring/invalid/freed. |
| `uring_set_batch_size(loop, size u32) -> bool` | Update batch size `1..64` (`0` resets to 64); false/`EINVAL` for out-of-range or non-io_uring/invalid loops. |
| `uring_flush(loop) -> i64` | Explicitly submit queued high-level and raw opt SQEs, coalescing multiple queued SQEs into one `io_uring_enter` per ring and retrying partial submissions, `EINTR` and `EBUSY` (bounded) while preserving queued SQEs on fatal failures; returns submitted count (`0` for valid non-io_uring loops; SQPOLL may return 0 when the kernel poller already consumed the SQEs), or `-1` with errno. |
| `uring_batch_submits(loop) -> u64` | Count of batched submit calls flushing >= 2 queued SQEs. |
| `uring_batch_harvests(loop) -> u64`, `uring_batch_cqes(loop) -> u64` | Count of harvest calls returning >= 2 CQEs and total CQEs from those batched harvests. |
| `uring_batch_enters(loop) -> u64` | Total `io_uring_enter` submission attempts made by the batch submit/retry paths (high-level and raw opt rings, including `EINTR`/`EBUSY`/partial retries); `0` on epoll/IOCP/invalid/freed loops. |
| `uring_batch_submitted(loop) -> u64` | Total SQEs accepted by the kernel through batch submit/retry paths; `0` on epoll/IOCP/invalid/freed loops. |
| `uring_batch_coalesced(loop) -> u64` | Total SQEs submitted beyond the first in one enter (coalesced enter calls avoided; `sum(max(0, submitted_per_enter - 1))`); `0` on epoll/IOCP/invalid/freed loops. |
| `uring_batch_rejected(loop) -> u64` | Retryable batch submission rejections encountered (bounded `EINTR`/`EBUSY` retries, partial/short submissions and fatal submit failures); a rejected partial submission still submits remaining SQEs, and a fatal rejection leaves queued SQEs for the next flush. `0` on normal paths or epoll/IOCP/invalid/freed loops. |
| `submit_nop(loop, token u64, deadline_ms i64) -> i64` | Submit an `IORING_OP_NOP` (raw opt ring when present, otherwise high-level ring); completion result/error 0 and ready event mask 2. Returns op id or `-1`. |
| `uring_set_cqe_skip(loop i64, enabled u32) -> bool` | Explicit loop-option/API switch for fire-and-forget `IOSQE_CQE_SKIP_SUCCESS` submissions on valid epoll (`1`) and io_uring (`3`) loops (`enabled` `0`/`1`); `false`/`EINVAL` for other values, `false`/`EBADF` for invalid/freed loops, `false`/`ENOSYS` for IOCP loops. |
| `uring_cqe_skip_enabled(loop i64) -> bool` | True when fire-and-forget CQE-skip is enabled on an epoll/io_uring loop; false otherwise. |
| `uring_cqe_skip_requested(loop i64) -> u64` | Fire-and-forget CQE-skip submissions requested (accepted + rejected); `0` on invalid/freed/IOCP loops. |
| `uring_cqe_skip_submitted(loop i64) -> u64` | Fire-and-forget submissions actually submitted with `IOSQE_CQE_SKIP_SUCCESS`; `0` on invalid/freed/IOCP loops. |
| `uring_cqe_skip_rejected(loop i64) -> u64` | Fire-and-forget submissions whose skip flag was rejected/unsupported and degraded to normal submissions; `0` on invalid/freed/IOCP loops. |
| `uring_cqe_skip_error(loop i64) -> i64`, `uring_cqe_skip_last_error(loop i64) -> i64` | Positive OS errno recorded for the last skip-flag rejection/degradation; `0` when none or invalid/freed/IOCP. |
| `io_uring_cqe_skip_probe() -> i64` | Probe raw ring `IOSQE_CQE_SKIP_SUCCESS` support with a silent NOP + timeout CQE check; `0` available or positive errno (`ENOSYS` unavailable, `EOPNOTSUPP` flag ignored/unsupported). |
| `submit_nop_cqe_skip(loop i64, token u64, deadline_ms i64) -> i64` | Fire-and-forget `IORING_OP_NOP` marker with `IOSQE_CQE_SKIP_SUCCESS` (requires `uring_set_cqe_skip(loop, 1)`). Allocates no op/request slot and emits no completion/ready entry on success; degrades to a normal non-skip submission with recorded errno when unsupported. Returns a positive submission id (not an op id) or `-1`. |
| `submit_write_cqe_skip(loop i64, fd i64, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | Fire-and-forget write with `IOSQE_CQE_SKIP_SUCCESS` (requires the switch); payload staged into a loop-owned mapping retained until `loop_free`, no op/request slot or completion; epoll executes the write synchronously; degrades to normal submission with recorded errno when unsupported. Returns submission id or `-1` (`EBADF`/`EINVAL`/`ENOSYS`/`EAGAIN`). |
| `submit_close_cqe_skip(loop i64, fd i64, token u64, deadline_ms i64) -> i64` | Fire-and-forget close with `IOSQE_CQE_SKIP_SUCCESS` (requires the switch); fd ownership transfers to the kernel/ring on io_uring submission or the fd closes immediately on epoll; no op/request slot or completion; degrades to normal submission with recorded errno when unsupported. Returns submission id or `-1` (`EBADF`/`EINVAL`/`ENOSYS`). |
| `uring_register_file(loop, slot u32, fd i64) -> bool` | Register/update fixed-file slot 0..63 in the loop's 64-entry table (`fd < 0` clears; the table is enabled by default for io_uring loops and reused by the regular-file SQE path); false/errno on unsupported/invalid/update failure. |
| `io_uring_file_fixed_probe() -> i64` | Probe raw `IORING_REGISTER_FILES` 64-slot fixed-file support; `0` available or positive errno (`ENOSYS` io_uring disabled, `EOPNOTSUPP` file/fixed route disabled or registration unsupported). |
| `uring_file_fixed_slots() -> u32` | Fixed-file slot capacity constant (`64`) reused by the regular-file SQE route. |
| `uring_file_fixed_active(loop) -> bool` | True when the loop's registered fixed-file table is active (io_uring backend only). |
| `uring_file_fixed_slots_used(loop) -> u32` | Occupied slots (`0..64`) in the loop's fixed-file table; `0` for inactive/non-io_uring/invalid/freed loops. |
| `uring_file_fixed_ops(loop) -> u64` | Regular-file read/write SQEs submitted with `IOSQE_FIXED_FILE`; `0` for non-io_uring/invalid/freed loops. |
| `uring_file_last_submit_reason(loop) -> u32` | Reason hint of the last failed regular-file SQE submission (`0` none or generic `1..6`, `7` fixed unsupported, `8` fixed slots full, `9` fixed slot update failed); `0` for invalid/freed loops. |
| `submit_read_file_fixed(loop, file_index u32, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | Submit `IORING_OP_READ` with `IOSQE_FIXED_FILE`; bytes are staged in a loop-owned host mapping and copied back into caller `bytes` buffer `buf` on completion (length restored). Returns op id or `-1`. |
| `submit_write_file_fixed(loop, file_index u32, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | Submit `IORING_OP_WRITE` with `IOSQE_FIXED_FILE`, copying caller `bytes` range into a loop-owned staging mapping before submission. |
| `uring_register_buffers(loop, count u32, buf_size u64) -> bool` | Allocate/register `count` (1..64) fixed buffers of `buf_size` (1..1 MiB) for `READ_FIXED`/`WRITE_FIXED`; false/errno on unsupported/invalid/already-registered/failure. |
| `uring_unregister_buffers(loop) -> bool` | Unregister/release the fixed-buffer pool and host mappings; fails with `EAGAIN` while any pool buffer is busy, `EBADF` if none registered. |
| `submit_read_fixed(loop, file_index u32, buf_index u32, len u64, offset u64, token u64, deadline_ms i64) -> i64` | Submit `IORING_OP_READ_FIXED` using registered file slot and registered buffer index; result bytes and data via `ready_data`. |
| `submit_write_fixed(loop, file_index u32, buf_index u32, data string, offset u64, token u64, deadline_ms i64) -> i64` | Submit `IORING_OP_WRITE_FIXED`; `data` is copied into the registered pool buffer first; result bytes written. |
| `uring_registered_file_ops(loop) -> u64`, `uring_registered_buf_ops(loop) -> u64` | Successful fixed-file/fixed-buffer raw submissions. |
| `uring_sqpoll_active(loop) -> bool` | True when the loop's raw opt ring used `IORING_SETUP_SQPOLL` (alias of `loop_sqpoll_active`). |
| `loop_sqpoll_active(loop) -> bool` / `loop_single_issuer(loop) -> bool` / `loop_defer_taskrun(loop) -> bool` | Actual raw-ring option flags active on the loop (false after kernel rejection/degradation or on epoll/IOCP/invalid/freed). |
| `loop_opt_fallback_count(loop) -> u64` / `loop_opt_fallback_error(loop) -> i64` | Recorded option setup rejection count and last positive errno (e.g. `EPERM`/`ENOSYS`/`EINVAL`) when SQPOLL/SINGLE_ISSUER/deferred taskrun fell back to the standard submit path. |
| `loop_sqpoll_fallback_error(loop) -> i64` / `loop_single_issuer_fallback_error(loop) -> i64` / `loop_defer_taskrun_fallback_error(loop) -> i64` | Per-option last rejection errno; `0` when the option was accepted/not requested or the loop is epoll/IOCP/invalid/freed. |
| `submit_accept_multi(loop, fd i64, token u64, deadline_ms i64) -> i64` | Submit persistent multishot accept (`IORING_ACCEPT_MULTISHOT`); each accepted connection is a ready entry (token, event_read, `ready_result` = accepted fd) while the op stays pending across `F_MORE` completions; terminal CQE/cancel completes it. Duplicate arm on the same fd returns `-1`/`EBUSY`. Unavailable multishot (`ENOSYS`/`EINVAL`/no bit 16) degrades to per-operation `submit_accept` with recorded fallback count/error; `-1`/`ENOSYS` on epoll/IOCP. |
| `uring_setup_buf_ring(loop, bgid u32, entries u32, buf_size u64) -> bool` | Allocate/register provided buffers for multishot recv (`entries` power of two 1..64, buffer size 1..64 KiB, `bgid <= 65535`): `IORING_REGISTER_PBUF_RING` (mode `1`) or legacy `IORING_OP_PROVIDE_BUFFERS` (mode `2`) on `ENOSYS`/`EINVAL`/`EOPNOTSUPP` or `ANIO_IO_URING_PBUF_LEGACY=1`. False/errno on unsupported/invalid (`EINVAL`)/already-registered (`EBUSY`)/failure; `ENOSYS` on epoll/IOCP or without bit 32. |
| `submit_recv_multi(loop, fd i64, token u64, deadline_ms i64) -> i64` | Submit persistent multishot recv (`IOSQE_BUFFER_SELECT` + `IORING_RECV_MULTISHOT`) using the provided buffer ring; each chunk is a ready entry with `ready_data`/`ready_result` while the op stays pending; buffers are returned after payload copy and exhaustion reports `ENOBUFS` (`105`). Duplicate arm on the same fd returns `-1`/`EBUSY`; missing ring with active bit returns `-1`/`EINVAL`. Unavailable multishot degrades to per-operation `submit_recv` with recorded fallback count/error; `-1`/`ENOSYS` on epoll/IOCP. |
| `uring_pbuf_mode(loop) -> u32` | Active provided-buffer mechanism: `0` none, `1` `IORING_REGISTER_PBUF_RING`, `2` legacy `IORING_OP_PROVIDE_BUFFERS`; `0` for non-io_uring/invalid/freed loops. |
| `uring_multishot_fallback_count(loop) -> u64` | Number of multishot accept/recv submissions degraded to per-operation submit; `0` non-io_uring/invalid/freed. |
| `uring_multishot_fallback_error(loop) -> i64` | Positive OS errno recorded for the last multishot-to-per-op fallback (`ENOSYS`/`EINVAL`/`EOPNOTSUPP`); `0` when none/invalid/freed. |
| `uring_multishot_accept_cqes(loop) -> u64`, `uring_multishot_recv_cqes(loop) -> u64` | Delivered multishot CQEs (including terminal CQEs). |
| `uring_async_cancels(loop) -> u64` | `IORING_OP_ASYNC_CANCEL` SQEs queued for cancelled raw opt operations. |

### io_uring fire-and-forget CQE_SKIP_SUCCESS (Linux, additive)

This additive slice exposes `IOSQE_CQE_SKIP_SUCCESS` (SQE flag value `64`,
`iosqe_cqe_skip_success()`, capability feature bit `2` via
`uring_link_feature_skip_success()`) as an explicit opt-in loop switch for
fire-and-forget submissions whose result is not awaited: NOP markers,
fire-and-forget writes and close. `uring_set_cqe_skip(loop, 1)` enables it on
epoll and io_uring loops (explicit epoll fallback loops created with
`ANIO_IO_URING_DISABLE=1` keep identical semantics and counters); the switch
defaults off and `submit_*_cqe_skip` returns `-1`/`ENOSYS` while off.
`uring_cqe_skip_requested/submitted/rejected` record requested, actually
flagged and degraded submissions (`requested == submitted + rejected` for
successful calls), and `uring_cqe_skip_error`/`uring_cqe_skip_last_error`
return the positive errno of the last rejection.

Fire-and-forget submissions never allocate an operation or kernel request
slot: they return a positive submission id (not an op id), emit no
completion or ready entry on success, and leave `op_pending_count`,
`io_uring_pending_requests`, `completion_count` and `ready_count` unchanged.
Write payloads are copied into loop-owned host staging mappings retained in a
bounded table (released by `loop_free`); closes transfer fd ownership on
io_uring submit or close synchronously on epoll. Kernel-unsupported rejection
(probe failure, `EIO`-style flag rejection CQE, diagnostic
`ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO`, or `ANIO_IO_URING_CQE_SKIP_DISABLE=1`)
degrades the submission to a normal non-skip SQE (reaped silently via the
reserved user_data `0xfffffffffffffffa`), increments `rejected`, and records
the errno instead of failing or leaking request slots; a late async
`EINVAL`/`ENOSYS`/`EOPNOTSUPP` CQE for a flagged request is resubmitted
without the flag. `tests/anio_uring_cqe_skip_smoke.py`
(`make uring-cqe-skip-test`) verifies positive NOP/write/close,
rejection/degradation, switch/argument/fd/buffer/deadline boundaries,
interpreter/native parity, epoll and `ANIO_IO_URING_DISABLE=1` fallback
parity, `/proc/self/fd` leak checks and native ASan/LSan cleanliness with
`URING_CQE_SKIP_PASS case=...` and `URING_CQE_SKIP_OK` markers.

### io_uring adaptive busy-poll window (Linux, additive)

These additive helpers configure a bounded **user-space** busy-poll window for
io_uring loops. Before a `poll` call that would block (`timeout_ms != 0` and a
positive computed wait), a loop with a nonzero window spins for at most the
effective window issuing non-blocking completion checks: on the raw ring
`io_uring_enter(GETEVENTS, min_complete=0)` followed by the mapped CQ
tail/head availability check; on the high-level ring non-blocking
`io_uring_submit(0, 0)` plus an `io_uring_peek` snapshot. A hit skips the
blocking wait and increments `hits`; a window that expires without a completion
records a `misses` and falls through to the normal blocking wait unchanged.
Window `0` or never configured keeps the exact existing behavior and never
increments `spins`. This is user-space adaptive polling only: it does not
enable, require or claim kernel `IORING_SETUP_SQPOLL` / `SO_BUSY_POLL`
privileges or kernel busy polling (bit `8` SQPOLL remains a separate opt-in
feature with its own probe/fallback), and no C/C++ engine code is involved.
Requested values above `uring_busy_poll_max_us()` (`1000` microseconds) are
clamped and the raw request is recorded; negative or > `u32` max values fail
with `EINVAL`. Invalid/freed/stale loops fail the setter with `EBADF` and read
`0` from every query; epoll/IOCP loops fail the setter with `ENOSYS`, read `0`
from every query and otherwise keep their existing semantics, including
explicit epoll fallback loops created with `ANIO_IO_URING_DISABLE=1`.

| Function | Description |
| --- | --- |
| `uring_busy_poll_max_us() -> u32` | Maximum effective busy-poll window (`1000` microseconds); larger requested values are clamped and recorded. |
| `uring_set_busy_poll(loop i64, spin_us i64) -> bool` | Configure the busy-poll window in microseconds. `0` disables; values above the max are clamped; negative or `> 4294967295` fail with `EINVAL`. Returns `false` with `EBADF` for invalid/freed/stale loops and `false` with `ENOSYS` for valid epoll/IOCP loops. |
| `uring_busy_poll_window(loop) -> u32` | Effective clamped window in microseconds; `0` when disabled, non-io_uring, or invalid/freed. |
| `uring_busy_poll_requested(loop) -> u32` | Last requested window in microseconds before clamping (the raw requested value, e.g. `5000000` when clamped to `1000`); `0` when never set, non-io_uring, or invalid/freed. |
| `uring_busy_poll_spins(loop) -> u64` | Number of busy-poll windows attempted at `poll` entry (one per qualifying `poll`; equals `hits + misses`); `0` when disabled, non-io_uring, or invalid/freed. |
| `uring_busy_poll_hits(loop) -> u64` | Busy-poll windows that observed a completion before expiry (the blocking wait was skipped). |
| `uring_busy_poll_misses(loop) -> u64` | Busy-poll windows that expired without a completion and fell through to the normal blocking wait. |

`tests/anio_uring_busypoll_smoke.py` (`make uring-busypoll-test`) covers
positive hit and timeout miss, window `0`/unset behavior, clamping and recorded
request value, invalid/freed loop and negative-window validation, epoll and
`ANIO_IO_URING_DISABLE=1` fallback loops, `anio.uring` facade forwarders, fd
leak and pending-request cleanup, interpreter/native parity and an
ASan/LSan native pass when available.

Batch submit/harvest (`make uring-batch-test`,
`tests/anio_uring_batch_smoke.py`): queued SQEs on both the high-level ring
and the raw opt ring are flushed by one `io_uring_enter` per ring, with
`uring_batch_enters`/`uring_batch_submitted`/`uring_batch_coalesced` recording
the enter attempts, accepted SQEs and coalesced SQEs
(`sum(max(0, accepted_per_enter - 1))`), and `uring_batch_rejected` recording bounded retryable
rejections (`EINTR`/`EBUSY`, partial/short submissions) and fatal errors.
Partial submissions retry the remaining queued SQEs, `EINTR`/`EBUSY` retry
without losing queued work, and a fatal rejection leaves SQEs queued for the
next flush. Multi-SQE `IOSQE_IO_LINK` write→shutdown→close chains are submitted
in the same batched enter (success and failure short-circuit cases), and a
single harvest call drains multiple CQEs. Single-SQE submission flow and
fd-leak invariants are unchanged; epoll and `ANIO_IO_URING_DISABLE=1` fallback
loops return `0` from `uring_flush`, record the fallback error/reason and keep
all batch/coalescing counters at `0` (never claiming coalesced enters).
Diagnostic switches `ANIO_IO_URING_BATCH_MAX_SUBMIT`,
`ANIO_IO_URING_BATCH_FORCE_ERRNO` and `ANIO_IO_URING_BATCH_FORCE_COUNT`
deterministically exercise partial-submission and retry paths.

### io_uring link chains and CQE_SKIP_SUCCESS (Linux, additive)

These additive helpers implement `IOSQE_IO_LINK` chains (write→shutdown→close)
and `IOSQE_CQE_SKIP_SUCCESS`. On io_uring loops (backend id `3`, standard or
opt-in) they submit raw SQEs through the internal raw ring (created lazily on
standard io_uring loops) and copy write payloads into a loop-owned host staging
mapping so interpreter and native pointer translation stay in parity. On epoll
loops (backend id `1`), including loops that fell back from a requested
io_uring provider, the same operations execute sequentially in submission order
and produce the same completion results/errors and chain status; the
standalone `submit_write_ex`/`submit_shutdown`/`submit_close_ex` helpers reject
manual `IOSQE_IO_LINK` on epoll with `-1`/`ENOSYS` (use
`submit_write_shutdown_close` for cross-backend chains). IOCP returns `-1` with
`ENOSYS`. Validation failures return `-1` with `EBADF` (invalid loop/fd),
`EINVAL` (buffer/len/how/skip mask/flags/deadline) or `EAGAIN` (request/chain
table exhaustion).

| Function | Description |
| --- | --- |
| `iosqe_io_link() -> u32` | `IOSQE_IO_LINK` flag value (`4`). |
| `iosqe_cqe_skip_success() -> u32` | `IOSQE_CQE_SKIP_SUCCESS` flag value (`64`). |
| `err_chain_cancelled() -> i64` | Stable completion error code (`125`) for linked ops cancelled after an earlier chain failure. |
| `uring_chain_state_pending/completed/failed() -> u32` | Chain state constants `1/2/3`. |
| `submit_write_ex(loop, fd, buf, len, offset, token, deadline_ms, sqe_flags u32) -> i64` | Submit `IORING_OP_WRITE` with explicit SQE flags (`IOSQE_IO_LINK` and/or `IOSQE_CQE_SKIP_SUCCESS`); `buf` bytes are staged into a loop-owned host mapping. On epoll executes the write synchronously (offset uses current position; manual `IOSQE_IO_LINK` returns `ENOSYS`). Returns op id or `-1`. |
| `submit_shutdown(loop, fd, how u32, token, deadline_ms, sqe_flags u32) -> i64` | Submit `IORING_OP_SHUTDOWN` (`how` 0/1/2) with explicit SQE flags; executes synchronously on epoll (`ENOSYS` for manual link). Returns op id or `-1`. |
| `submit_close_ex(loop, fd, token, deadline_ms, sqe_flags u32) -> i64` | Submit `IORING_OP_CLOSE` with explicit SQE flags; on success fd ownership transfers (io_uring) or the fd is closed immediately (epoll). Returns op id or `-1`. |
| `submit_write_shutdown_close(loop, fd, buf, len, offset, how u32, skip_mask u32, token, deadline_ms) -> i64` | Submit the linked three-op chain `write -> shutdown -> close` (`IOSQE_IO_LINK` on write/shutdown). `skip_mask` bits `1`/`2` add `IOSQE_CQE_SKIP_SUCCESS` to write/shutdown; bit `4` and higher are rejected with `EINVAL` so the terminal close always reports. If an op fails, follow-up ops are not executed and complete with `result -1, error err_chain_cancelled()` (`125`); the failing op reports its own errno. Returns chain id or `-1`. On epoll the ops run sequentially in order with the same completion and chain status semantics (the write uses the current descriptor position, and synchronous completions use the completion queue, not ready entries). |
| `uring_chain_state(loop, chain) -> u32` | Chain state: `0` unknown, `1` pending, `2` completed, `3` failed. |
| `uring_chain_error(loop, chain) -> i64` | First failure errno, or `0`. |
| `uring_chain_failed_index(loop, chain) -> i64` | Zero-based first failed op index, or `-1`. |
| `uring_chain_ops(loop, chain) -> u32` | Chain op count (`3`), `0` unknown. |
| `uring_chain_completed(loop, chain) -> u32` | Successfully completed chain ops. |
| `uring_chain_cancelled(loop, chain) -> u32` | Chain ops cancelled with `err_chain_cancelled()`. |
| `uring_chain_op_id(loop, chain, index u32) -> i64` | Op id for chain member `0..2`, or `0` out of range/unknown. |
| `uring_link_chains/completed/failed(loop) -> u64`, `uring_link_cancelled_ops(loop) -> u64` | Loop-wide chain and cancelled-op counters. |
| `uring_skip_success_submits(loop) -> u64`, `uring_skip_success_errors(loop) -> u64` | Operations submitted with `IOSQE_CQE_SKIP_SUCCESS` and failure completions reported for them. |
| `uring_link_feature_link()`, `uring_link_feature_skip_success() -> u32` | Capability bits `1`/`2`. |
| `io_uring_link_probe() -> i64` | Probe raw ring setup, `IORING_REGISTER_PROBE` shutdown opcode (`34`) support and a silent NOP `IOSQE_CQE_SKIP_SUCCESS` + timeout CQE check; `0` available or positive errno (`ENOSYS` disabled/unavailable, `EOPNOTSUPP` unsupported). |
| `io_uring_link_capabilities() -> u64` | Probe both link/skip features; returns mask `3` when available or `0`. |
| `io_uring_link_capability_error(feature u32) -> i64` | Probe one single-bit feature (`1` or `2`); `0` supported, `EINVAL` invalid feature, else positive probe errno. |

`IOSQE_CQE_SKIP_SUCCESS` suppresses successful completion reporting: a
successful skip-success op emits no completion record and no ready entry (only
failure CQEs are reported, including errors on cancelled linked ops). A
standalone successful skip-success op stays armed in op state `1` (success is
intentionally unobservable); skip-success members of a chain are silently
completed to state `2` once the next linked completion proves they succeeded.
`tests/anio_uring_link_smoke.py` (`make uring-link-test`) verifies positive
chains, failure short-circuit at op 0/1, no success CQE for skip-success,
boundary/negative validation, interpreter/native parity, explicit epoll
fallback and sanitizer cleanliness. The fire-and-forget opt-in slice above
(`make uring-cqe-skip-test`) additionally verifies the explicit switch,
recorded counters, kernel-unsupported degradation and zero op/request-slot
leaks with epoll/`ANIO_IO_URING_DISABLE=1` parity.

## IOCP overlapped operations (Windows)

These are additive helpers for the completion-based Windows backend; they
return `-1` on epoll. Each begins an `op_begin` operation (kinds 1 recv, 2 send,
3 accept, 4 connect), requires an IOCP-registered fd with the matching interest
bit and at most one live submission per fd, and rolls back cleanly on failure.

| Function | Description |
| --- | --- |
| `submit_recv(loop i64, fd i64, max_len u64, token u64, deadline_ms i64) -> i64` | Submit `WSARecv` (1..16 MiB). Success result is bytes received; data via `ready_data`. |
| `submit_send(loop i64, fd i64, data string, token u64, deadline_ms i64) -> i64` | Submit `WSASend` of non-empty `data` (runtime copies it); result is bytes transferred. |
| `submit_accept(loop i64, fd i64, token u64, deadline_ms i64) -> i64` | Submit `AcceptEx`; success result is the new AnLang fd (register it with `add_fd` to continue). |
| `submit_connect(loop i64, fd i64, ip string, port u32, token u64, deadline_ms i64) -> i64` | Submit `ConnectEx` from a caller-bound socket; success result is 0, failure emits `event_error`. |

## Operation model

| Function | Description |
| --- | --- |
| `op_begin(loop i64, kind u32, token u64, deadline_ms i64) -> i64` | Begin a pending operation with stable monotonic id; `deadline_ms == 0` means no deadline, `> 0` is relative milliseconds from now. Returns id > 0, or -1 on invalid/freed/stopped loop, negative/overflowing deadline, or exhaustion. |
| `op_finish(loop i64, op i64, result i64, err i64) -> bool` | Complete a pending op, store result/error and append one completion record. False if not pending/unknown, or completion queue is full (4096 fixed records). |
| `op_cancel(loop i64, op i64) -> bool` | Cancel a pending op without appending a completion. False if not pending/unknown. |
| `op_state(loop i64, op i64) -> u32` | 0 free/unknown, 1 pending, 2 completed, 3 cancelled. |
| `op_token(loop i64, op i64) -> u64` | Stored token, 0 when unknown/invalid. |
| `op_kind(loop i64, op i64) -> u32` | Stored kind, 0 when unknown/invalid. |
| `op_result(loop i64, op i64) -> i64` | Stored result, 0 when unknown/invalid. |
| `op_error(loop i64, op i64) -> i64` | Stored error, 0 when unknown/invalid. |
| `op_set_aux(loop i64, op i64, a0 u64, a1 u64, a2 u64, a3 u64) -> bool` | Store four u64 extension fields on a pending op; false if not pending/unknown. |
| `op_aux(loop i64, op i64, idx u64) -> u64` | Read extension field `idx` (0..3); 0 when unknown or out of range. |
| `op_pending_count(loop i64) -> u64` | Pending operation count. |
| `completion_count(loop i64) -> u64` | Queued completion record count (bounded by 4096). |
| `completion_op(loop i64, idx u64) -> i64` | Completion record op id at `idx`, 0 out of range/invalid. |
| `completion_token(loop i64, idx u64) -> u64` | Completion token at `idx`, 0 out of range/invalid. |
| `completion_kind(loop i64, idx u64) -> u32` | Completion kind at `idx`, 0 out of range/invalid. |
| `completion_result(loop i64, idx u64) -> i64` | Completion result at `idx`, 0 out of range/invalid. |
| `completion_error(loop i64, idx u64) -> i64` | Completion error at `idx`, 0 out of range/invalid. |
| `clear_completions(loop i64) -> u64` | Drop all queued completions and return the number cleared. |
| `err_timeout() -> i64` | Stable deadline-expiry completion error code (`110`). |

## Module `anio.tcp` (source `src/anio_tcp.anl`)

Raw non-blocking IPv4 TCP stream helpers. Sockets are plain `i64` file
descriptors returned to the caller; no fds are embedded in handles. The caller
owns each fd, registers it with the loop via `add_fd`, and closes it with
`close`. All functions have effects `io alloc`. Multiple listeners are created
on distinct ports (bind `port 0` for an ephemeral port); `SO_REUSEPORT`
same-port sharing is not exposed by `std.os` and is a documented gap.

| Function | Description |
| --- | --- |
| `socket_v4() -> i64` | Create a non-blocking IPv4 TCP stream socket. Returns fd or -1. |
| `listen_v4(ip string, port u32, backlog u32) -> i64` | Create, set `SO_REUSEADDR`, bind and listen. Returns fd, or -1 after closing on any failure. `port 0` picks an ephemeral port. |
| `local_port(fd i64) -> i64` | Local IPv4 port in host byte order, or -1 on error. |
| `accept(fd i64) -> i64` | Accept one non-blocking connection. Returns new fd or -1 (`last_errno()` is `EAGAIN` when none are queued). |
| `connect_start(fd i64, ip string, port u32) -> bool` | Start a non-blocking IPv4 connect. True when connected immediately or when the connect is in progress (`EINPROGRESS`); false otherwise. |
| `send(fd i64, data string) -> i64` | Send all bytes with `MSG_NOSIGNAL`. Returns bytes sent or -1. |
| `recv(fd i64, max_len u64) -> string` | Single receive up to `max_len` bytes. Returns empty string on EOF, `EAGAIN`, or error (errno preserved; check `last_errno()`). |
| `shutdown_write(fd i64) -> bool` | Half-close the write side. |
| `close(fd i64) -> unit` | Close the socket fd. |
| `last_errno() -> i64` | Current thread errno value after a socket helper call. |

## Module `anio.op_tcp` (source `src/anio_op_tcp.anl`)

Operation-submitting IPv4 TCP stream helpers built on the `anio` op model,
`add_fd`/`remove_fd`, `poll` readiness dispatch and `anio.tcp`. Each `submit_*`
returns a stable positive op id (or `-1` on invalid loop/deadline/exhaustion) and
completes through the loop completion queue with `result`/`error`; the fd is
registered with the op id as its epoll token and unregistered on
completion/cancel/expiry. Caller owns the fds. See [OP_TCP.md](OP_TCP.md).
All functions have effects `io alloc`, except the pure kind accessors.

| Function | Description |
| --- | --- |
| `submit_connect(loop i64, fd i64, ip string, port u32, token u64, deadline_ms i64) -> i64` | Start non-blocking connect; completion result 0/error 0 or result -1/error errno. |
| `submit_accept(loop i64, listener_fd i64, token u64, deadline_ms i64) -> i64` | Accept one connection; completion result = accepted fd or -1 with errno. |
| `submit_recv(loop i64, fd i64, max_len u64, token u64, deadline_ms i64) -> i64` | Single receive up to `min(max_len, 16 MiB)`; result = bytes received (0 EOF) or -1 with errno; bytes via `op_data`. |
| `submit_send(loop i64, fd i64, data string, token u64, deadline_ms i64) -> i64` | Copy and send all bytes; result = bytes sent (partial progress keeps the op pending until complete, or bytes sent so far on error) and error 0/errno. |
| `op_data(loop i64, op i64) -> string` | Copy of received bytes for a completed recv op; empty for unknown/cancelled/timed-out/error ops. |
| `kind_connect() -> u32` | Kind `4097`. |
| `kind_accept() -> u32` | Kind `4098`. |
| `kind_recv() -> u32` | Kind `4099`. |
| `kind_send() -> u32` | Kind `4100`. |

## Module `anio.file` (source `src/anio_file.anl`)

Asynchronous file operations on the `anio` op model. A pool bound to one loop
runs blocking file work on bounded `std.thread` workers coordinated by
`std.sync` mutexes and a `bytes`-backed job table; worker threads finish by
signaling `loop_wake(loop)`. Each `submit_*` returns a stable positive op id
from `op_begin` (kinds `8193..8199`) and completes through the loop completion
queue when `harvest(loop, pool)` or `poll(loop, pool, timeout_ms)` transfers the
finished job with `op_finish`. The loop thread must call these functions; worker
threads never mutate loop state. `poll(loop, pool, timeout_ms)` runs
`anio.poll(loop, timeout_ms)` and then harvests; callers can also drive
`anio.poll` directly and call `harvest` after each iteration.

Pool/worker functions have effects `io alloc task` (pool, submit, harvest, poll,
cancel, free/shutdown); accessors `pool_valid`/`pool_loop`/`pool_active_workers`/
`pool_live_jobs` have `alloc task`; the constant accessors `max_bytes` and
`kind_*` are pure `(effects)`; `op_data` has `io alloc`.

| Function | Description |
| --- | --- |
| `pool_new(loop i64, max_workers u32, queue_cap u32) -> i64` | Create a worker pool bound to a live loop. `max_workers 0` defaults to 2 (1..16); `queue_cap 0` defaults to 64 (1..1024). Returns a positive atomic-backed pool handle or `0` on invalid/freed loop, out-of-range parameters or allocation failure (`loop_backend == 0`). Submissions on a stopped loop return `-1` via `op_begin`. |
| `pool_valid(pool i64) -> bool` | True while `pool` is a live pool handle. |
| `pool_loop(pool i64) -> i64` | Loop bound to `pool`, or `0` for invalid/freed pools. |
| `pool_shutdown(pool i64) -> bool` | Stop accepting submissions, mark queued jobs to finish on the next harvest with `ECANCELED` (error `125`), let running jobs finish, and join all workers. Idempotent; `false` for invalid/freed pools. Harvest afterwards to complete the loop ops. |
| `pool_free(pool i64) -> bool` | Shut down the pool, release worker threads, job payloads and any unharvested read result buffers, and free pool state/mutex/atomic handle. Stale handles are rejected afterwards. `false` for invalid/freed pools. |
| `pool_poll(pool i64) -> bool` | Non-blocking pump: reap finished workers and start queued jobs; `true` while the pool handle is valid. |
| `pool_active_workers(pool i64) -> u64` | Live worker thread count (`0` for invalid/freed pools). |
| `pool_live_jobs(pool i64) -> u64` | Queued/running/unharvested job count (`0` for invalid/freed pools). |
| `submit_open(loop, pool, path string, mode string, token u64, deadline_ms) -> i64` | Async open with mode `r`/`rb`, `w`/`wb` (create/truncate) or `a`/`ab` (create/append). Completion result = fd (`>0`) or `-1`, error `0` or errno. |
| `submit_read(loop, pool, fd i64, buf i64, buf_off u64, max_len u64, token u64, deadline_ms) -> i64` | Async read from `fd` into caller-owned `bytes` handle `buf[buf_off..buf_off+max_len)` (logical length unchanged); loops chunks up to `max_len` or EOF. Completion result = bytes read (`0` EOF) or `-1`, error `0` or errno (`EINVAL` for invalid handle/range before submission, `EBADF` for bad fd from worker). |
| `submit_read_at(loop, pool, fd i64, buf i64, buf_off u64, max_len u64, offset u64, token u64, deadline_ms) -> i64` | Async positional read from `fd` at byte `offset` (worker pool via `pread`, never changes the fd offset) into caller-owned `bytes` `buf[buf_off..buf_off+max_len)`; loops 1 MiB chunks up to `max_len` or EOF. Completion result = bytes read (`0` EOF) or `-1`, error `0` or errno (`EINVAL` invalid buffer/range or offset/range overflow before submission, `EBADF` bad fd, `EINVAL` copy range failure). |
| `submit_write(loop, pool, fd i64, data string, token u64, deadline_ms) -> i64` | Async write of all copied `data` to `fd`. Completion result = bytes written (data length) or `-1`, error `0` or errno (`EBADF` for bad fd, `EFBIG` above 64 MiB). |
| `submit_write_at(loop, pool, fd i64, data string, offset u64, token u64, deadline_ms) -> i64` | Async positional write of all copied `data` to `fd` at byte `offset` (worker pool via `pwrite`, never changes the fd offset). Completion result = bytes written (data length) or `-1`, error `0` or errno (`EBADF` bad fd, `EFBIG` above 64 MiB, `EINVAL` offset/range overflow). |
| `submit_stat(loop, pool, path string, token u64, deadline_ms) -> i64` | Async stat of `path` (io_uring STATX when available or worker-pool fallback); completion result = size (`>=0`) or `-1`, error `0` or errno; mode/mtime/kind via `op_stat_mode`/`op_stat_mtime`/`op_stat_kind`. |
| `submit_close(loop, pool, fd i64, token u64, deadline_ms) -> i64` | Async close of `fd`. Completion result = `0` or `-1`, error `0` or errno (`EBADF`). |
| `submit_read_file(loop, pool, path string, token u64, deadline_ms) -> i64` | Async whole-file read (chunked 1 MiB, binary-safe, at most `max_bytes()` = 64 MiB). Completion result = owned `bytes` handle (`>0`; read length via `bytes.len`, free with `bytes.free` after inspection) or `-1`, error `0` or errno (`ENOENT`/`EACCES`/`EISDIR`/`EFBIG`/...). |
| `submit_write_file(loop, pool, path string, data string, token u64, deadline_ms) -> i64` | Async create/truncate write of all `data` to `path` (at most 64 MiB). Completion result = bytes written or `-1`, error `0` or errno. |
| `submit_append_file(loop, pool, path string, data string, token u64, deadline_ms) -> i64` | Async create/append write of all `data` to `path` (at most 64 MiB). Completion result = bytes written or `-1`, error `0` or errno. |
| `submit_append(...)` | Alias of `submit_append_file`. |
| `cancel(loop, pool, op i64) -> bool` | Cancel a pending file op: `op_cancel(loop, op)` (no completion appended) and remove/discard the pool job (queued payload freed, running job result discarded on finish, finished job result freed). `true` if the op was pending; `false` otherwise. Direct `anio.op_cancel` is also honored: harvest discards and frees the late worker result. |
| `harvest(loop, pool) -> u64` | Move finished worker jobs into the loop completion queue (`op_finish`) and return the number delivered. Cancelled/timed-out results are freed and dropped; a full 4096-record completion queue defers delivery to the next harvest. |
| `poll(loop, pool, timeout_ms i64) -> i64` | Run `anio.poll(loop, timeout_ms)` then harvest finished file jobs; returns the `anio.poll` ready-event count (`-1` on syscall error). Deadline expiry and op ids/tokens are handled by the underlying loop poll. |
| `op_data(loop, op i64) -> string` | Copy of the result bytes of a completed `submit_read_file` op (owned string); empty for other/pending/error/cancelled/unknown ops. Does not free the result handle; free the `op_result` handle with `bytes.free` once. |
| `op_stat_mode(loop, op i64) -> i64` / `op_stat_mtime(loop, op i64) -> i64` / `op_stat_kind(loop, op i64) -> u64` | Stat metadata for a completed successful `submit_stat` op (`mode & 07777`, realtime seconds, kind `1` regular/`2` dir/`3` symlink/`4` other); `-1`/`0` otherwise. |
| `max_bytes() -> u64` | Maximum bytes for one whole-file read/write/append operation (`67108864`, 64 MiB). |
| `kind_open/kind_read/kind_write/kind_append/kind_close/kind_read_file/kind_write_file() -> u32` | Operation kind constants `8193..8199`. |
| `kind_stat() -> u32` | Operation kind `8200` (`submit_stat`). |
| `kind_read_at() -> u32` | Operation kind `8201` (`submit_read_at`). |
| `kind_write_at() -> u32` | Operation kind `8202` (`submit_write_at`). |

Semantics and limits: validation errors (empty/NUL path `EINVAL`, path > 4096
`ENAMETOOLONG`, invalid mode `EINVAL`, oversized data `EFBIG`, invalid read
buffer/range `EINVAL`) complete the returned op immediately with result `-1`
and the associated error; submission refusals (invalid/freed pool, loop
mismatch/stopped loop, invalid deadline, pool shutdown, bounded queue/job table
full) return `-1` without creating a live op. Successful completions store the
result in the loop op record and completion queue; failures store result `-1`
and the positive POSIX errno (`ENOENT=2`, `EACCES=13`, `EISDIR=21`, `EINVAL=22`,
`EFBIG=27`, `EBADF=9`, `ENAMETOOLONG=36`; queued jobs cancelled by
`pool_shutdown` complete with `ECANCELED=125`). Deadline expiry is reported by
`anio.poll` as result `0`, error `err_timeout()` (`110`); a late worker result
is discarded and freed at harvest. `pool_shutdown`/`pool_free` do not touch
loop ops; harvest/drain completions before freeing a loop. `pool_free` releases
remaining unharvested result handles. The pool is single-loop; cross-loop
submission/harvest is rejected. `std.thread.spawn` in the AnLangCode
interpreter executes workers synchronously at this snapshot (so blocking file
calls in workers block interpreter runs); native builds run true worker
threads. On io_uring loops the `open`/`read`/`write`/`close`/`stat` submissions
route through the raw opt ring (kinds `25..29`); `read`/`write` bind the fd to
the loop's default 64-slot `IORING_REGISTER_FILES` table (reusing a slot per
fd and submitting `IOSQE_FIXED_FILE`), successful `close` releases that fd's
slots before the completion is delivered, and unsupported registration/slot
full/slot-update failure fall back that operation to the worker pool with
recorded `uring_file_fallback_*` reason `7`/`8`/`9`. Positional
`submit_read_at`/`submit_write_at` operations always run on the portable
worker pool using `std.os.pread`/`pwrite` (no fd-offset mutation, no raw
io_uring SQE route in this slice). `submit_stat` uses `IORING_OP_STATX` on
io_uring loops or the worker-pool `stat` fallback; rename/unlink/mkdir and
directory listing are not implemented yet.

## Module `anio.worker` (source `src/anio_worker.anl`)

Helpers for driving one loop per `std.thread` worker. Each worker thread owns
and mutates its own loop; other threads interact only through `loop_post`,
`loop_post_cancel`, `loop_post_stop` or `loop_wake`/`loop_stop`/`loop_shutdown`.
Worker entry points are static `(fnref NAME)` functions with a single `u64`
context argument passed to `std.thread.spawn_io_alloc`. All functions have
effects `io alloc` except where noted.

| Function | Description |
| --- | --- |
| `run_until_stopped(loop i64, timeout_ms i64) -> i64` | Run `poll` (each call waits up to `timeout_ms`) until `loop_stopped` is true; returns `0` when stopped, or `-1` on invalid/freed loop or poll error. |
| `poll_bounded(loop i64, max_polls u64, timeout_ms i64) -> i64` | Run at most `max_polls` `poll` iterations, stopping early if the loop is stopped or poll fails; returns the summed ready-event count, or `-1` on invalid/freed loop or poll error. |
| `shutdown(loop i64) -> u64` | Call `loop_shutdown` on the loop thread: cancel pending ops, clear pending timers, set stopped and wake; returns cancelled op count. |

## Module `anio.udp` (source `src/anio_udp.anl`)

Raw non-blocking IPv4 UDP datagram helpers for connected and unconnected
sockets. Sockets are plain `i64` file descriptors returned to the caller; no
fds are embedded in handles. The caller owns each fd, registers it with the
loop via `add_fd`, and closes it with `close`. All functions have effects
`io alloc`.

| Function | Description |
| --- | --- |
| `socket_v4() -> i64` | Create a non-blocking IPv4 UDP datagram socket. Returns fd or -1. |
| `bind_v4(fd i64, ip string, port u32) -> bool` | Bind UDP socket `fd` to the IPv4 address and port. True on success. |
| `local_port(fd i64) -> i64` | Local IPv4 port in host byte order, or -1 on error. |
| `connect_peer(fd i64, ip string, port u32) -> bool` | Connect UDP socket `fd` to a peer IPv4 address and port. True when `connect` returns 0. |
| `send(fd i64, data string) -> i64` | Send all bytes on a connected datagram socket with `MSG_NOSIGNAL`. Returns bytes sent or -1. |
| `recv(fd i64, max_len u64) -> string` | Single datagram receive up to `max_len` bytes. Returns empty string on `EAGAIN`, error, or a zero-length datagram (errno preserved; check `last_errno()`). |
| `sendto(fd i64, data string, ip string, port u32) -> i64` | Non-blocking unconnected `sendto(2)` to per-datagram `ip:port` with `MSG_DONTWAIT` (no `connect_peer` required; an unbound socket auto-binds). Returns bytes sent or -1 with `last_errno()` preserved (`EBADF` invalid/closed fd, `EINVAL` invalid IP or port outside `0..65535`, `EAGAIN` when the socket cannot accept the datagram). |
| `recvfrom(fd i64, max_len u64) -> string` | Single non-blocking unconnected `recvfrom(2)` up to `max_len` bytes with `MSG_DONTWAIT`; records the successful source IPv4/port for `recvfrom_peer_ip()`/`recvfrom_peer_port()`. Returns the datagram (empty for a zero-length datagram) or empty string on `EAGAIN`/error with `last_errno()` preserved (`EBADF` invalid/closed fd). |
| `recvfrom_peer_ip() -> string` | Dotted-quad IPv4 source of the most recent successful `recvfrom` on this thread, or `""` when none has succeeded. |
| `recvfrom_peer_port() -> i64` | Host byte order source port of the most recent successful `recvfrom` on this thread, or `-1` when none has succeeded. |
| `set_membership_v4(fd i64, group string, iface_addr string, join bool) -> bool` | Join (`join=true`) or leave (`join=false`) an IPv4 multicast group on a bound UDP socket via `IPPROTO_IP` `IP_ADD_MEMBERSHIP`/`IP_DROP_MEMBERSHIP` (`std.os.setsockopt_ip_mreq`). Validates fd (`false`/`EBADF` invalid/closed), group as a `224.0.0.0/4` IPv4 address (`false`/`EINVAL`), interface IPv4 (`false`/`EINVAL`) and bound state (`false`/`EINVAL`) before the syscall, so failed validation does not change socket state; returns `true` on success, `false` with `last_errno()` preserved on kernel rejection (duplicate join `EADDRINUSE`, leave non-member `EADDRNOTAVAIL`, interface errors, `ENOSYS` on non-Linux). |
| `join_membership_v4(fd i64, group string, iface_addr string) -> bool` | `set_membership_v4(fd, group, iface_addr, true)`; same validation and kernel errno rules. |
| `leave_membership_v4(fd i64, group string, iface_addr string) -> bool` | `set_membership_v4(fd, group, iface_addr, false)`; same validation and kernel errno rules. |
| `set_multicast_ttl(fd i64, ttl u32) -> bool` | Set outgoing IPv4 multicast TTL via `IPPROTO_IP` `IP_MULTICAST_TTL` (`std.os.setsockopt_ip_u8`). Validates fd (`EBADF`), `ttl <= 255` (`EINVAL`) and bound state (`EINVAL`) before the syscall; `true` on success, `false` with `last_errno()` preserved (failed validation leaves state unchanged). |
| `set_multicast_loop(fd i64, enabled bool) -> bool` | Enable/disable IPv4 multicast loopback via `IPPROTO_IP` `IP_MULTICAST_LOOP` (`std.os.setsockopt_ip_u8`). Validates fd (`EBADF`) and bound state (`EINVAL`) before the syscall; `true` on success, `false` with `last_errno()` preserved. |
| `get_multicast_ttl(fd i64) -> i64` | Read back outgoing IPv4 multicast TTL via `IPPROTO_IP` `IP_MULTICAST_TTL` (`std.os.getsockopt_ip_u8`) as `0..255`, or `-1` with `last_errno()` preserved (`EBADF` invalid/closed fd, `EINVAL` unbound socket, `ENOSYS` on non-Linux). |
| `get_multicast_loop(fd i64) -> i64` | Read back IPv4 multicast loopback state via `IPPROTO_IP` `IP_MULTICAST_LOOP` (`std.os.getsockopt_ip_u8`) as `0` disabled or `1` enabled (Linux normalizes nonzero values to `1`), or `-1` with `last_errno()` preserved (`EBADF` invalid/closed fd, `EINVAL` unbound socket, `ENOSYS` on non-Linux). |
| `last_errno() -> i64` | Current thread errno value after a socket helper call. |
| `set_reuseaddr(fd i64) -> bool` | Set `SO_REUSEADDR` on the socket fd. |
| `close(fd i64) -> unit` | Close the socket fd. |
| `listen_new_v4(ip string, port u32) -> i64` | Create and bind an IPv4 UDP socket. Returns fd, or -1 after closing on failure. `port 0` picks an ephemeral port. |

Unconnected semantics: after `socket_v4()` (and optionally `bind_v4()` for a
fixed or ephemeral local port), `sendto`/`recvfrom` carry the destination and
source address per datagram without connecting. EAGAIN leaves `last_errno()`
as `EAGAIN` and the caller waits on loop `add_fd`/`poll` readiness; source
address/port accessors start at `""`/`-1` and update only on successful
receives. Multicast: `set_membership_v4`/`join_membership_v4`/
`leave_membership_v4` and `set_multicast_ttl`/`set_multicast_loop` require a
bound socket and delegate to AnLangCode `std.os.setsockopt_ip_mreq` /
`setsockopt_ip_u8` with the `ip_add_membership`, `ip_drop_membership`,
`ip_multicast_ttl` and `ip_multicast_loop` constants; `get_multicast_ttl` and
`get_multicast_loop` read the one-byte options back through
`std.os.getsockopt_ip_u8`. Invalid fd (`EBADF`), invalid/non-multicast group
or interface address, out-of-range TTL and unbound sockets (`EINVAL`) fail
before any syscall and leave socket state unchanged; kernel errors (duplicate
join `EADDRINUSE`, drop non-member `EADDRNOTAVAIL`, bad interface) are
preserved in `last_errno()`.

`make udp-unconnected-test` (`tests/anio_udp_unconnected_smoke.py`) covers
connected regression, unconnected sendto/recvfrom plus source reporting,
multicast join/leave and loopback delivery, invalid/closed fds,
unbound/invalid addresses, fd leaks, interpreter/native line-by-line parity
and ASan/LSan; raw markers are `UDP_UNCONN_PASS case=...` and `UDP_UNCONN_OK`.
`make udp-multicast-test` (`tests/anio_udp_multicast_smoke.py`) covers real
IPv4 multicast join/leave, TTL/loopback readback, local loopback group
send/receive (including loopback-disabled suppression), duplicate
join/leave, invalid group/interface/port/unbound/fd negatives, fd leaks,
interpreter/native parity and ASan/LSan with raw markers
`UDP_MULTICAST_PASS case=join_leave`,
`UDP_MULTICAST_PASS case=loopback_send_recv`,
`UDP_MULTICAST_PASS case=ttl_loop_readback` and `UDP_MULTICAST_OK`.

## Module `anio.dns` (source `src/anio_dns.anl`)

DNS wire codec with EDNS(0) OPT requests and response OPT/extended-rcode
parsing, resolver configuration (explicit IPv4 nameserver or resolv.conf
text/file with multiple nameservers, retry/rotation options, EDNS payload and
TCP-fallback toggles), bounded TTL/LRU cache with optional negative caching,
connected-UDP async queries driven by the anio op model, and DNS-over-TCP
retry for truncated (TC=1) responses via `anio.dns_tcp`. Wire/cache/resolver/
result functions have effects `io alloc` or `alloc` (constants are pure);
socket and loop functions declare `io alloc`. Malformed or oversized packets
parse to `0`; result handles are opaque `i64` `bytes` handles freed with
`result_free`.

Wire constants (pure `(effects)`): `qtype_a() = 1`, `qtype_aaaa() = 28`,
`qtype_cname() = 5`, `qclass_in() = 1`; `rcode_noerror/formerr/servfail/
nxdomain/notimp/refused() = 0..5`; `kind_query() = 4101`;
`max_udp_packet() = 65535`; `resolver_max_nameservers() = 8`,
`resolver_default_attempts() = 2`, `resolver_max_attempts() = 8`,
`resolver_max_timeout_ms() = 600000`; `cache_max_negative_ttl() = 86400`,
`cache_entry_positive() = 1`, `cache_entry_negative() = 2`;
`edns_default_payload() = 1232`, `edns_min_payload() = 512`,
`edns_max_payload() = 65535`; `tcp_max_response() = 65535`;
`tcp_err_timeout() = 110`, `tcp_err_protocol() = 100101`,
`tcp_err_closed() = 100102`, `tcp_err_too_large() = 100103`.

| Function | Description |
| --- | --- |
| `build_query(id u16, host string, qtype u16) -> string` | Build a recursive DNS query without EDNS(0) (header RD=1, encoded name, qtype, IN class). Returns `""` for invalid host/label (>63, empty label, over-length) or unsupported qtype (only A/AAAA/CNAME). |
| `build_query_edns(id u16, host string, qtype u16, payload_size u16) -> string` | Build the same recursive query plus an EDNS(0) OPT pseudo-RR (ARCOUNT=1, root owner, type 41, CLASS=`payload_size`, TTL 0, RDLENGTH 0). Returns `""` for invalid host/qtype or payload outside `edns_min_payload()..edns_max_payload()` (512..65535). |
| `parse_response(packet string) -> i64` | Parse a response into a result handle, or `0` on malformed input. Rejects packets larger than 65535 bytes, short headers, QR=0, question count >16, answer/authority/additional counts >512, truncated or out-of-bounds sections, invalid labels, compression pointers below offset 12 or pointing at themselves/loops, A/AAAA length mismatch and CNAME rdata that does not consume its rdlength exactly. Supports compression pointers in owner names and CNAME rdata, TTLs, TC flag, rcode and additional-section EDNS(0) OPT records (payload size, version, extended-rcode high byte, flags/DO); combined 12-bit rcode is exposed through `result_rcode`/`result_extended_rcode`. |
| `result_valid/result_free(h i64)` | Check/free a result handle. |
| `result_id/result_flags(h i64) -> u64` | Transaction id and raw flags (`0` for invalid handle). |
| `result_rcode(h i64) -> u64` | Response rcode combined with the EDNS(0) OPT extended-rcode high byte (`(ext << 4) | low4`) when present; `0` for invalid handle. |
| `result_extended_rcode(h i64) -> u64` | Combined 12-bit rcode (same as `result_rcode`). |
| `result_edns_present(h i64) -> bool` | True when the response carried an EDNS(0) OPT record in the additional section. |
| `result_edns_payload/result_edns_version/result_edns_ext_rcode/result_edns_flags(h i64) -> u64` | OPT CLASS (UDP payload size), TTL version byte, TTL extended-rcode high byte and TTL flags (low 16 bits); `0` when absent/invalid. |
| `result_edns_do(h i64) -> bool` | DNSSEC OK (DO, bit `0x8000` of OPT flags) flag; `false` absent/invalid. |
| `result_truncated(h i64) -> bool` | TC flag. |
| `result_question_count/result_question_type/result_question_class(h) -> u64` | Question section metadata. |
| `result_question_name(h) -> string` | Decoded first question name (empty when none/invalid). |
| `result_answer_count(h) -> u64` | Parsed answer records. |
| `result_answer_owner/type/class/ttl(h, idx) -> string/u64` | Answer record fields; out-of-range returns `""`/`0`. |
| `result_answer_rdata(h, idx) -> string` | Raw 4/16 bytes for A/AAAA, decoded target name for CNAME, raw rdata bytes otherwise. |
| `result_answer_ipv4/ipv6(h, idx) -> string` | Formatted dotted-decimal / RFC 5952 IPv6 for matching A/AAAA records; empty otherwise. |
| `result_answer_cname(h, idx) -> string` | Decoded CNAME target or empty. |
| `result_min_ttl(h) -> u64` | Minimum TTL across answers; `0` when none. |
| `resolver_new(ip string, port u32) -> i64` | Create a resolver config with one dotted-quad IPv4 nameserver and port `0..65535`; `0` on invalid input. Defaults: attempts `2`, per-attempt timeout `0` (caller timeout), rotation off, EDNS(0) enabled with payload `1232`, TCP fallback for truncated replies enabled. Also `resolver_ip`, `resolver_port`, `resolver_free`. |
| `resolver_nameserver_count(h) -> u64` / `resolver_nameserver_ip(h, idx) -> string` / `resolver_nameserver_port(h, idx) -> u32` | Nameserver list introspection (`0`/`""`/`0` for invalid handle or index). `resolver_ip`/`resolver_port` return entry 0. |
| `resolver_add_nameserver(h, ip string, port u32) -> bool` | Append a valid IPv4 nameserver; rejects invalid input, duplicates `(ip, port)`, full list (>8) and invalid handles. |
| `resolver_set_attempts(h, attempts u64) -> bool` / `resolver_attempts(h) -> u64` | Set/read attempt rounds over the nameserver list (`1..8`; default `2`; `0` for invalid handle). |
| `resolver_set_timeout_ms(h, timeout_ms i64) -> bool` / `resolver_timeout_ms(h) -> i64` | Set/read per-attempt timeout (`0` = use caller `timeout_ms`, max `600000`); rejects negative/too-large values. |
| `resolver_set_rotate(h, enabled bool) -> bool` / `resolver_rotate(h) -> bool` | Enable/read rotating the starting nameserver per `resolve_with` call. |
| `resolver_edns_enabled(h) -> bool` / `resolver_set_edns(h, enabled bool) -> bool` | Read/enable EDNS(0) OPT records appended to resolver queries (default true; invalid handle returns `false`). |
| `resolver_edns_payload(h) -> u16` / `resolver_set_edns_payload(h, payload u16) -> bool` | Read/set the advertised EDNS(0) UDP payload size (`512..65535`, default `1232`); rejects invalid handle/out-of-range without changing the stored value. |
| `resolver_tcp_fallback(h) -> bool` / `resolver_set_tcp_fallback(h, enabled bool) -> bool` | Read/enable DNS-over-TCP retry when a UDP reply has TC=1 (default true; when disabled the truncated UDP reply is returned to the caller). |
| `resolver_parse_text(text string) -> i64` | Parse resolv.conf text: collects all valid IPv4 `nameserver` entries (port 53, up to 8, duplicates ignored) and `options` tokens `attempts:1..8`, `timeout:1..600` (seconds, stored as ms) and `rotate`; ignores comments (`#`/`;`) and unknown tokens; `0` when no valid nameserver. |
| `resolver_load(path string) -> i64` | Read a resolv.conf file (max 64 KiB) and parse it; `0` when unreadable or no valid nameserver. |
| `resolver_load_default() -> i64` | Load `/etc/resolv.conf`; optional convenience. |
| `cache_new(capacity u64) -> i64` | Create a bounded TTL cache (capacity 1..64 entries); `0` on failure. |
| `cache_set_negative_ttl(h, ttl_s u64) -> bool` / `cache_negative_ttl(h) -> u64` | Configure/read negative-cache TTL in seconds (`0` disables, max `86400`); `false`/`0` on invalid handle or out-of-range TTL. |
| `cache_put(cache, host, qtype u16, response string, ttl_s u64, now_ns u64) -> bool` | Store a raw positive response with expiry `now_ns + ttl_s*1e9`; normalizes host (ASCII lowercase, trailing-dot stripped), updates an existing entry, otherwise reuses an expired slot, then a free slot, then evicts the least-recently-used entry. Rejects empty host/response, host >256 bytes or response >2048 bytes. |
| `cache_put_negative(cache, host, qtype u16, response string, ttl_s u64, now_ns u64) -> bool` | Store a raw negative response when negative caching is enabled; effective TTL is `ttl_s` capped by `cache_negative_ttl`, or the configured TTL when `ttl_s == 0`; `false` when disabled or invalid. |
| `cache_get(cache, host, qtype u16, now_ns u64) -> string` | Return a cached response if live at `now_ns` (touches LRU, drops expired entry), else `""`. |
| `cache_entry_kind(cache, host, qtype u16, now_ns u64) -> u64` | Live entry kind at `now_ns`: `0` miss/expired, `cache_entry_positive()` or `cache_entry_negative()`. |
| `cache_purge_expired(cache, now_ns u64) -> u64` | Drop all entries expired at `now_ns` and return the number removed. |
| `cache_live_count(cache, now_ns u64) -> u64` | Number of entries live at `now_ns` (positive and negative). |
| `cache_ttl(cache, host, qtype u16, now_ns u64) -> i64` | Remaining whole seconds, or `-1` on miss/expiry. |
| `cache_remove(cache, host, qtype u16) -> bool` | Remove one entry. |
| `cache_count/cache_capacity(cache) -> u64`, `cache_clear(cache)`, `cache_free(cache)` | Bounds/introspection/management. |
| `submit_query(loop, resolver_ip, resolver_port, host, qtype u16, token u64, timeout_ms i64) -> i64` | Submit an async query without EDNS(0): `op_begin(kind_query, token, timeout_ms)`, build packet with transaction id = low 16 bits of op id, create/connect a non-blocking UDP socket, send the query, register read readiness with token = op id and action code 5 (`aux0=fd`, `aux1` owned 65535-byte receive buffer, `aux2=query id`, `aux3=5`). Returns positive op id, or `-1` on invalid loop/deadline/host/exhaustion. Loop completion closes the owned socket and frees the buffer on completion, deadline expiry or cancellation. |
| `submit_query_edns(loop, resolver_ip, resolver_port, host, qtype u16, token u64, timeout_ms i64, payload_size u16) -> i64` | Same as `submit_query` but appends an EDNS(0) OPT record with `payload_size` (`512..65535`); `-1` on invalid payload/host/setup failure. |
| `submit_query_with(loop, resolver i64, host, qtype u16, token u64, timeout_ms i64) -> i64` | Same using nameserver 0 of a resolver config handle, applying its EDNS(0) enabled/payload settings; `-1` for invalid resolver. |
| `submit_query_with_index(loop, resolver i64, idx u64, host, qtype u16, token u64, timeout_ms i64) -> i64` | Same using nameserver `idx` of a resolver config handle, applying its EDNS(0) settings; `-1` for invalid resolver or out-of-range index. |
| `op_response(loop, op i64) -> string` | Raw DNS response bytes for a completed successful query op; `""` otherwise. |
| `take_result(loop, op i64) -> i64` | Parse and validate the completed response (transaction id must equal the query id) and return a result handle; `0` on pending/timeout/cancel/socket error/malformed packet/id mismatch. |
| `resolve(loop, resolver_ip, resolver_port, host, qtype u16, timeout_ms i64) -> i64` | Convenience helper: submit with token 0 using the default EDNS(0) payload `1232` and DNS-over-TCP retry on TC=1, poll until terminal state, return parsed result (`0` on error/bad reply; `last_errno()` reports mapped failures); completion record remains queued. |
| `resolve_with(loop, resolver, host, qtype u16, timeout_ms i64) -> i64` | Query using a resolver config: applies its EDNS(0) and TCP-fallback settings, tries up to `resolver.attempts` rounds over all configured nameservers (starting at the first entry or the rotated start), using the configured per-attempt timeout or `timeout_ms`; accepts NOERROR/NXDOMAIN replies and retries timeout, transport, malformed/SERVFAIL and other rcodes; returns a parsed result handle (last reply if all attempts fail) or `0` with `last_errno()` reporting the mapped failure. |
| `query_tcp(loop, ip string, port u32, query_packet string, timeout_ms i64) -> string` | Forwarder to `anio.dns_tcp.query_tcp`: one DNS-over-TCP exchange on the loop with 2-byte length prefix, connect/send/recv deadlines, 65535 response cap and connection close; returns the raw response body (without prefix) or `""` with `last_errno()` set. |
| `tcp_error_name(code i64) -> string` | Stable name for a mapped DNS-over-TCP failure code (`success`, `timeout`, `connection_refused`, `tcp_protocol`, `tcp_peer_closed`, `tcp_response_too_large`, ...). |
| `resolve_follow(loop, resolver, host, qtype u16, timeout_ms i64, max_hops u64) -> i64` | Resolve A/AAAA and follow CNAME answer chains up to `max_hops` (`0` = default 8; values >16 return `0`); returns the final result handle, a non-NOERROR result, or `0` on loop/self-target/hop-limit/error. |
| `resolve_with_cache(loop, resolver, cache, host, qtype u16, timeout_ms i64, now_ns u64) -> i64` | Resolve using nameserver fallback and a bounded cache: returns a live cached result when present (removing unparseable entries), otherwise performs a query. Non-truncated NOERROR answers with answers are cached with `result_min_ttl`; NOERROR NODATA and NXDOMAIN are cached with `cache_negative_ttl` when enabled; `now_ns` drives expiry. |
| `last_errno() -> i64` | Last socket helper errno. |

Async query semantics: deadlines use the anio op deadline (`timeout_ms == 0`
means no deadline); expiry produces completion `result 0, error err_timeout()`
(110) and frees the owned socket/buffer. `op_cancel(loop, op)` transitions
pending to cancelled (state 3), closes the owned socket, frees the buffer and
appends no completion. `op_aux(loop, op, 0)` reports the owned fd while pending
and `0` after completion/expiry/cancellation. Parsed responses with nonzero
rcode or TC set still return a result handle so callers can inspect
`result_rcode`/`result_extended_rcode`/`result_truncated`/EDNS accessors;
malformed packets and mismatched ids return `0` from `take_result`.
`resolve_with`/`resolve_follow`/`resolve_with_cache` issue each retry/fallback
as a separate kind-4101 op, so completion records remain queued for the caller
to drain. When a UDP reply has TC=1 and TCP fallback is enabled, the same
nameserver is queried again over TCP with the same transaction id and the
configured EDNS(0) setting; the TCP exchange uses `anio.op_tcp` connect/send/
recv action ops with deadlines, reads the 2-byte length prefix plus body (cap
65535), verifies the transaction id and always closes the connection. Failure
codes are written to `last_errno()`: `110` timeout, positive OS errno (for
example `111` ECONNREFUSED), `100101` malformed/truncated length framing or
zero-length frame, `100102` peer closed before any byte, `100103` query too
large; `tcp_error_name(code)` provides stable names.

Limitations: the connected-UDP transport is IPv4 and works on the Linux epoll
and io_uring readiness paths (including `ANIO_IO_URING_DISABLE=1` epoll
fallback; the IOCP slice has no UDP overlapped operation); resolver configs
accept IPv4 nameservers only (AAAA answers are parsed and queried, but IPv6
resolver transport is not supported). `resolver_parse_text` reads only
`nameserver` lines and `options attempts/timeout/rotate`; search domains,
`ndots`, `sortlist`, `/etc/hosts` and per-nameserver ports are not applied.
DNS-over-TCP fallback is a one-query-per-connection retry to the same IPv4
nameserver (no connection pooling/pipelining), and DNS-over-TLS is not
implemented. Cache eviction is a simple bounded LRU with fixed per-entry
storage (key 256 bytes, response 2048 bytes); callers may layer another policy
above it, and raw responses larger than 2048 bytes are not cached.

## Module `anio.dns_tcp` (source `src/anio_dns_tcp.anl`)

DNS-over-TCP transport helper (RFC 1035 §4.2.2 / RFC 7766) for a single query/
response exchange on the caller's anio loop. The query is sent to the same
IPv4 nameserver as a 2-byte big-endian length prefix plus the DNS message; the
response is read as a 2-byte length prefix plus exactly that many bytes (the
2-byte protocol limit is `max_response() = 65535`). `query_tcp` uses
`anio.op_tcp` connect/send/recv action ops (kinds `4097..4100`) with per-op
deadlines covering connect, write and read phases, and always closes the
connection before returning. The same path runs on epoll, io_uring and
`ANIO_IO_URING_DISABLE=1` fallback loops. Failure codes are stored in
`last_errno()`.

| Function | Description |
| --- | --- |
| `max_response() -> u64` | Maximum DNS-over-TCP message size accepted from the 2-byte length prefix (`65535`). |
| `err_timeout() -> i64` | Timeout/deadline expiry error code (`110`, aliases `anio.err_timeout()`). |
| `err_protocol() -> i64` | Framing error code (`100101`): short/truncated length prefix, zero-length frame or short response body. |
| `err_closed() -> i64` | Peer closed before sending any response byte (`100102`). |
| `err_too_large() -> i64` | Query or response exceeds the 65535-byte framing limit (`100103`). |
| `map_error(code i64) -> i64` | Normalize a failure code: `0` ok, `110` timeout, positive OS/protocol errno preserved, non-positive becomes `EIO`. |
| `error_name(code i64) -> string` | Stable name (`success`, `timeout`, `connection_refused`, `connection_reset`, `broken_pipe`, `invalid_argument`, `io_failed`, `tcp_protocol`, `tcp_peer_closed`, `tcp_response_too_large`, ...). |
| `query_tcp(loop i64, ip string, port u32, query_packet string, timeout_ms i64) -> string` | Send one length-prefixed query and read one length-prefixed response (cap 65535), closing the connection; returns the raw DNS response without prefix, or `""` on failure with `last_errno()` set. Rejects empty query, query >65535 and port >65535 with `EINVAL`/`err_too_large` before opening a socket; `timeout_ms == 0` means no deadline. |

## Module `anio.pipe` (source `src/anio_pipe.anl`)

Non-blocking pipe helpers driven by the anio loop. `create()` returns one
opaque positive `i64` pair handle encoding both raw fds: bits `0..31` are the
read fd and bits `32..63` the write fd. Both ends are plain fds; the caller
registers whichever end it needs with `add_fd`/`remove_fd` and closes the pair
with `close_pair`, or extracts fds with `read_fd`/`write_fd` and closes them
individually. All functions have effects `io alloc`.

| Function | Description |
| --- | --- |
| `create() -> i64` | Create a pipe pair, set `FD_CLOEXEC` and `O_NONBLOCK` on both ends, and return the encoded pair handle. Returns `-1` on failure after closing any opened fds. |
| `read_fd(pair i64) -> i64` | Read fd from an encoded pair handle, or `-1` when the handle is invalid (`<= 0`). |
| `write_fd(pair i64) -> i64` | Write fd from an encoded pair handle, or `-1` when the handle is invalid (`<= 0`). |
| `read(fd i64, max_len u64) -> string` | Single non-blocking read up to `min(max_len, 16 MiB)` bytes. Returns the bytes read; empty string on EOF, `EAGAIN`, or error (`last_errno()` preserved — check it to distinguish). |
| `write(fd i64, data string) -> i64` | Write as much of `data` as possible without blocking: retries `EINTR` and stops at `EAGAIN`. Returns bytes written (possibly short, `0 < n < len(data)`), `0` with `last_errno() == EAGAIN` when the pipe is full and nothing was written, or `-1` on a hard error (`last_errno()` preserved). Writing an empty string returns `0` without a syscall. |
| `set_nonblock(fd i64) -> bool` | Set `O_NONBLOCK` via `fcntl` (`std.os.fd_set_nonblock`). Returns `false` on error (`last_errno()` preserved). |
| `close(fd i64) -> unit` | Close a pipe fd; return value ignored. |
| `close_pair(pair i64) -> unit` | Close both fds in an encoded pair handle. Invalid handles are a no-op. |
| `last_errno() -> i64` | Current thread errno value after a pipe helper call. |

Backpressure and partial writes: the module never waits for readiness and does
not queue unwritten bytes. Callers must handle short writes by retaining the
remaining slice and retrying after the loop reports write readiness, and must
treat `write` returning `0` with `EAGAIN` as backpressure. On a non-blocking
pipe the write end is writable whenever buffer space exists; registering the
write end with `add_fd(..., event_write(), ...)` lets the loop wake the caller
when space frees up. `read` returning an empty string does not by itself mean
EOF: check `last_errno()` (`EAGAIN` means no data yet, `0`/unchanged means
EOF).

Limitations: `create()` relies on `std.os.pipe`/`std.os.pipe_write`, whose write
fd is thread-local and reflects the most recent successful `pipe()` on the
calling thread; `create()` captures both fds immediately, so callers must not
interleave their own `std.os.pipe()` calls with `create()`. Descriptor numbers
must fit in 31 bits to encode into the pair handle. `std.os.pipe` is
implemented on Linux (and emulated on Windows); other platforms report
`ENOSYS`. The module covers anonymous pipes only; Unix-domain sockets are
separate. Non-blocking behavior requires the fds to have `O_NONBLOCK` set (done
by `create()`); calling `read`/`write` on a blocking fd will block.

## Module `anio.tls` (source `src/anio_tls.anl`)

Asynchronous TLS transport over a caller-owned non-blocking TCP fd, built on
the `anio` op model and AnLangCode `std.tls` stepwise memory-BIO API. `std.tls`
(OpenSSL/mbedTLS runtime) performs the TLS protocol work; `anio.tls` drives the
fd registrations, non-blocking reads, partial ciphertext writes, `EAGAIN`
fallback, op ids/deadlines, session tickets and deterministic
cancellation/close/error semantics. No C/C++ engine code and no new `std.os`
primitives are added.

Connection handles are opaque positive `i64` `bytes` handles returned by
`client_new`/`server_new` (`0` on failure). States: `state_init() = 0`,
`state_handshaking() = 1`, `state_established() = 2`,
`state_peer_closed() = 3`, `state_closed() = 4`, `state_failed() = 5`,
`state_invalid() = 255`. Op kinds: `kind_handshake() = 4110`,
`kind_read() = 4111`, `kind_write() = 4112`. Pending ops use action code
`aux3 = 6` (`aux0 = fd`, `aux1 = op-owned ciphertext/protocol output buffer`,
`aux2 = connection handle`): the loop unregisters the fd and frees `aux1` on
finish/cancel/deadline expiry, while `step()` performs the non-blocking TLS
work after each `poll()`. The loop leaves the ready entry visible with token =
op id.

Caller pattern:

```text
op = handshake_start(loop, conn, token, deadline_ms)
while op_state(loop, op) == 1:
    poll(loop, timeout_ms)
    step(loop, conn)
if op_error(loop, op) == 0:
    wop = write_start(loop, conn, "hello", token, deadline_ms)
    ...
```

Error codes: `err_tls_invalid() = 100001` (bad argument/state or write > 1
MiB), `err_tls_unavailable() = 100002` (TLS provider/backend unavailable),
`err_tls_tcp() = 100003`, `err_tls_handshake() = 100004`,
`err_tls_verify() = 100005`, `err_tls_timeout() = 110` (alias of
`anio.err_timeout()` for deadline expiry), `err_tls_peer_closed() = 100007`,
`err_tls_io() = 100008`, `err_tls_closed() = 100009`. Socket hard errors report
the raw `std.os` errno with `result -1`. Provider codes 1..5/7/8 map to
100001..100008 (except 6 -> 110); `provider_last_error()` exposes the raw
`std.tls.last_error()` code (0 ok, 1 invalid, 2 unavailable, 3 tcp, 4
handshake, 5 verify, 6 timeout, 7 peer_closed, 8 io). `error_name(code)`
returns names for these codes.

Constants (all pure `(effects)`): `kind_handshake/read/write`,
`state_init/handshaking/established/peer_closed/closed/failed/invalid` (u64),
and `err_tls_invalid/unavailable/tcp/handshake/verify/timeout/peer_closed/io/
closed` (i64).

| Function | Description |
| --- | --- |
| `client_new(loop, fd, host, ca_file, verify, alpn) -> i64` | Create a stepwise TLS client over caller-owned `fd` (SNI/hostname verification when `verify`; comma-separated strict ALPN when non-empty). Returns connection handle or `0` (invalid loop/fd or provider failure; see `provider_last_error()`). |
| `client_new_ticket(loop, fd, host, ca_file, verify, alpn, ticket) -> i64` | `client_new` plus `session_set` of a saved ticket before handshake; `0` on failure. |
| `server_ctx_new(cert_file, key_file, alpn) -> i64` | Shared stepwise server TLS context from cert/key PEM files and ALPN list; `0` on failure. |
| `server_ctx_free(ctx) -> unit` | Release a server context handle (live connections keep their reference). |
| `server_ctx_add_sni(ctx, hostname, cert_file, key_file) -> bool` | Register an SNI certificate override on the context before `server_new`. |
| `server_ctx_set_client_ca(ctx, ca_file, require) -> bool` | Request/verify client certificates against a CA PEM file. |
| `server_new(loop, fd, ctx) -> i64` | Create a stepwise TLS server connection over caller-owned `fd`; connection handle or `0`. |
| `handshake_start(loop, conn, token, deadline_ms) -> i64` | Begin the handshake op on a fresh (`state_init`) connection; returns op id or `-1` (invalid handle, busy, bad loop/deadline). Completion `result 0, error 0` on success; `-1` with mapped error on failure; deadline expiry yields `result 0, error 110`. |
| `write_start(loop, conn, data, token, deadline_ms) -> i64` | Encrypt application `data` (up to 1 MiB) and queue ciphertext for the fd; partial writes and `EAGAIN` keep the op pending with write interest. Completion `result = str.len(data), error 0`, or `-1` with error. Empty/closed/state errors follow the table below. |
| `read_start(loop, conn, max_len, token, deadline_ms) -> i64` | Receive/decrypt application plaintext up to `max_len` (remaining decrypted bytes stay buffered on the connection for subsequent reads; `max_len == 0` completes `(0,0)`). Completion `result = bytes received, error 0`; graceful peer close (`close_notify`) or EOF completes `result 0, error 0` and sets `state_peer_closed`; TLS/socket failure `result -1` with error. |
| `step(loop, conn) -> i64` | Advance the pending op using non-blocking fd I/O; call after `poll()` (and after `op_state`/deadline checks). Returns `1` while pending, `0` when idle/completed/finalized (including timeout/cancel cleanup), `-1` for invalid handle/loop. |
| `cancel(loop, conn) -> bool` | Cancel the pending op without a completion (`op_state == 3`), abort the TLS connection state (`state_closed`) and release the provider TLS handle; `false` when idle/invalid/already terminal. |
| `close(loop, conn) -> unit` | Cancel any pending op, unregister the fd, release TLS state and free connection buffers/handle; idempotent, never closes the caller-owned fd. |
| `op_data(loop, op) -> string` | Copy of plaintext for a completed successful read op; `""` for pending/cancelled/timed-out/error/unknown or after the next read op on the connection or `close`. |
| `conn_state(conn) -> u64` | Connection state value or `state_invalid()` for invalid/closed handles. |
| `pending_op(conn) -> i64` | Pending op id on the connection, or `0`. |
| `fd(conn) -> i64` | Caller-owned fd of a valid connection, or `-1`. |
| `last_error(conn) -> i64` | Last op error stored on the connection (`0` if none). |
| `partial_writes(conn) -> u64` / `would_block_count(conn) -> u64` | Counts of partial ciphertext `send_from` bursts and `EAGAIN`/`EWOULDBLOCK`/`EINTR` fallback events observed on the connection. |
| `provider_last_error() -> i64` | Raw `std.tls.last_error()` provider code after the last provider call. |
| `error_name(code) -> string` | Human-readable name for an `anio.tls` op error code (also `0` -> `ok`, `110` -> `timeout`). |
| `version/cipher/alpn_selected/sni/peer_cert_subject/peer_cert_cn(conn) -> string` | Negotiated/peer metadata via `std.tls`; empty for invalid/closed handles. |
| `peer_cert_verified/session_reused(conn) -> bool` | Provider verification/resumption flags; `false` for invalid/closed handles. |
| `session_ticket(conn) -> string` | Serialized session ticket for resumption (empty if invalid/closed/unavailable). |
| `session_set(conn, ticket) -> bool` | Offer a saved ticket before `handshake_start`; `false` for invalid/closed/non-init/busy/malformed. |

Semantics:

- **Non-blocking I/O and backpressure**: reads use `std.os.recv_into` into a
  64 KiB per-connection scratch buffer and `std.tls.read_step`; writes encrypt
  with `std.tls.write_step` and flush with `std.os.send_from` from a `bytes`
  buffer, retaining the offset on partial writes and re-arming write epoll
  interest when `EAGAIN`/`EWOULDBLOCK`/`EINTR` occurs. Handshake output is
  fully flushed before handshake completion; write ops complete only after all
  ciphertext has been handed to the kernel. Protocol output from `read_step`
  (`take_out`) is queued/flushed before a read result is finalized.
- **Read framing and `max_len`**: `read_step` may decrypt more than the caller
  asked for; decrypted bytes are buffered on the connection and later reads
  return the requested prefix (including completing inline when bytes are
  already buffered). Stream reads may return fewer bytes than `max_len`.
- **One op per connection**: starting a new op while one is pending returns
  `-1`. Ops for an invalid connection handle return `-1`; wrong-state ops
  (`read_start`/`write_start` before handshake or after closure, second
  handshake) complete inline with `result -1` and `err_tls_invalid()` or
  `err_tls_closed()`.
- **Deadline, cancellation, close**: op deadlines use the anio op deadline;
  expiry produces completion `result 0, error err_timeout() (110)`, and the
  next `step()` (or `close()`) transitions the connection to `state_failed`
  and releases the provider TLS handle. `cancel()` and direct `op_cancel`
  (followed by `step`) yield `state_closed`, no completion, and release TLS
  state; `close` is idempotent and never closes the caller fd.
- **Completion slots**: like all op-model helpers, completed op slots are
  recycled by later `op_begin` calls; read `op_result`/`op_data` before issuing
  more operations or use the completion queue. `step` also retries a terminal
  `op_finish` if the completion queue was full.
- **Provider fallback**: when the `std.tls` runtime is unavailable (or the CA
  cannot load), constructors return `0` and `provider_last_error()` reports
  the provider code (for example `2` runtime_unavailable or `5` verify_failed);
  no operation is created and existing loop/tcp/udp/op APIs are unaffected.
  `handshake_start`/`read_start`/`write_start` complete inline with
  `err_tls_unavailable()` (`100002`) on non-epoll backends.
- **Limitations**: Linux epoll (`loop_backend == 1`) is required for readiness
  integration; one pending TLS op per connection; write data is capped at the
  `std.tls` step limit (1 MiB) per op; the caller owns fds and must close them.
  The `std.tls` stepwise API exposes no `close_notify`/`shutdown_step`
  primitive, so `close()` is a local teardown (it does not emit a TLS
  `close_notify` record; callers may close the TCP fd). Peer `close_notify` is
  recognized on reads (`read_step` code 7 -> EOF `result 0, error 0`,
  `state_peer_closed`). This is the minimal `std.tls` gap for full graceful
  shutdown; adding a stepwise `close_notify` output primitive would allow
  `anio.tls` to flush it before local close. Server listeners/SNI/mTLS reuse
  `std.tls` `server_ctx_*` helpers over an accepted fd from `anio.op_tcp`.

## Module `anio.uring` (source `src/anio_uring.anl`)

Provider facade and io_uring operation wrappers over module `anio` (the
internal `src/anio_uring_core.anl` module probes raw setup/enter/register and
provides raw ring/mmap helpers to `anio`). The additive Phase 2 opt-in surface
(`loop_new_uring_opts`, capabilities, batching, registered files/buffers,
SQPOLL, multishot accept/recv and fallback reason introspection, plus the bounded
user-space adaptive busy-poll window) is exported by module `anio` (see the
Phase 2 subsection above); this facade forwards the multishot/provided-buffer
subset, the link-chain / `IOSQE_CQE_SKIP_SUCCESS` helpers, the regular-file
fixed-file probe/counter forwarders, the fire-and-forget CQE-skip
switch/submission/counter helpers and the busy-poll window helpers listed
below. All functions except `provider_*` constants have effects `io alloc`.

| Function | Description |
| --- | --- |
| `provider_auto/epoll/iocp/io_uring() -> u32` | Pure provider ids `0/1/2/3`. |
| `probe_raw() -> i64` | Raw setup/enter/register probe; `0` or positive errno. |
| `probe() -> i64` | Full availability probe including mapped ring init/destroy; `0` or positive errno. |
| `available() -> bool` | `probe() == 0`. |
| `loop_new_io_uring() -> i64` | Create a loop requesting io_uring (`loop_new_with_backend(3)`); on setup failure falls back to epoll and records the error. |
| `loop_new_with_backend(backend u32) -> i64` | Provider selecting constructor (`0` auto, `1` epoll, `2` IOCP, `3` io_uring). |
| `loop_fallback_error(loop) -> i64`, `loop_provider_requested(loop) -> u32` | Loop provider introspection. |
| `submit_read/write/accept/connect/poll/close/timeout(...) -> i64` | Forwarders to module `anio` io_uring submission helpers with identical signatures/semantics. |
| `submit_recv/send(...) -> i64` | Forwarders to legacy ring-owned recv/send helpers. |
| `dead_letters(loop) -> u64`, `cq_harvested(loop) -> u64`, `pending_requests(loop) -> u64`, `cancels(loop) -> u64`, `loop_timeouts(loop) -> u64` | Forwarders to module `anio` counters. |
| `submit_accept_multi(loop, fd, token, deadline_ms) -> i64`, `submit_recv_multi(loop, fd, token, deadline_ms) -> i64` | Forwarders to module `anio` multishot submissions (including per-operation fallback recording). |
| `setup_buf_ring(loop, bgid, entries, buf_size) -> bool`, `buf_ring_mode(loop) -> u32` | Forwarders to `uring_setup_buf_ring` / `uring_pbuf_mode`. |
| `multishot_fallback_count(loop) -> u64`, `multishot_fallback_error(loop) -> i64` | Forwarders to the multishot fallback counters. |
| `multishot_accept_cqes(loop) -> u64`, `multishot_recv_cqes(loop) -> u64`, `async_cancels(loop) -> u64` | Forwarders to the multishot/cancel counters. |
| `busy_poll_max_us() -> u32` | Forwarder for `uring_busy_poll_max_us()` (`1000`). |
| `set_busy_poll(loop i64, spin_us i64) -> bool` | Forwarder for `uring_set_busy_poll()`; bounded user-space busy-poll window, `false` with `EBADF` on invalid/freed loops or `ENOSYS` on epoll/IOCP. |
| `busy_poll_window(loop i64) -> u32`, `busy_poll_requested(loop i64) -> u32` | Forwarders for `uring_busy_poll_window()` / `uring_busy_poll_requested()`. |
| `busy_poll_spins(loop i64) -> u64`, `busy_poll_hits(loop i64) -> u64`, `busy_poll_misses(loop i64) -> u64` | Forwarders for the busy-poll window counters. |
| `iosqe_io_link()/iosqe_cqe_skip_success() -> u32`, `err_chain_cancelled() -> i64` | Forwarders for the link/skip constants. |
| `submit_write_ex/submit_shutdown/submit_close_ex/submit_write_shutdown_close(...) -> i64` | Forwarders to module `anio` link/skip submission helpers with identical signatures/semantics. |
| `uring_chain_state/error/failed_index/ops/completed/cancelled/op_id(...)`, `uring_link_chains*`, `uring_skip_success_*` | Forwarders to module `anio` chain status/counter helpers. |
| `io_uring_link_probe/capabilities/capability_error(...)` | Forwarders to module `anio` link/skip capability probes. |
| `set_cqe_skip(loop, enabled u32) -> bool`, `cqe_skip_enabled(loop) -> bool` | Forwarders to `uring_set_cqe_skip` / `uring_cqe_skip_enabled` (fire-and-forget `IOSQE_CQE_SKIP_SUCCESS` loop switch). |
| `cqe_skip_requested/submitted/rejected(loop) -> u64`, `cqe_skip_error(loop) -> i64`, `cqe_skip_last_error(loop) -> i64` | Forwarders to the fire-and-forget CQE-skip counters and last rejection errno. |
| `io_uring_cqe_skip_probe() -> i64` | Forwarder to `io_uring_cqe_skip_probe()`. |
| `submit_nop_cqe_skip(loop, token, deadline_ms) -> i64`, `submit_write_cqe_skip(loop, fd, buf, len, offset, token, deadline_ms) -> i64`, `submit_close_cqe_skip(loop, fd, token, deadline_ms) -> i64` | Forwarders to the fire-and-forget NOP/write/close submissions with `IOSQE_CQE_SKIP_SUCCESS`. |
| `io_uring_file_fixed_probe() -> i64`, `uring_file_fixed_slots() -> u32` | Forwarders to the regular-file fixed-file capability probe and 64-slot capacity constant. |
| `uring_file_fixed_active(loop) -> bool`, `uring_file_fixed_slots_used(loop) -> u32`, `uring_file_fixed_ops(loop) -> u64`, `uring_file_last_submit_reason(loop) -> u32` | Forwarders to the regular-file fixed-file table state/counters and last-submit reason hint. |

io_uring backend notes: `loop_new`/`loop_new_with_backend` verify availability
with raw `io_uring_setup`/`io_uring_enter`/`io_uring_register` (personality)
and create the ring through `std.os` `io_uring_init`; high-level ring
operations use the `std.os` `io_uring_prep_*`/`io_uring_submit`/
`io_uring_peek` helpers so interpreter simulated-pointer buffer translation and
native execution stay in parity, and the Phase 2 opt-in path maps a second raw
ring via `std.os` `io_uring_setup` + `mmap_shared`/`munmap` (and the
regular-file route enables its 64-slot `IORING_REGISTER_FILES` table by
default, releasing slots on successful close and unregistering the table at
`loop_free`; `ANIO_IO_URING_FILE_FIXED_DISABLE=1` simulates fixed-file
unavailability) in the internal
`anio.uring_core` module (raw SQE/CQE pointer access stays inside `unsafe`
helpers; identical in interpreter and native). Wait deadlines are served by
tracked internal `IORING_OP_TIMEOUT` SQEs on the high-level ring (reused while
still earlier than needed) and raw internal timeout SQEs on the opt ring;
completion snapshots map `user_data` to the loop request table, ready entries
and completion records, with deferred delivery when the 4096-record completion
queue is full. Legacy high-level cancellation/deadline expiry marks the request
slot dead immediately (op state cancelled/completed) and drains the late CQE as
a dead letter because the high-level `std.os` surface exposes no kernel
async-cancel opcode; Phase 2 raw opt ops queue `IORING_OP_ASYNC_CANCEL` and
still dead-letter late CQEs, freeing ring-owned/staging buffers only then or
during `loop_free`'s ring destroy. Request tables are bounded (128 request
slots shared by high-level and raw requests, 64 fd registrations, 24 loop wait
timeout trackers, 64 raw SQ entries); SQ/request-table exhaustion reports
`errno = EAGAIN`. The Phase 2 surface adds opt-in feature probes/fallback,
batched submit/harvest, registered files/buffers, optional SQPOLL (idle
timeout from `ANIO_IO_URING_SQPOLL_IDLE`, default 1000 ms) with recorded
standard-submit-path degradation, SINGLE_ISSUER, deferred taskrun, multishot
accept/recv with a provided buffer ring and fixed-buffer ops as documented in
the Phase 2 subsection above; unsupported kernel features are reported as
positive errno/SKIP rather than fabricated. `ANIO_IO_URING_DISABLE=1` forces
raw probe to `ENOSYS` for fallback testing, `ANIO_IO_URING_OPT_DISABLE` (bitmask
or `all` = 255) disables opt-in features with explicit epoll fallback, and a
kernel/qemu rejecting setup/enter/register or mapping records the positive
errno in `loop_fallback_error` (with `loop_fallback_reason`); SQPOLL/
SINGLE_ISSUER/deferred-taskrun rejection instead records
`loop_opt_fallback_count`/`loop_opt_fallback_error` and stays on io_uring's
standard submit path. The diagnostic `ANIO_IO_URING_SQPOLL_FORCE_ERRNO`,
`ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO` and
`ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO` variables simulate per-option setup
rejection for tests.
Benchmark/verification harness (not public API): `bench/run_uring.sh` runs the
timer, loopback TCP and op-lifecycle drivers with `ANIO_BACKEND=epoll` vs
`io_uring`, writes `bench/results/linux-*.json`, evaluates the io_uring/epoll
regression gate and the Phase 2 +30-50% target, and marks unavailable/fallback
io_uring rows as `skip` with explicit `SKIP`/`fallback=epoll` markers when the
probe fails (including `ANIO_IO_URING_DISABLE=1`). See
[BENCHMARKS.md](BENCHMARKS.md) for measured results (currently Phase 2 target
NOT MET and TCP regression gate FAIL, published as measured).

Multishot/provided-buffer verification: `make uring-multishot-test`
(`tests/anio_uring_multishot_smoke.py`) covers interpreter and native parity,
persistent accept/recv F_MORE reuse, PBUF_RING mode 1 and forced legacy
PROVIDE_BUFFERS mode 2, epoll fallback consistency, per-op fallback recording,
cancellation/close cleanup with fd leak checks, and negative cases (duplicate
arm `EBUSY`, freed loop `EBADF`, invalid ring sizes/bgid `EINVAL`, missing ring
`EINVAL`, buffer exhaustion `ENOBUFS`). Its benchmark driver
`bench/anl/anio_uring_multishot_bench.anl` writes
`bench/results/linux-uring-multishot-<date>-<tag>.json` with per-repetition
medians comparing per-operation submit (before) with persistent multishot
(after); the measured 2026-12-22 sample is recorded in
[BENCHMARKS.md](BENCHMARKS.md).

SQPOLL/SINGLE_ISSUER/deferred-taskrun verification: `make uring-sqpoll-test`
(`tests/anio_uring_sqpoll_smoke.py`) covers interpreter and native parity with
raw `SQPOLL_CAP`/`SQPOLL_PASS` markers: option parsing (feature-bit constants,
invalid masks/bits, batch default/clamp), capability detection for all eight
feature bits, `ANIO_IO_URING_SQPOLL_IDLE` and the diagnostic force-errno
switches, SQPOLL/`SINGLE_ISSUER`/deferred-taskrun loops plus real kernel
rejection of the SQPOLL+deferred combination and simulated
`EPERM`/`ENOSYS`/`EINVAL` degradation to the standard submit path with
recorded errno/count, submit/completion correctness on epoll and io_uring
(timers, pipe readiness, op lifecycle, `submit_nop`/`uring_flush`), explicit
epoll fallback with reason `1`/`10`, and per-case `/proc/self/fd` leak checks.

Stress/robustness verification: `make uring-stress-test`
(`tests/anio_uring_stress_smoke.py`) exercises both epoll and io_uring loops
with repeated op begin/finish/cancel reuse and table growth, deadline expiry,
cancellation/deadline dead-letter reclaim, timer storms (one-shot and
repeating), fd register/unregister cycles, loop create/destroy cycles,
`/proc/self/fd` leak checks and counter invariants (`pending_requests`,
`dead_letters`, `cq_harvested`, `cancels`, `loop_timeouts`, op/completion
counts). It also covers negative/closed fd rejects, duplicate finish/cancel,
`EBADF` completion delivery for a closed positive fd, raw `std.os` ring and
loop request/fd-table saturation with `EAGAIN` rollback and recovery, and a
separate-process `ANIO_IO_URING_DISABLE=1` explicit `ENOSYS` fallback/skip
case. Interpreter and native run a reduced parity profile with compared
outputs (the AnLang interpreter has a fixed 1,000,000 evaluation-step budget),
while native runs the full high-count profile and also runs it under
AddressSanitizer/LeakSanitizer when `libasan` is present. No public API is
changed by this test slice.

## Module `anio.simd` (source `src/anio_simd.anl`)

Pure-AnLang scan/copy helpers for buffering, framing, UTF-8 validation and
checksum/hash work used by anio and the AnLang stdlib adapters. The module is
stateless (no loop handles, op kinds, action codes, fds or hidden global
state); it imports only AnLangCode `std.env` (`env_get`) and `std.bit`
(`ctz_u32`/`popcount_u32`) and uses Core `simd.*` `u8x32`/`u8x16` primitives
through AnLang's normal lowering. Each accelerated operation has a public
`scalar_*` reference (or `byte_in_class`) and a runtime capability check:
`ANIO_SIMD_DISABLE=1` (or any nonzero value) forces the scalar reference
paths, while unset/`"0"` selects the SIMD paths. The lowering follows the
compiler target (`--cpu baseline` legalizes vectors to SSE2/scalar helpers,
`--cpu x86-64-v3|native` emits AVX2, the interpreter evaluates the same
semantics); no host CPUID probe is performed, so interpreter and native results
are identical and no platform-specific AVX2/NEON claim is made here.

Feature-bit constants: `feature_none() = 0`, `feature_scalar() = 1`,
`feature_u8x16() = 2`, `feature_u8x32() = 4`. `features()` returns the active
runtime mask (`1` when scalar-forced, otherwise `7`), `available()` is true
when a SIMD path is active, `vector_width()` returns `32` when active and `0`
when scalar-forced, `path()` returns `1` for SIMD and `0` for scalar, and
`scalar_forced()` reports the environment override. Dispatch functions have
effects `io alloc` (they read `ANIO_SIMD_DISABLE`); scalar reference functions
use `alloc`, pure constants and `byte_in_class` use `(effects)`, and
`scalar_find_header_end`/`find_header_end` use `io alloc`.

| Function | Description |
| --- | --- |
| `find_byte(s string, b u32, from u64) -> u64` | First index `>= from` equal to `b & 0xFF` using `u8x32` blocks and a scalar tail; `U64_MAX` when absent/out of range. |
| `scalar_find_byte(s, b, from) -> u64` | Scalar reference with identical semantics. |
| `find_any(s string, set string, from u64) -> u64` | First index `>= from` whose byte is in `set` (sets longer than 8 bytes fall back to scalar); `U64_MAX` when absent/empty/out of range. |
| `scalar_find_any(s, set, from) -> u64` | Scalar reference with identical semantics. |
| `count_byte(s string, b u32) -> u64`, `scalar_count_byte(s, b) -> u64` | Count occurrences of `b & 0xFF` using `u8x32` + popcount / scalar reference. |
| `find_newline(s string, from u64) -> u64` | First CR (`13`) or LF (`10`) index at or after `from` using `u8x32`; `U64_MAX` when absent. |
| `scalar_find_newline(s, from) -> u64` | Scalar reference with identical semantics. |
| `find_header_end(s string, from u64) -> u64` | Offset immediately after the first blank line (CRLF or LF line ending followed by another CRLF/LF line ending) at or after `from`, using SIMD newline scanning; `U64_MAX` when absent/out of range. |
| `scalar_find_header_end(s, from) -> u64` | Scalar-reference blank-line scan with identical semantics. |
| `class_control()/class_space()/class_digit()/class_alpha()/class_non_ascii() -> u32` | Classification kind constants `1` (C0 controls + DEL), `2` (ASCII whitespace 9..13 and 32), `3` (digits), `4` (letters), `5` (bytes >= 0x80). |
| `byte_in_class(b u32, kind u32) -> bool` | Scalar reference single-byte classification; false for unknown kinds. |
| `classify_mask(s string, off u64, kind u32) -> u32` | Bit `i` set when byte `off+i` (`i < min(32, len-off)`) is in `kind`, computed with `u8x32` comparisons; tail blocks use safe padded loads with padding bits clipped. `0` for invalid kind/offset. |
| `scalar_classify_mask(s, off, kind) -> u32` | Scalar reference with identical mask semantics. |
| `find_class(s string, kind u32, from u64) -> u64` | First index `>= from` whose byte is in `kind` using `u8x32`; `U64_MAX` when absent/unknown kind. |
| `scalar_find_class(s, kind, from) -> u64` | Scalar reference with identical semantics. |
| `utf8_valid(s string) -> bool` | Strict UTF-8 validation (rejects overlongs, surrogates, > U+10FFFF, truncation, bad continuation bytes) using `u8x32` ASCII fast blocks and scalar sequence checks. |
| `scalar_utf8_valid(s) -> bool` | Scalar reference with identical semantics. |
| `utf8_invalid_index(s string) -> u64` | Start index of the first invalid UTF-8 sequence, or `U64_MAX` when valid (SIMD ASCII fast blocks). |
| `scalar_utf8_invalid_index(s) -> u64` | Scalar reference with identical semantics. |
| `copy_bytes(dst i64, dst_off u64, src string, src_off u64, len u64) -> bool` | Copy `src[src_off:src_off+len]` into live `bytes` `dst` at `dst_off` in 32-byte batches with a scalar tail. Requires live handle and in-range offsets; returns `false` without modifying `dst` otherwise. |
| `scalar_copy_bytes(dst, dst_off, src, src_off, len) -> bool` | Scalar reference byte-by-byte copy with identical validation/result. |
| `fill_bytes(dst i64, off u64, len u64, b u32) -> bool` | Fill live `bytes` `dst[off:off+len]` with `b & 0xFF` using 32-byte-unrolled 8-byte stores and a scalar tail; false without modification on invalid handle/range. |
| `scalar_fill_bytes(dst, off, len, b) -> bool` | Scalar reference byte-by-byte fill with identical validation/result. |
| `fnv1a64(s string) -> u64` | FNV-1a 64-bit hash processing 8-byte loaded blocks with a scalar tail. |
| `scalar_fnv1a64(s) -> u64` | Scalar reference with identical output. |
| `adler32(s string) -> u32` | Standard Adler-32 checksum processing 8-byte loaded blocks with a scalar tail. |
| `scalar_adler32(s) -> u32` | Scalar reference with identical output. |

`make simd-scan-test` (`tests/anio_simd_scan_smoke.py`) covers capability
bits + runtime `ANIO_SIMD_DISABLE` toggling, scan/classification/header/UTF-8
vectors and scalar-vs-SIMD parity, copy/fill validation, checksum parity with
AnLangCode `std.hash`, fd-leak and interpreter/native/ASan/`--cpu native`/
scalar-forced parity with `SIMD_SCAN_PASS case=<name>`, `SIMD_SCAN_CAPS`,
`SIMD_SCAN_DIGEST` and `SIMD_SCAN_OK` markers. The scalar-vs-SIMD benchmark
driver `bench/anl/anio_simd_bench.anl` and harness `bench/simd_runner.py`
(`make simd-bench`, smoke/gate `make simd-bench-test` /
`tests/anio_simd_bench_smoke.py`) measure all 12 helpers over deterministic
256 KiB buffers x 128 iterations for `--cpu baseline` and `--cpu native` with
`ANIO_SIMD_DISABLE=1` as the scalar baseline and per-row scalar-reference
parity. The 2026-12-22 result
(`bench/results/2026-12-22-simd-zwy-unbuntu26.json`) reports parity PASS for
all rows and large gains on scans/copy/fill/UTF-8 (native `--cpu native`
`utf8_valid` 70.7x, `find_any` 37.7x, `find_newline` 25.5x, `copy_bytes`
20.0x, `fill_bytes` 18.4x, `find_class` 19.1x, `find_byte` 19.4x,
`count_byte` 5.0x, `find_header_end` 3.48x), modest gains on `classify_mask`
(1.21-1.29x) and ~1.0x for `fnv1a64`/`adler32`; the default
no-regression gate (`min_throughput_ratio=0.97` per `(cpu, workload)` cell,
per-cell `throughput_ratio`/`throughput_pass`, top-level `status`,
`min_throughput_ratio`, `failed_cells`) PASSes all 24 cells. No public API
changed, and no Phase 2 or non-Linux performance claim is made.

## `std.os` primitives used (AnLangCode)

`epoll_create`, `epoll_add`, `epoll_mod`, `epoll_del`, `epoll_wait`,
`epoll_event_token`, `epoll_event_events`, `eventfd_create`, `eventfd_signal`,
`eventfd_drain`, `fd_close`, `fd_set_nonblock`, `errno`, plus constants
`read_event`/`write_event`/`error_event`. The epoll/io_uring cross-thread post
queue and signal self-pipe use `pipe`, `pipe_write`, `read_into` and
`write_from`. Signal watches additionally use AnLangCode
`std.process.signal_watch`/`signal_unwatch` (thin self-pipe handler wrappers
around `process.signal_set`). TCP helpers also use
`socket_stream`, `set_reuseaddr`, `bind_v4`, `listen`, `accept`,
`local_port`, `connect_v4`, `socket_error`, `send`, `recv`, `send_from`,
`recv_into`, `shutdown`. `recv_into`/`send_from`/`accept`/`socket_error` are
used by `anio`'s event-driven op dispatch for `anio.op_tcp`; `anio.tls`
reuses `recv_into`/`send_from` for non-blocking TLS ciphertext/plaintext I/O
and `std.tls` stepwise handles for the TLS protocol/records. `anio.file` uses
`file_open_read`, `file_open_write`, `file_open_append`, `read_into`,
`write_from`, `fd_close`, `errno`, plus AnLangCode `std.thread`
(`spawn_io_alloc`/`join`), `std.sync` (`mutex_*`, `atomic_*`) and
`std.time.sleep_ms`.
UDP helpers use `socket_dgram`, `set_reuseaddr`, `bind_v4`, `local_port`,
`connect_v4`, `send`, `recv`, `sendto_v4`, `recvfrom_v4`,
`recvfrom_v4_peer_ip`, `recvfrom_v4_peer_port`, `errno`, `set_errno`,
`setsockopt_ip_mreq`, `setsockopt_ip_u8`, `getsockopt_ip_u8`,
`ip_add_membership`, `ip_drop_membership`, `ip_multicast_ttl`,
`ip_multicast_loop` and `fd_close`. The multicast helpers validate
fd/address/bound state in AnLang and delegate the IPPROTO_IP option syscalls
to those thin `std.os` wrappers; `std.os` signatures are unchanged. DNS helpers reuse the
connected UDP/socket primitives (with `recv_into` in the loop action dispatch)
and `file_open_read`/`read`/`fd_close` for optional resolv.conf loading. Pipe helpers use
`pipe`, `pipe_write`, `read`, `write`, `errno`, `fd_close`,
`fd_set_nonblock`, and `fd_set_cloexec` (the last two wrap `fcntl`). The
io_uring backend uses `io_uring_init`, `io_uring_prep_read/write/poll/timeout/
close/accept/connect/nop`, `io_uring_submit`, `io_uring_peek`,
`io_uring_result`, `io_uring_user_data`, `io_uring_destroy`, `set_errno`,
`file_open_rw` (`/dev/zero`), `mmap_shared`/`munmap` for the opt-in raw ring
and host buffer mappings, plus raw `io_uring_setup`/`io_uring_enter`/
`io_uring_register` for availability probing, capability probes and Phase 2
raw ring setup/SQE/CQE/registration operations.
Windows IOCP uses `iocp_create`, `iocp_associate`, `iocp_wait`,
`iocp_event_key/bytes/status/token`, `iocp_post`, `iocp_cancel`, `iocp_close`,
`iocp_overlapped_recv/send/accept/connect`, `iocp_event_fd` and
`iocp_recv_data` (the post/cancel builtins are exported by AnLangCode main).
They validate fds/handles and preserve errno; epoll ready events are
thread-local in the runtime. See [IOCP.md](IOCP.md).
`anio.simd` adds no `std.os` primitives; it uses Core `simd.*` builtins and
AnLangCode `std.env`/`std.bit` only.

## Negative-case and error-code matrix

`make negative-matrix-test` (`tests/anio_negative_matrix_smoke.py`) generates
one table-driven AnLang program from a per-case specification table and runs it
in interpreter and native modes with byte-for-byte identical output (plus an
AddressSanitizer/LeakSanitizer native pass when `libasan` is available). Each
case asserts its stable return sentinel and errno/error code and enforces the
per-case invariants that `/proc/self/fd` does not grow and pending ops,
pending timers and queued completions return to zero. The 104 cases cover:

| Area | Negative cases and stable error codes |
| --- | --- |
| loop | `0`/negative/forged/freed handles return `0`/`-1`/`false` (`errno=0`); invalid provider `99` and unknown `ANIO_BACKEND` fail `0` with `EINVAL` (22); stopped-loop start/post/shutdown rejection |
| timer | invalid/freed loops, unknown/zero/negative/cancelled/fired/repeat ids (`0`/`false`/`false`, `errno=0`) |
| op model | unknown/negative/zero/cross-loop/freed ids, cancelled/completed terminals, negative/overflow deadline (`-1`), out-of-range aux (`0`) |
| fd | duplicate add `false`/`EEXIST` (17), negative/zero-token/zero-mask `false` (`errno=0`), closed/out-of-range fd `false`/`EBADF` (9), unknown/double remove `false`/`ENOENT` (2) |
| io_uring on epoll | `submit_read/write/poll/close/timeout/nop`, `uring_setup_buf_ring`, multishot/register/busy-poll return `-1`/`false` with `ENOSYS` (38); invalid backend/feature mask returns `0`/`EINVAL` and an invalid capability feature probe returns `22`/`EINVAL`; freed loop `EBADF`; `ANIO_IO_URING_DISABLE=1` makes probe `ENOSYS` and `loop_new_uring_opts` fall back to epoll with provider `3`, `loop_fallback_error=ENOSYS`, reason `1` and working epoll timers |
| signal | invalid signals `0`/`-1`/`65`/`SIGKILL(9)`/`SIGSTOP(19)` -> `0`/`EINVAL` (22); invalid/freed loops `errno=0`; non-signal op id rejected; duplicate unregister of the same watch returns `false` with `errno=0` |
| DNS | empty/dot/double-dot/bad-byte/64-byte-label/overlong hosts and bad qtype -> `""`; resolver bound/duplicate validation `0`/`false`; invalid loop/host/negative timeout `-1`; bad nameserver completes `result -1`/`error EINVAL`; silent endpoint expires with `result 0`/`error err_timeout()=110` |
| UDP/TCP | invalid address/port `-1`/`false` with `EINVAL` (22); invalid fd `-1`/`false`/empty with `EBADF` (9) |
| worker | invalid/negative/freed/stopped loop handles `-1`/`0`; zero poll budget `0`; shutdown cancels pending op/timer to zero |

`make udp-unconnected-test` (`tests/anio_udp_unconnected_smoke.py`) adds the
UDP unconnected slice smoke: connected regression, unconnected
`sendto`/`recvfrom` with source address/port assertions, multiple
destinations, invalid/closed fd `EBADF`, unbound/non-multicast/out-of-range
`EINVAL`, real multicast join/leave and loopback delivery, fd leak checks,
interpreter/native line-by-line parity and ASan/LSan, printing
`UDP_UNCONN_PASS case=...` and `UDP_UNCONN_OK`. `make udp-multicast-test`
(`tests/anio_udp_multicast_smoke.py`) covers the IPv4 multicast slice in
interpreter and native modes with ASan/LSan: real join/leave with duplicate
join `EADDRINUSE` and leave non-member `EADDRNOTAVAIL`, loopback multicast
send/receive on `224.0.0.0/4`, TTL/loopback set and readback plus
loopback-disabled suppression, invalid group/interface/port/unbound/fd
negatives, state preservation on failure, and fd leaks.

## Performance verification (benchmark matrix)

`make bench-matrix-test` (`tests/anio_bench_matrix_smoke.py`) runs the new
benchmark drivers in interpreter+native smoke mode and then the full matrix
(`bench/run.sh --matrix --reps 5`), producing
`bench/results/<yyyy-mm-dd>-<host>.json` and `.md`. Each result records kernel,
compiler, flags, dependency commits, raw per-repetition runs and medians, plus:

- `gate` — Phase 1 parity: per-cell throughput >= 0.97x, p50/p99 <= 1.05x of
  the better of libuv/Asio, RSS per 1k timers/connections <= 1.05x, geomean
  throughput >= 1.00x.
- `phase2` — the +30–50% target evaluation with an explicit `unverified_workloads`
  list (the harness now measures repeating timers, pipelined request/response,
  async file read/write and warm DNS lookups; remaining unverified items are
  Unix-domain sockets, non-loopback networking and the equivalent-cache
  reference caveat for DNS warm lookups).

The 2026-12-22 matrix (`bench/results/2026-12-22-zwy-unbuntu26.json`) reports
anio ahead on timer storm (1.92x throughput), timer cancellation (1.61x), all
six UDP echo cells (1.11–1.21x), all TCP echo cells and RSS cells, but the
Phase 1 gate **FAIL**s on the 1k concurrent DNS burst (7,942 resolves/s,
0.074x throughput, 16.72x p99 ratio, 65.1 MiB vs 3.5/5.6 MiB RSS); Phase 2 is
**NOT_MET** (+2.6% geomean throughput uplift, +10.9% geomean p99 reduction).
The full tables, per-cell ratios and unverified markers are in
[BENCHMARKS.md](BENCHMARKS.md); the result is recorded as measured, not
cherry-picked. `anio.udp` and `anio.dns` have no new API in this change.

`make bench-workloads-test` (`tests/anio_bench_workloads_smoke.py`) validates
the expanded workload drivers: 10k repeating timers, 256-deep pipelined
request/response echo, 4 KiB/64 KiB/1 MiB sequential/random positional file
read/write, 4096-connection and 64 KiB TCP cells, and warm-cache DNS lookups,
plus interpreter/native parity of the pure-AnLang drivers and the positional
`anio.file` API. Full-size matrix acceptance numbers for the new classes are
recorded only when a full matrix run is published under `bench/results/`.

`make simd-bench-test` (`tests/anio_simd_bench_smoke.py`) validates the
pure-AnLang `anio.simd` scalar-vs-SIMD benchmark slice: interpreter, native
baseline and `--cpu native` parity with identical canonical results/sinks and
digest, `ANIO_SIMD_DISABLE=1` scalar-forced caps/parity, ASan/LSan, invalid
argument handling, and `bench/simd_runner.py` schema-1 JSON/Markdown output
with recomputed medians/throughput, parity block and truthful positive/
negative gate behavior: the positive case runs the default 0.97 no-regression
gate and prints the threshold used, while the negative case uses an explicit
threshold and asserts non-zero exit with a non-empty `failed_cells` list;
zero/negative thresholds are rejected. `make simd-bench` runs the full mode
over `baseline` and `native` CPU profiles with the default 0.97 gate and
writes the committed artifact
`bench/results/2026-12-22-simd-zwy-unbuntu26.json`.

## Performance notes (Phase 2 engine slice)

Public functions, signatures and semantics are unchanged. Internally the engine
uses a tickless hierarchical timing wheel (6 levels x 64 buckets at 1 ms tick,
with saturating far-deadline handling) backed by a growable `bytes` table of
32-byte timer slots (free-list reuse, 64 initial slots doubling up to 524288),
an open-addressed id-hash table (128 entries doubling up to 1048576) for O(1)
`timer_stop`, a FIFO due list and an immediate-deadline fast path for
zero-delay timers; preallocated ready entries written inline in `poll` (IOCP
metadata cleared only when present); 96-byte op records with geometric op-table
growth; and an idle `poll` fast path that skips clock reads, wait computation
and op scans when no timers or pending operations exist. Loop validity keeps the
generation-tagged arena handle self-handle/magic checks (`bytes.is_live` plus
stored self handle/magic). The tables remain arena-backed and `io_uring`
request/registration state is unchanged. Same-machine before/after
measurements from the Phase 2 slice branch (`9fd8312` -> `ca230be`) and
reproducibility commands are in [BENCHMARKS.md](BENCHMARKS.md); `make
perf-test` runs the optimized-path regression smoke and `make perf-timer-test`
runs the timer-wheel correctness/A-B microbenchmark smoke.

## Planned Phase 1 surface

- Implemented network-advanced slice: multiple independent loops with
  `std.thread` workers (`anio.worker`), thread-safe `loop_post` /
  `loop_post_cancel` / `loop_post_stop` ready-event and control requests, and
  graceful `loop_shutdown`. Multiple listeners bind distinct ports (including
  ephemeral `port 0`) and each listener can be served by its own loop+thread
  worker. `SO_REUSEPORT` remains a documented gap (AnLangCode `std.os` does not
  expose the socket option). POSIX signal integration is provided by
  `anio.signal` over the AnLangCode `std.process.signal_watch`/`signal_unwatch`
  self-pipe handlers (SIGINT/SIGTERM/SIGUSR1 and other catchable signals;
  `make signal-wakeup-test`); `signalfd` remains unexposed and IOCP has no
  signal self-pipe.
- TCP shutdown/close and higher-level handles on top of the `anio.op_tcp`
  helpers (connect/accept/recv/send with op ids and deadlines are implemented).
- UDP unconnected `sendto`/`recvfrom` with source addresses and IPv4
  multicast join/leave/TTL/loopback readback are implemented in `anio.udp`
  (`make udp-unconnected-test`, `make udp-multicast-test`; connected UDP
  helpers remain unchanged), using AnLangCode `std.os` `setsockopt_ip_mreq`/
  `setsockopt_ip_u8`/`getsockopt_ip_u8` with validation in AnLang and kernel
  errno preservation; multicast loopback send/receive is exercised on the
  local host. Unix sockets and
  remaining async filesystem operations
  (`stat`/`rename`/`unlink`/`mkdir`; async open/read/write/append/close and
  whole-file helpers are in `anio.file`). Async DNS is implemented in
  `anio.dns` (above) with an IPv4 connected-UDP transport, EDNS(0) OPT
  requests/responses, DNS-over-TCP retry for TC=1 replies via `anio.dns_tcp`
  (`make dns-tcp-test`) and optional resolv.conf loading.
- TLS transport over `std.tls` stepwise handles is implemented in `anio.tls`
  (`src/anio_tls.anl`, op action 6) for Linux epoll with handshake, session
  ticket resumption, record read/write, partial writes/EAGAIN, deadlines,
  cancellation and error/close states; a stepwise `close_notify` primitive is
  still missing from `std.tls`.
- Loop idle/prepare/check hooks and `run`/`run_once` are implemented with
  static `(fnref NAME)` + `ctx u64` callbacks (`make loop-hooks-test`); a
  higher-level captured-closure callback API awaits language closure support,
  and the standard library coroutine scheduler wraps the polling API in the
  meantime.
- The opt-in Phase 2 io_uring slice (batched submit/harvest, registered
  files/buffers, SQPOLL with idle configuration and recorded standard-submit-path
  degradation, SINGLE_ISSUER, deferred taskrun, multishot accept/recv with
  provided buffer ring, `IORING_OP_ASYNC_CANCEL` for raw opt ops and explicit
  epoll fallback with recorded reason) and the `IOSQE_IO_LINK`
  write→shutdown→close chain / `IOSQE_CQE_SKIP_SUCCESS` slice (with sequential
  epoll fallback and chain status queries) are implemented in pure AnLang for
  Linux. Remaining io_uring follow-ups: SQPOLL CPU affinity, provided-buffer
  incremental/bundle modes, adaptive busy polling, and mapping the legacy
  high-level ring request path to kernel async-cancel (currently dead-letter
  drained). Feature availability is kernel-dependent and reported through
  `io_uring_opt_capabilities()`; no Phase 2 +30–50% target claim is made beyond
  the measured results in [BENCHMARKS.md](BENCHMARKS.md).
