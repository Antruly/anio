# anio stable API

Internal loop state-block layout, handle encoding and timer/op lifecycle
design (not part of this public contract): [LOOP_STATE.md](LOOP_STATE.md).

Status: **stable, pre-1.0** — API version **0.1** plus the additive,
unreleased operation-model, TCP-operation, Windows IOCP, DNS,
network-advanced (worker/cross-thread post/shutdown), TLS-transport, Linux
io_uring backend (including the Phase 2 opt-in batch/registered/SQPOLL/
SINGLE_ISSUER/deferred-taskrun slice, the persistent multishot accept/recv
+ provided-buffer ring slice and the bounded user-space adaptive busy-poll
window slice), POSIX signal-wakeup and async-file surfaces — baseline snapshot
`ecb4328` — 2026-12-21; DNS, network-advanced, TLS-transport, io_uring, Phase 2
opt-in io_uring, multishot/provided-buffer io_uring,
SQPOLL/SINGLE_ISSUER/deferred-taskrun loop options, busy-poll io_uring,
batch/coalesced io_uring submit/harvest with retry counters,
regular-file io_uring operations (including registered fixed-file slot reuse), fire-and-forget `IOSQE_CQE_SKIP_SUCCESS` io_uring loop option/API, signal-wakeup, async-file, loop idle/prepare/check hook (`run`/`run_once`) and pure-AnLang SIMD scan/copy (`anio.simd`) surfaces
added 2026-12-22; the SIMD scan/copy slice
(`tests/anio_simd_scan_smoke.py`, `make simd-scan-test`) adds stateless
buffer classification, newline/header boundary, UTF-8 validation,
small-buffer copy/fill and FNV-1a/Adler-32 helpers with public scalar
references and the `ANIO_SIMD_DISABLE` runtime feature check; the SIMD
benchmark slice (`bench/anl/anio_simd_bench.anl`, `bench/simd_runner.py`,
`tests/anio_simd_bench_smoke.py`, `make simd-bench-test`) adds no exported
API and records scalar/SIMD parity, a default 0.97 no-regression throughput
gate (per-cell `throughput_ratio`/`throughput_pass`, top-level `status`,
`min_throughput_ratio` and `failed_cells`; gate PASS with no failed cells) and
measured speedups in `bench/results/2026-12-22-simd-zwy-unbuntu26.json`; the benchmark workload slice adds
`anio.file.submit_read_at`/`submit_write_at` (worker pool via `std.os.pread`/
`pwrite`, kinds `8201`/`8202`, `kind_read_at`/`kind_write_at`), the
repeating-timer/pipeline/file/large-TCP/warm-DNS benchmark workloads and
`make bench-workloads-test` (`tests/anio_bench_workloads_smoke.py`) without
changing existing public semantics; the batch submit/harvest slice
(`tests/anio_uring_batch_smoke.py`, `make uring-batch-test`) adds the batch
enter/submitted/coalesced/rejected counters and partial/`EINTR`/`EBUSY` retry
semantics; the negative-case and
error-code matrix evidence slice (`tests/anio_negative_matrix_smoke.py`,
`make negative-matrix-test`) is a test/evidence addition with no engine or
API semantics change. DNS EDNS(0) OPT request/response support and
DNS-over-TCP truncation fallback (`anio.dns_tcp`, `make dns-tcp-test`) are
additive exports added 2026-12-22.
This document is the normative statement of the public surface `std.anio` and
other AnLang callers may depend on. "Stable" means the module ids, exported
function names, parameter and return types, effect sets, sentinel return
values, event/error conventions and the semantic guarantees below do not change
without a version bump and a note here. New functions and modules may be added
in minor releases; internal helpers, buffer layouts and unexported state are not
part of this contract.

The current latest released changelog entry is `0.1.0` (2026-12-20, initial
repository scaffold); the AnLang engine rewrite, the polling API, the
operation model (ids, completions, cancellation, deadlines), the TCP operation
helpers, the Windows IOCP backend slice, the DNS wire/async surface, the
network-advanced worker/cross-thread post/shutdown, TLS transport, Linux
io_uring backend/provider and async-file (`anio.file` worker pool) surfaces
are tracked under `Unreleased` in [CHANGELOG.md](../CHANGELOG.md).
Verification status and raw platform evidence are recorded in
[evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md). The 2026-12-22 slice
evidence refreshes at snapshot commits `4d98c0a`, `5922b27` and `dcbfc54` are
validated by `tests/anio_evidence_refresh_smoke.py` (wired into
`make evidence-test`), which checks required evidence sections/markers, cited
Makefile targets, cited commit SHAs in `git log`, explicit
local-measured/unverified labels and the non-empty unverified checklist.
Local-measured on Linux x86_64 in interpreter + native: Linux epoll, Linux
io_uring (real kernel run; multishot accept/recv + provided buffers, `IO_LINK`
+ `CQE_SKIP_SUCCESS`, fire-and-forget `IOSQE_CQE_SKIP_SUCCESS`
(`URING_CQE_SKIP_OK`), `SQPOLL`/`SINGLE_ISSUER`/deferred taskrun, bounded
busy-poll, batch submit/harvest coalescing with
`URING_BATCH_PASS`/`URING_BATCH_OK` evidence), cancellation semantics across
timers/ops/TCP/UDP/pipe/io_uring (`CANCEL_SEMANTICS_OK cases=41`), DNS
cache/resolver fallback (local pass at the `5922b27` baseline after the
`2262d84` expiry-vs-harvest fix), POSIX signal wakeup, network-advanced
workers/cross-thread post/shutdown, TLS transport, async file worker pool,
pure-AnLang SIMD scan/copy (`SIMD_SCAN_CAPS` scalar/native parity, no
performance speedup claim), expanded benchmark workload smoke
(`bench-workloads-test`, quiet-host acceptance still pending), and the
bench-matrix conclusion of Phase 1 gate FAIL / Phase 2 NOT_MET. Unverified
(not claimed): macOS/BSD kqueue, Windows native codegen, Windows IOCP paths
for the new slices (including cancellation, CQE-skip, SIMD and expanded
benchmark workloads), real old-kernel multishot/PBUF/CQE-skip/registered-file/
batch-partial fallback, linux io_uring directly completed file I/O,
TSan/UBSan gates, an anio-specific SIMD benchmark and quiet-host benchmark
reruns. Windows 10 IOCP interpreter (overlapped subset) remains
backed by the archived VM log/screenshot. kqueue is unverified
and not part of the exported backend contract yet (`loop_backend` returns `1`
epoll, `2` IOCP or `3` io_uring). The snapshot vendored into AnLangCode is
`ecb4328` (`; vendored from Antruly/anio @ ecb4328` in
`anlang/lib/vendor/anio/anio.anl`); the operation-model, `anio.op_tcp`,
`anio.file`, `anio.tls`, `anio.uring` and worker exports below are additive
on top of that snapshot and should be included in the next vendored snapshot.
This document describes the exported surface currently in `src/anio.anl`,
`src/anio_signal.anl`, `src/anio_tcp.anl`, `src/anio_op_tcp.anl`,
`src/anio_worker.anl`, `src/anio_dns.anl`, `src/anio_dns_tcp.anl`, `src/anio_tls.anl`,
`src/anio_uring.anl`, `src/anio_file.anl` and `src/anio_simd.anl` (plus
internal `src/anio_uring_core.anl`), not planned additions. The benchmark-matrix slice
(`bench/`, `make bench-matrix-test`, `tests/anio_bench_matrix_smoke.py`) adds
no exported API; its 2026-12-22 result records Phase 1 gate FAIL (the 1k
concurrent DNS burst cell; timer, cancellation, TCP, UDP and RSS cells pass in
that run) and Phase 2 NOT_MET, with unimplemented workloads marked unverified.
## 1. Scope and boundary

`anio` owns the asynchronous transport and event engine: loop lifecycle,
timers, the operation model (stable ids/tokens, states, completion queue,
cancellation and deadlines), ready-event polling, fd registration, raw
non-blocking IPv4 TCP stream helpers, operation-submitting TCP helpers and
worker-pool-backed asynchronous file operations on top of that model.
Coroutine scheduling, synchronous I/O (`std.net`, `std.fs`,
terminal I/O), protocol layers and thread-pool policy stay in the AnLang
standard library, and `std.anio` is a thin vendored adapter over this public
surface. The dependency direction is acyclic: `std.os` (syscall wrappers in
AnLangCode) ← `anio` (vendored, imports `std.os`) ← `std.anio` (thin adapter).
anio is consumed as ordinary AnLang modules; no C ABI or shared-library
boundary is required for AnLang callers. See
[STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) for the full boundary contract
(§§2-4 and §7 are normative for this document).

## 2. Modules and types

Module ids:

- `anio` — source `src/anio.anl`; imports `std/os.anl`, `std/errno.anl`,
  `std/time.anl`, `std/mem.anl` and `std/process.anl` (`signal_watch`/
  `signal_unwatch` self-pipe handler wrappers).
- `anio.tcp` — source `src/anio_tcp.anl`; imports `std/os.anl` and
  `std/errno.anl`.
- `anio.udp` — source `src/anio_udp.anl`; imports `std/os.anl` and
  `std/errno.anl`; raw connected and unconnected IPv4 UDP datagram helpers plus
  IPPROTO_IP IPv4 multicast membership/TTL/loopback helpers.
- `anio.op_tcp` — source `src/anio_op_tcp.anl`; imports `anio.anl`,
  `anio_tcp.anl` and `std/errno.anl`.
- `anio.worker` — source `src/anio_worker.anl`; imports `anio.anl`; helpers
  for driving one loop per `std.thread` worker.
- `anio.signal` — source `src/anio_signal.anl`; imports `anio.anl`; thin
  POSIX signal-to-loop facade (signal watches, constants, `dispatch`).
- `anio.dns` — source `src/anio_dns.anl`; imports `anio.anl`,
  `anio_udp.anl`, `anio_dns_tcp.anl`, `std/os.anl`, `std/errno.anl` and
  `std/time.anl`.
- `anio.dns_tcp` — source `src/anio_dns_tcp.anl`; imports `anio.anl`,
  `anio_tcp.anl`, `anio_op_tcp.anl`, `std/os.anl`, `std/errno.anl` and
  `std/time.anl`; DNS-over-TCP length-prefixed query helper.
- `anio.tls` — source `src/anio_tls.anl`; imports `anio.anl`, `std/os.anl`,
  `std/errno.anl` and AnLangCode `std/tls.anl` (stepwise TLS provider). No
  engine code is added to C/C++ and no new `std.os` primitive is required.
- `anio.uring` — source `src/anio_uring.anl`; imports `anio.anl` (the internal
  `anio.uring_core` helper `src/anio_uring_core.anl` imports only `std/os.anl`,
  `std/errno.anl` and `std/env.anl`, exposes raw ring/mmap helpers only to the
  internal `anio` module and is not public surface). The Phase 2 opt-in
  io_uring API is exported by module `anio` (not duplicated in `anio.uring`).
- `anio.file` — source `src/anio_file.anl`; imports `anio.anl`,
  `std/os.anl`, `std/errno.anl`, `std/sync.anl`, `std/thread.anl` and
  `std/time.anl` (all AnLang).
- `anio.simd` — source `src/anio_simd.anl`; stateless pure-AnLang scan/copy
  helpers importing only AnLangCode `std/env.anl` (`env_get`) and
  `std/bit.anl` (`ctz_u32`/`popcount_u32`), using Core `simd.*` `u8x32`/`u8x16`
  primitives. It owns no loop handles, op kinds, fds or global state.

Handle and value conventions:

- **Loop handle**: `i64` returned by `loop_new()`. `0` (and any `<= 0`) is
  invalid. The handle is an opaque generation-tagged handle into the loop's
  internal `std.mem` arena; callers treat it as opaque. Stale handles from
  freed loops are rejected on every API call. The handle encoding, state-block
  field layout and [ARCHITECTURE.md](ARCHITECTURE.md) are informational and
  not part of this contract. `loop_backend(loop)` returns `1` for epoll
  (Linux), `2` for IOCP (Windows), `3` for io_uring (Linux) and `0` for
  invalid/freed loops. Provider selection is available through
  `loop_new_with_backend(0..3)`, `backend_*()` constants, and the
  `ANIO_BACKEND` environment variable (`epoll` default, `io_uring`/`uring`
  with explicit epoll fallback, `auto` tries io_uring then epoll, `iocp`;
  unknown values fail with `0`/`EINVAL`). `ANIO_IO_URING_DISABLE=1` is a
  diagnostic/test switch forcing io_uring probe to `ENOSYS`.
  `loop_fallback_error(loop)` returns the positive OS errno recorded when a
  requested io_uring/auto setup failed and fell back to epoll,
  `loop_fallback_reason(loop)` returns the fallback reason code (0 none, 1
  probe/io_uring unavailable, 2 high-level ring setup failed, 3 raw opt ring
  setup/mmap failed, 4 raw opt ring setup failed with SQPOLL requested, 5 registered files unsupported, 6
  registered buffers unsupported, 7 provided buffer ring unsupported, 8
  multishot accept unsupported, 9 multishot recv unsupported, 10 feature
  disabled by `ANIO_IO_URING_OPT_DISABLE`), and
  `loop_provider_requested(loop)` returns the requested provider id. Opt-in
  Phase 2 feature bits are 1 batching, 2 registered files, 4 registered
  buffers, 8 SQPOLL, 16 multishot accept, 32 multishot recv, 64
  `SINGLE_ISSUER` and 128 deferred taskrun (`IORING_SETUP_DEFER_TASKRUN`,
  which implies `SINGLE_ISSUER`); `loop_new_uring_opts(features, batch_size)`
  creates an opt-in loop. Kernel rejection of `SQPOLL`/`SINGLE_ISSUER`/
  deferred-taskrun setup (for example `EPERM`/`ENOSYS`/`EINVAL`, including the
  incompatible `SQPOLL`+deferred-taskrun combination) does not fail loop
  creation: the loop stays io_uring on the standard userspace submit path,
  clears the rejected bit from the active feature mask, and records the
  positive errno/count in `loop_opt_fallback_count(loop)` /
  `loop_opt_fallback_error(loop)` and the per-option
  `loop_sqpoll_fallback_error` / `loop_single_issuer_fallback_error` /
  `loop_defer_taskrun_fallback_error` queries. `loop_sqpoll_active(loop)`
  (and the earlier `uring_sqpoll_active`), `loop_single_issuer(loop)` and
  `loop_defer_taskrun(loop)` report the flags actually active on the raw opt
  ring. The SQPOLL idle timeout defaults to 1000 ms and is selectable through
  the diagnostic `ANIO_IO_URING_SQPOLL_IDLE` environment variable;
  `ANIO_IO_URING_SQPOLL_FORCE_ERRNO`,
  `ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO` and
  `ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO` are diagnostic/test switches that
  simulate setup rejection with the given positive errno. Unavailable
  registered/ring features (bits 1/2/4/16/32), or any feature disabled by the
  `ANIO_IO_URING_OPT_DISABLE` bitmask (`all` = 255), still fall back
  explicitly to epoll with the errno/reason recorded.
  `loop_opt_features(loop)` and `loop_batch_size(loop)` expose the active
  opt-in state (0 when unavailable/not applicable). Persistent multishot
  accept/recv reuse a single
  armed raw request across many `IORING_CQE_F_MORE` completions; a second arm
  on the same fd is rejected `EBUSY`, and cancellation queues
  `IORING_OP_ASYNC_CANCEL` with dead-letter reclamation. Provided buffers are
  selected per host: `IORING_REGISTER_PBUF_RING` (mode `1`) when accepted, or
  legacy `IORING_OP_PROVIDE_BUFFERS` (mode `2`) when PBUF_RING returns
  `ENOSYS`/`EINVAL`/`EOPNOTSUPP` (or `ANIO_IO_URING_PBUF_LEGACY=1` forces it);
  `uring_pbuf_mode(loop)` reports the active mode. On kernels/loops where
  multishot is unavailable (`ENOSYS`/`EINVAL`/`EOPNOTSUPP`), `submit_accept_multi`
  and `submit_recv_multi` degrade to per-operation `submit_accept`/`submit_recv`
  submissions and record the fallback in
  `uring_multishot_fallback_count(loop)`/`uring_multishot_fallback_error(loop)`
  instead of failing silently. On epoll/IOCP they return `-1`/`ENOSYS` and
  retain zero fallback counters.
- **Timer id**: positive `i64`, allocated per loop starting at 1; `0` means
  failure and is never a valid id. Ids are not reused while a timer is pending
  and remain unique until the loop is freed (the counter skips 0 on wraparound).
- **Hook handle**: positive `i64` returned by `loop_hook_register`; opaque and
  loop-tag/slot/order tagged. `0` is invalid; stale, removed, forged and
  cross-loop handles are rejected by unregister/queries (`false`/`0`). At most
  64 active hook slots exist per loop (all kinds combined); the table is
  lazily allocated and freed by `loop_free`. Hook slots are ordered by
  registration sequence within each kind; a duplicate active `(kind, ctx)` is
  rejected with `0`. AnLang v1 static function values cannot be stored in
  `bytes` state, so `run`/`run_once` take the per-phase callbacks
  `(fn (params u64) (ret unit) (effects io alloc abort))` and invoke them with
  each slot's `ctx`; `loop_hook_register` takes no function value.
- **Operation id (`op_id`)**: positive `i64` returned by `op_begin`. Encoded as
  `(seq << 32) | loop_tag`, strictly increasing per loop, never reused for the
  lifetime of the loop; `-1` is the failure sentinel. Loop tags isolate ids
  between loops; there is no process-wide monotonic counter in pure AnLang.
  Operation states are `0` free/unknown, `1` pending, `2` completed,
  `3` cancelled. Operation `token` is any `u64` (including `0`) and `kind` is
  any `u32`. Each op record has four opaque `u64` extension fields
  (`aux0..aux3`) readable/writable via `op_aux`/`op_set_aux`; `anio.op_tcp`
  reserves kinds `4097..4100` and uses `aux3 = 1..4` as built-in fd action
  codes with `aux0` fd, `aux1` owned buffer, `aux2` max_len/offset.
  `anio.dns` reserves kind `4101` (`kind_query`) and uses `aux3 = 5` as the
  DNS query receive action with `aux0` loop-owned socket fd (closed by the
  loop), `aux1` owned receive buffer, `aux2` query transaction id. io_uring
  submissions reuse legacy kinds `1..4` and reserve kinds `10` read, `11`
  write, `12` poll, `13` close, `14` timeout, plus Phase 2 raw opt kinds `15`
  fixed-buffer read, `16` fixed-buffer write, `17` fixed-file staging read, `18`
  fixed-file staging write, `19` multishot accept, `20` multishot recv and `21`
  NOP. DNS parsed results, resolver
  configs and caches are opaque positive `i64` handles over internal `bytes`
  buffers; `0` is always invalid.
  `anio.file` reserves kinds `8193..8202` (`open`, `read`, `write`, `append`,
  `close`, `read_file`, `write_file`, `stat`, `read_at`, `write_at`) and uses
  plain ops (`aux3 == 0`).
- **File pool handle**: positive `i64` returned by `anio.file.pool_new`, backed
  by a `sync.atomic` pointer to a `bytes`-backed pool state (mutex-protected
  job table, queue ring and worker slots; layout internal). `<= 0`, stale and
  forged handles are rejected with failure sentinels. A pool is bound to one
  loop; submitting/harvesting with a different loop is rejected (`-1` / `0`).
  Bounds: `max_workers` 1..16 (default 2), `queue_cap` 1..1024 (default 64),
  job table capacity `queue_cap + max_workers`; whole-file operations are
  capped at `anio.file.max_bytes()` = 64 MiB.
- **File operation results**: successful `submit_open` result is the fd (>0);
  `submit_read`/`submit_read_at` are bytes read (>=0, 0 EOF);
  `submit_write`/`submit_write_at` and path
  `submit_write_file`/`submit_append_file` are bytes written; `submit_close` is
  `0`; `submit_stat` is `st_size` with metadata via `op_stat_*`;
  `submit_read_file` is an owned `bytes` handle (>0, read length via
  `bytes.len`, release with `bytes.free`). Failures use result `-1` with error
  set to a positive POSIX errno (except deadline expiry: result `0`, error
  `110`).
- **Completion index**: `u64` in `[0, completion_count(loop))`; out-of-range
  indexes and invalid/freed loops return `0`. The completion queue is bounded
  at 4096 records of (`op_id`, `token`, `kind`, `result`, `error`).
- **Timeout error code**: `err_timeout()` returns `110` (`ANIO_ERR_TIMEOUT`),
  used as the completion error when `poll` expires a deadline; the completion
  result is `0`.
- **Ready-event index**: `u64` into the ready buffer populated by the last
  `poll`. The ready buffer holds up to 128 entries (`base_count` up to 64 timer
  events, total capped at 128).
- **Event mask**: `u32` bits — `1` read, `2` write, `4` error/hangup, `8`
  timer, `16` signal. `event_read()`/`event_write()`/`event_error()`/
  `event_timer()`/`event_signal()` return these constants.
- **Reserved token `0`**: internal wakeup token (eventfd on epoll, an internal
  wake-eventfd poll SQE on io_uring, `PostQueuedCompletionStatus` key 0 on
  IOCP), epoll/io_uring post-queue pipe and loop-owned signal self-pipe. It is
  never returned in a ready entry, and `add_fd` rejects it.
- **Threading and loop ownership**: each loop is owned by one thread;
  loop-mutating functions (`poll`, `op_*`, `timer_*`, `add_fd`/`remove_fd`,
  `loop_shutdown`, `loop_free`) are loop-thread only. Other threads may call
  `loop_post`, `loop_post_cancel`, `loop_post_stop`, `loop_wake` and
  `loop_stop` while the loop handle stays valid; the loop thread processes
  posted ready events, cancel requests and stop requests during `poll`.
  Signal watches (`signal_start`/`signal_stop`) are loop-thread only; installed
  POSIX handlers only write the signal number to the loop-owned self-pipe.
  Multiple loops run independently on separate `std.thread` threads; each loop
  owns its own epoll/post-pipe/tables (or io_uring ring/ctl block) and its
  lazily created signal self-pipe when a signal watch is installed.
- **Multiple listeners / `SO_REUSEPORT` gap**: multiple listeners are
  supported on distinct ports (bind `port 0` to allocate distinct ephemeral
  ports), each optionally served by its own loop+thread worker. Sharing one
  port across listeners with `SO_REUSEPORT` is not provided because AnLangCode
  `std.os` does not expose `setsockopt`/`SO_REUSEPORT`; this is a documented
  gap, not part of the current surface.
- **fd ownership (`anio.tcp` / io_uring)**: sockets are plain `i64` file
  descriptors returned to the caller with no fd embedded in any loop handle.
  The caller owns each fd, registers it with `add_fd`/`remove_fd`, and closes
  it with `close(fd)`, except `submit_close` (fd ownership transfers to the
  kernel on successful submission) and io_uring `submit_recv`/`submit_send`
  ring-owned buffers (internally owned by the loop). Zero-copy `submit_read`/
  `submit_write` caller `bytes` buffers must stay live and unmodified until the
  operation completes or is cancelled/destroyed. `loop_free` closes only
  loop-owned backend handles (epoll fd and wakeup eventfd, io_uring ring and
  wake eventfd, IOCP completion port), never caller-owned fds.
- **Effects**: every loop/timer/op/completion/poll/ready/event-registration/
  backend/submission function, every `anio.tcp`/`anio.uring` function and every
  `anio.op_tcp` submit/data function is declared `(effects io alloc)`, except
  the pure constant accessors `event_read`, `event_write`, `event_error`,
  `event_timer`, `event_signal`, `signal_kind`, `err_timeout`,
  `kind_connect`/`kind_accept`/`kind_recv`/`kind_send`, `backend_*` and
  `provider_*`, which are `(effects)`. `anio.signal` constants (`kind`,
  `event_signal`, `sig_int`/`sig_term`/`sig_usr1`) are `(effects)`;
  `start`/`stop`/`cancel`/`count` are `(io alloc)`; `dispatch` is
  `(io alloc task abort)` matching its callback parameter.

## 3. Stable function surface

Exported count in the current source (baseline snapshot `ecb4328` plus the
unreleased op model, TCP-op helpers, IOCP slice, DNS surface,
network-advanced/worker surface, TLS-transport surface, io_uring surface,
Phase 2 hot-path slice, Phase 2 opt-in io_uring surface, signal-wakeup surface,
async-file surface, loop idle/prepare/check hook surface and SIMD scan/copy
surface):
**200** functions in module `anio` (plus **226** private helpers), **10**
functions in module `anio.signal`, **10** functions in module `anio.tcp`,
**21** functions in module `anio.udp` (plus **3** private helpers), **9**
functions in module `anio.op_tcp` (plus **6** private helpers), **3** functions
in module `anio.worker`, **108** functions in module `anio.dns`
(plus **59** private helpers), **8** functions in module `anio.dns_tcp`
(plus **8** private helpers), **51** functions in module `anio.tls` (plus
**27** private helpers), **83** functions in module `anio.uring`, **42**
functions in module `anio.file` (plus **59** private helpers) and **41**
functions in module `anio.simd` (plus **8** private helpers). Every row below
is `stable`.
Effects note for `anio.dns`: pure constants (`qtype_*`, `qclass_in`,
`rcode_*`, `kind_query`, `max_udp_packet`, `edns_*_payload`,
`tcp_max_response`, `tcp_err_*`, `tcp_error_name`, `resolver_max_*`,
`resolver_default_attempts`, `cache_max_negative_ttl`, `cache_entry_*`) are
`(effects)`. Wire codec, result accessors, resolver config parsing/mutation
(except file loading) and cache are `(effects alloc)`. `resolver_load`,
`resolver_load_default`, `submit_query`, `submit_query_edns`,
`submit_query_with`, `submit_query_with_index`, `op_response`, `take_result`,
`resolve`, `resolve_with`, `resolve_follow`, `resolve_with_cache`,
`query_tcp` and `last_errno` are `(effects io alloc)`.
Effects note for `anio.dns_tcp`: constants and `map_error`/`error_name` are
`(effects)`; `query_tcp` is `(effects io alloc)`.
Internal buffer layouts are not part of this contract; the current snapshot
uses 24-byte timer records, 96-byte op records and geometric heap/op-table
growth.

### Module `anio` (`src/anio.anl`)

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `loop_new() -> i64` | `io alloc` | Create a loop selected by `ANIO_BACKEND` (unset/`epoll` default epoll fd + wakeup eventfd + timer table/op/ready tables on Linux, IOCP when `epoll_create` reports `ENOSYS` on Windows; `io_uring`/`uring` and `auto` try io_uring and fall back to epoll recording the setup errno; `iocp` explicit; unknown value returns `0` with `EINVAL`). Loop state and fixed tables live in a per-loop `std.mem` arena. Returns a positive generation-tagged loop handle, or `0` on failure after releasing partial resources. | stable (additive provider selection) |
| `loop_free(loop i64) -> unit` | `io alloc` | Cancel/drain pending IOCP requests where applicable, close backend resources, free owned action-op buffers, the timer table and its id hash, and IOCP receive-data buffer, and free the loop `std.mem` arena containing the state block and ready/op/completion/IOCP tables (no tombstone header is retained). No-op on `0`, negative, stale or already-freed loops. | stable |
| `loop_wake(loop i64) -> unit` | `io alloc` | Wake a blocked `poll` without stopping: eventfd signal +1 on epoll; `PostQueuedCompletionStatus(port, 0, 0, NULL)` key 0 on IOCP. No-op on invalid/freed loops. | stable (additive) |
| `loop_stop(loop i64) -> unit` | `io alloc` | Set the stop flag and call `loop_wake` so a blocked `poll` returns promptly. No-op on invalid/freed loops. | stable |
| `loop_stopped(loop i64) -> bool` | `io alloc` | True when the stop flag is set; `false` for invalid/freed loops. | stable |
| `loop_shutdown(loop i64) -> u64` | `io alloc` | Loop-thread graceful shutdown: cancel all pending operations without appending completions (unregistering action fds and freeing owned buffers via `op_cancel`), clear pending timers, set the stop flag, clear ready state and wake a blocked `poll`. Returns the number of cancelled operations; `0` for invalid/freed/already-stopped loops or when no operations were pending. | stable (additive) |
| `loop_post(loop i64, token u64, events u32) -> bool` | `io alloc` | Thread-safe ready-event post: validates the loop, requires `token != 0` and `events != 0`, rejects stopped/invalid/freed loops, enqueues one 32-byte record and wakes a blocked `poll`; returned by the next `poll` as ready entries (token/event preserved; entries beyond the 128-entry ready cap remain queued for later polls). On epoll/io_uring the queue is a loop-owned nonblocking pipe (bounded; `false` when full); on IOCP it uses `iocp_post` with key=token and bytes=events. | stable (additive) |
| `loop_post_cancel(loop i64, op i64) -> bool` | `io alloc` | Thread-safe control request: enqueue cancellation of pending `op`; processed by the next `poll` on the loop thread through `op_cancel` (fd unregistered, owned buffers freed, no completion). `false` for invalid/freed/stopped loop, non-positive `op`, full queue, or IOCP in this slice (epoll/io_uring supported). | stable (additive) |
| `loop_post_stop(loop i64) -> bool` | `io alloc` | Thread-safe control request: enqueue a stop request; the next `poll` that reaches the record sets the stop flag (and clears ready state/returns `0` as for a stopped loop). `false` for invalid/freed/already-stopped loop, full queue, or IOCP in this slice (epoll/io_uring supported). | stable (additive) |
| `loop_backend(loop i64) -> u32` | `io alloc` | Backend id: `1` epoll, `2` IOCP, `3` io_uring, `0` invalid/freed. | stable (additive) |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | `io alloc` | Schedule a timer due after `delay_ms` monotonic milliseconds; `repeat_ms == 0` is one-shot, `> 0` repeats every `repeat_ms` after each firing. Returns positive timer id, or `0` on invalid/freed loop, stopped loop, or timer table/id-hash allocation failure. | stable |
| `timer_stop(loop i64, id i64) -> bool` | `io alloc` | Remove a pending timer via O(1) id lookup and unlink it from the timing wheel or due list. `true` when removed; `false` for invalid/freed loop, non-positive id, unknown id, or a timer already fired/removed. | stable |
| `timer_count(loop i64) -> i64` | `io alloc` | Number of timers currently pending in the timer store; `0` for invalid/freed loops. | stable |
| `hook_prepare()/hook_idle()/hook_check() -> u32` | `(effects)` | Pure hook-kind constants `1` prepare, `2` idle, `3` check. | stable (additive) |
| `loop_hook_register(loop i64, kind u32, ctx u64) -> i64` | `io alloc` | Register an ordered hook slot for `kind` with user `ctx`; returns a positive loop-tag/slot/order-tagged handle or `0` for invalid/freed/stopped loop, invalid kind, duplicate active `(kind, ctx)`, full 64-slot table or allocation failure. | stable (additive) |
| `loop_hook_unregister(loop i64, handle i64) -> bool` | `io alloc` | Remove an active hook slot; `true` when removed, `false` for invalid/freed loop or unknown/stale/already-removed/cross-loop handle. | stable (additive) |
| `loop_hook_count(loop i64, kind u32) -> u64` | `io alloc` | Active hooks for `kind`; `0` for invalid kind/loop. | stable (additive) |
| `loop_hook_total(loop i64) -> u64` | `io alloc` | Total active hooks on the loop; `0` for invalid/freed loops. | stable (additive) |
| `loop_hook_handle(loop i64, kind u32, index u64) -> i64` | `io alloc` | Handle of the `index`-th active hook of `kind` in registration order; `0` out of range/invalid. | stable (additive) |
| `loop_hook_ctx(loop i64, handle i64) -> u64` | `io alloc` | Stored user ctx for an active handle; `0` invalid/freed/stale. | stable (additive) |
| `loop_hook_kind(loop i64, handle i64) -> u32` | `io alloc` | Hook kind `1`/`2`/`3` for an active handle; `0` invalid/freed/stale. | stable (additive) |
| `loop_hook_valid(loop i64, handle i64) -> bool` | `io alloc` | True when `handle` is an active hook on `loop`; false for invalid/freed loop or unknown/stale/cross-loop handle. | stable (additive) |
| `run_once(loop i64, timeout_ms i64, prepare_cb fn, idle_cb fn, check_cb fn) -> i64` | `io alloc abort` | One hooked iteration: prepare hooks in registration order; if there are no pending timers and no ready events and at least one idle hook, invoke idle hooks in order and poll with timeout `0`, otherwise poll with `timeout_ms` (bounded by timers/deadlines); then invoke check hooks in order after poll returns. Callbacks have type `(fn (params u64) (ret unit) (effects io alloc abort))` and receive each slot's `ctx`. Returns ready-event count, `-1` for invalid/freed loop, nested reentry or syscall error, and `0` for stopped loops (short-circuit without invoking hooks). Hooks registered during a phase apply from the next phase/iteration; hooks unregistered before their turn are skipped. | stable (additive) |
| `run(loop i64, timeout_ms i64, prepare_cb fn, idle_cb fn, check_cb fn) -> i64` | `io alloc abort` | Drive `run_once` iterations until stopped or an iteration fails; returns the summed ready-event count or `-1` for invalid/freed loop, nested reentry or syscall error. A stop requested in prepare/idle skips poll and check for that iteration; a stop processed during poll still runs the check phase before exit. | stable (additive) |
| `poll(loop i64, timeout_ms i64) -> i64` | `io alloc` | Run one loop iteration: wait up to `timeout_ms` (bounded by the earliest timer or pending operation deadline), fire due timers, collect I/O readiness/completions (epoll readiness, IOCP completions or io_uring CQEs), drain the wakeup eventfd and epoll post queue into ready entries up to the 128-entry cap, dispatch ready I/O entries to pending event-driven action ops (op token = epoll token) including `anio.op_tcp` connect/accept/recv/send, leaving the ready entries visible, and then expire up to 64 still-pending operations in deterministic `(deadline_ns, op_id)` order (a completion observed in the same poll wins over a deadline that elapsed during the wait). Internal token 0 wakeup events and IOCP key-0 wake packets are never reported; IOCP posted packets with a nonzero key are delivered as ready entries. When a stop request was applied (for example `loop_post_stop` processed in the same poll), ready state is cleared and `poll` returns `0`. Returns ready-event count (`>= 0`), `-1` on syscall wait error, and `0` on invalid/freed or stopped loops. | stable |
| `ready_count(loop i64) -> i64` | `io alloc` | Number of ready entries stored by the last `poll`; `0` for invalid/freed loops. | stable |
| `ready_token(loop i64, index u64) -> u64` | `io alloc` | Token for ready entry `index` (timer id for timer events, user token for I/O); `0` for invalid/freed loop or out-of-range index. | stable |
| `ready_events(loop i64, index u64) -> u32` | `io alloc` | Event mask for ready entry `index` (1/2/4/8/16 bits); `0` for invalid/freed loop or out-of-range index. | stable |
| `ready_result(loop i64, index u64) -> i64` | `io alloc` | Completion result for ready entry `index` (bytes for IOCP send/recv, new fd for accept, 0 otherwise); `0` out of range/invalid. | stable (additive) |
| `ready_error(loop i64, index u64) -> i64` | `io alloc` | Completion error (mapped AnLang errno, 0 success) for ready entry `index`; `0` out of range/invalid. | stable (additive) |
| `ready_op(loop i64, index u64) -> i64` | `io alloc` | Operation id bound to an IOCP/io_uring completion ready entry; `0` for timer/epoll/out of range/invalid. | stable (additive) |
| `ready_data(loop i64, index u64) -> string` | `io alloc` | Received bytes copy for an IOCP/io_uring legacy recv ready entry, valid until the next `poll` (or retained while deferred state-3 completions exist); empty for other entries/out of range/invalid. | stable (additive) |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | `io alloc` | Register raw `fd` with mask `events` (use 1 read / 2 write) and nonzero `token`. Epoll installs readiness; io_uring arms a `POLL_ADD` SQE and re-arms on delivery; IOCP associates the fd with completion key = fd and records token/interest. Rejects invalid/freed loop, `fd < 0`, `token == 0` (reserved wakeup token), `events == 0` and duplicate active registration with `false`; backend errors return `false` with errno preserved. | stable |
| `remove_fd(loop i64, fd i64) -> bool` | `io alloc` | Unregister `fd` from the loop. On IOCP cancels a pending submission on that fd (stale completion drained later; kernel handle remains associated but inert); on io_uring clears the registration and marks late poll completions dead-letter. `false` on invalid/freed loop, `fd < 0`, unknown registration or backend error. | stable |
| `submit_recv(loop i64, fd i64, max_len u64, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: begin kind-1 op and submit `WSARecv` (max_len 1..16 MiB) on a read-registered fd with no other live pending submission. io_uring: kind-1 op with ring-owned buffer and `IORING_OP_READ`; successful bytes populate `ready_data`. Returns op id or `-1` (validation/submission failure rolls back pending state, errno preserved); `-1` on epoll. | stable (additive) |
| `submit_send(loop i64, fd i64, data string, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: kind-2 `WSASend` of non-empty data (copied by runtime) on a write-registered fd without another live submission. io_uring: kind-2 ring-owned copy + `IORING_OP_WRITE`. Result is bytes transferred. Returns op id or `-1`; `-1` on epoll. | stable (additive) |
| `submit_accept(loop i64, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: kind-3 `AcceptEx` on a read-registered listening fd. io_uring: kind-3 `IORING_OP_ACCEPT` (`SOCK_NONBLOCK\|SOCK_CLOEXEC`). Success result is the new fd (caller registers it with `add_fd` to continue). Returns op id or `-1`; `-1` on epoll. | stable (additive) |
| `submit_connect(loop i64, fd i64, ip string, port u32, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: kind-4 `ConnectEx` from a caller-bound write-registered fd. io_uring: kind-4 `IORING_OP_CONNECT` to dotted-quad IPv4 `ip:port`. Success result 0, failure emits error. Returns op id or `-1`; `-1` on epoll. | stable (additive) |
| `loop_new_with_backend(backend u32) -> i64` | `io alloc` | Create loop for provider id `0` auto (io_uring then epoll), `1` epoll, `2` IOCP, `3` io_uring with epoll fallback. Invalid id returns `0` with `EINVAL`. | stable (additive) |
| `loop_fallback_error(loop i64) -> i64` | `io alloc` | Positive OS errno recorded when requested io_uring/auto setup failed and fell back to epoll; `0` when none or invalid/freed loop. | stable (additive) |
| `loop_provider_requested(loop i64) -> u32` | `io alloc` | Provider id requested at loop creation (`0` auto, `1` epoll, `2` IOCP, `3` io_uring); `0` invalid/freed. | stable (additive) |
| `backend_auto()/backend_epoll()/backend_iocp()/backend_io_uring() -> u32` | `(effects)` | Pure constants `0/1/2/3`. | stable (additive) |
| `io_uring_probe_raw() -> i64` | `io alloc` | Probe raw `io_uring_setup`/`io_uring_enter`/`io_uring_register`; `0` available or positive OS errno (`ENOSYS` when `ANIO_IO_URING_DISABLE=1`). | stable (additive) |
| `io_uring_probe() -> i64` | `io alloc` | Probe full io_uring availability (raw probe plus mapped ring init/destroy); `0` or positive errno. | stable (additive) |
| `submit_read(loop, fd, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | io_uring kind-10 zero-copy read into caller `bytes` buffer (buffer must stay live; offset all-ones = current offset). Result bytes read or `-1`/errno; `-1` with `ENOSYS` on non-io_uring backends. | stable (additive) |
| `submit_write(loop, fd, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | io_uring kind-11 zero-copy write from caller `bytes` buffer; result bytes written or `-1`/errno; `-1` with `ENOSYS` on non-io_uring backends. | stable (additive) |
| `submit_poll(loop, fd, events u32, token u64, deadline_ms i64) -> i64` | `io alloc` | io_uring kind-12 `POLL_ADD` (events 1..7); result raw kernel revents, ready events mapped to loop read/write/error bits; `-1`/`ENOSYS` on non-io_uring. | stable (additive) |
| `submit_close(loop, fd, token u64, deadline_ms i64) -> i64` | `io alloc` | io_uring kind-13 `CLOSE`; fd ownership transfers to the kernel on successful submission and must not be closed again even if cancelled. Result 0 or `-1`/errno; `-1`/`ENOSYS` on non-io_uring. | stable (additive) |
| `submit_timeout(loop, timeout_ms u64, token u64) -> i64` | `io alloc` | io_uring kind-14 `TIMEOUT` (`timeout_ms > 0`); expiry completion result 0, error `err_timeout()` (110), ready event timer (8); `-1`/`ENOSYS` on non-io_uring. | stable (additive) |
| `io_uring_cq_harvested(loop) -> u64` | `io alloc` | CQEs harvested into the loop model; `0` non-io_uring/invalid. | stable (additive) |
| `io_uring_dead_letters(loop) -> u64` | `io alloc` | Stale/cancelled/late CQEs discarded; `0` non-io_uring/invalid. | stable (additive) |
| `io_uring_pending_requests(loop) -> u64` | `io alloc` | Active/deferred/dead-draining request slots; `0` non-io_uring/invalid. | stable (additive) |
| `io_uring_cancels(loop) -> u64` | `io alloc` | Pending io_uring ops marked cancelled/dead-letter; `0` non-io_uring/invalid. | stable (additive) |
| `io_uring_loop_timeouts(loop) -> u64` | `io alloc` | Internal poll wait timeout SQEs submitted; `0` non-io_uring/invalid. | stable (additive) |
| `uring_opt_batch()`, `uring_opt_files()`, `uring_opt_buffers()`, `uring_opt_sqpoll()`, `uring_opt_multishot_accept()`, `uring_opt_multishot_recv()`, `uring_opt_single_issuer()`, `uring_opt_defer_taskrun()` `-> u32` | `(effects)` | Phase 2 feature-bit constants `1/2/4/8/16/32/64/128`. | stable (additive) |
| `uring_opt_all() -> u32` | `(effects)` | All Phase 2 feature bits (`255`). | stable (additive) |
| `io_uring_opt_capabilities() -> u64` | `io alloc` | Probe host support for Phase 2 features; returns supported-bit mask (`0` when io_uring is unavailable; honours `ANIO_IO_URING_OPT_DISABLE`). | stable (additive) |
| `io_uring_opt_capability_error(feature u32) -> i64` | `io alloc` | Probe one single-bit feature: `0` supported, else positive errno (`ENOSYS` unavailable, `EOPNOTSUPP` unsupported/disabled, `EINVAL` invalid bit, or actual syscall errno). | stable (additive) |
| `loop_new_uring_opts(features u32, batch_size u32) -> i64` | `io alloc` | Create Linux opt-in io_uring loop (`features == 0` means bit 1; `batch_size` 0 defaults to 32, clamped 1..64); requested `SQPOLL`/`SINGLE_ISSUER`/deferred-taskrun rejections degrade to the standard submit path with `loop_opt_fallback_count`/`error` (and per-option errors) recorded instead of failing loop creation; unavailable registered/ring features or env-disabled features fall back to epoll with `loop_fallback_error`/`loop_fallback_reason` recorded; unknown bits fail `0`/`EINVAL`. | stable (additive) |
| `loop_fallback_reason(loop i64) -> u32` | `io alloc` | Fallback reason code (0 none; 1 probe unavailable; 2 ring setup; 3 raw ring setup/mmap; 4 raw ring setup/mmap with SQPOLL requested; 5 files; 6 buffers; 7 pbuf ring; 8 multishot accept; 9 multishot recv; 10 env-disabled); `0` invalid/freed. | stable (additive) |
| `loop_opt_features(loop i64) -> u32` | `io alloc` | Active opt-in feature mask (rejected option bits cleared); `0` for epoll/IOCP/standard io_uring/invalid/freed. | stable (additive) |
| `loop_batch_size(loop i64) -> u32` | `io alloc` | Configured batch size; `0` for epoll/IOCP/invalid/freed. | stable (additive) |
| `loop_sqpoll_active(loop i64) -> bool` | `io alloc` | True when the loop's raw opt ring is actually using `IORING_SETUP_SQPOLL`; false after rejection/degradation or on epoll/IOCP/invalid/freed. | stable (additive) |
| `loop_single_issuer(loop i64) -> bool` | `io alloc` | True when the loop's raw opt ring is actually using `IORING_SETUP_SINGLE_ISSUER` (explicit bit 64 or implied by deferred taskrun). | stable (additive) |
| `loop_defer_taskrun(loop i64) -> bool` | `io alloc` | True when the loop's raw opt ring is actually using `IORING_SETUP_DEFER_TASKRUN`. | stable (additive) |
| `loop_opt_fallback_count(loop i64) -> u64` | `io alloc` | Number of `SQPOLL`/`SINGLE_ISSUER`/deferred-taskrun setup rejections recorded on this loop; `0` non-io_uring/invalid/freed or none. | stable (additive) |
| `loop_opt_fallback_error(loop i64) -> i64` | `io alloc` | Positive OS errno recorded for the last rejected option setup (`EPERM`/`ENOSYS`/`EINVAL`/...); `0` when none or non-io_uring/invalid/freed. | stable (additive) |
| `loop_sqpoll_fallback_error(loop i64) -> i64` | `io alloc` | Positive OS errno recorded when SQPOLL setup fell back to the standard submit path; `0` when none or non-io_uring/invalid/freed. | stable (additive) |
| `loop_single_issuer_fallback_error(loop i64) -> i64` | `io alloc` | Positive OS errno recorded when `SINGLE_ISSUER` setup was rejected; `0` when none or non-io_uring/invalid/freed. | stable (additive) |
| `loop_defer_taskrun_fallback_error(loop i64) -> i64` | `io alloc` | Positive OS errno recorded when deferred-taskrun setup was rejected; `0` when none or non-io_uring/invalid/freed. | stable (additive) |
| `uring_set_batch_size(loop i64, size u32) -> bool` | `io alloc` | Update io_uring batch size `1..64` (`0` resets to 64); false (`EINVAL`) for out-of-range or non-io_uring/invalid loops. | stable (additive) |
| `uring_flush(loop i64) -> i64` | `io alloc` | Submit queued high-level and raw opt SQEs, coalescing multiple queued SQEs into one `io_uring_enter` per ring and retrying partial submissions and retryable `EINTR`/`EBUSY` failures (bounded); fatal failures leave queued SQEs for the next flush. Returns submitted count (`0` valid non-io_uring; SQPOLL may return 0 when the kernel thread already consumed them) or `-1`/errno. | stable (additive) |
| `uring_batch_submits(loop i64) -> u64` | `io alloc` | Count of batched submit calls flushing >= 2 queued SQEs; `0` non-io_uring/invalid. | stable (additive) |
| `uring_batch_harvests(loop i64) -> u64` | `io alloc` | Count of harvest calls returning >= 2 CQEs; `0` non-io_uring/invalid. | stable (additive) |
| `uring_batch_cqes(loop i64) -> u64` | `io alloc` | Total CQEs received in batched harvests (>= 2); `0` non-io_uring/invalid. | stable (additive) |
| `uring_batch_enters(loop i64) -> u64` | `io alloc` | Total `io_uring_enter` submission attempts made by batch submit/retry paths (high-level and raw opt rings, including retry attempts); `0` non-io_uring/invalid/freed. | stable (additive) |
| `uring_batch_submitted(loop i64) -> u64` | `io alloc` | Total SQEs accepted by the kernel through batch submit/retry paths; `0` non-io_uring/invalid/freed. | stable (additive) |
| `uring_batch_coalesced(loop i64) -> u64` | `io alloc` | Total SQEs submitted beyond the first per enter (`sum(max(0, accepted_per_enter - 1))`, coalesced enter calls avoided); `0` non-io_uring/invalid/freed. | stable (additive) |
| `uring_batch_rejected(loop i64) -> u64` | `io alloc` | Retryable batch submission rejections encountered (`EINTR`/`EBUSY` retries, partial/short submissions, fatal submit errors); `0` non-io_uring/invalid/freed or normal paths. Diagnostic switches `ANIO_IO_URING_BATCH_FORCE_ERRNO`/`_FORCE_COUNT`/`ANIO_IO_URING_BATCH_MAX_SUBMIT` exercise retry/partial paths. | stable (additive) |
| `submit_nop(loop, token u64, deadline_ms i64) -> i64` | `io alloc` | Submit `IORING_OP_NOP` on io_uring loop (raw opt ring or high-level ring); completion result/error 0, ready event mask 2; `-1`/`ENOSYS` on epoll/IOCP. | stable (additive) |
| `uring_register_file(loop, slot u32, fd i64) -> bool` | `io alloc` | Register/update fixed-file slot `0..63` (`fd < 0` clears) via `IORING_REGISTER_FILES_UPDATE`; the 64-slot table is enabled by default for io_uring loops and reused by the regular-file SQE route; false/errno when unsupported/invalid/failed. | stable (additive) |
| `io_uring_file_fixed_probe() -> i64` | `io alloc` | Probe `IORING_REGISTER_FILES` 64-slot fixed-file support; `0` available or positive errno (`ENOSYS` io_uring disabled, `EOPNOTSUPP` `ANIO_IO_URING_FILE_DISABLE`/`ANIO_IO_URING_FILE_FIXED_DISABLE` or register rejection). | stable (additive) |
| `uring_file_fixed_slots() -> u32` | `(effects)` | Fixed-file slot capacity constant `64`. | stable (additive) |
| `uring_file_fixed_active(loop i64) -> bool` | `io alloc` | True when the loop's 64-slot registered fixed-file table is active; false for non-io_uring/invalid/freed. | stable (additive) |
| `uring_file_fixed_slots_used(loop i64) -> u32` | `io alloc` | Occupied slots `0..64` in the loop's fixed-file table; `0` inactive/non-io_uring/invalid/freed. | stable (additive) |
| `uring_file_fixed_ops(loop i64) -> u64` | `io alloc` | Regular-file read/write SQEs submitted with `IOSQE_FIXED_FILE`; `0` non-io_uring/invalid/freed. | stable (additive) |
| `uring_file_last_submit_reason(loop i64) -> u32` | `io alloc` | Reason hint of the last failed regular-file SQE submission (`0` none/generic, `7` fixed unsupported, `8` fixed slots full, `9` fixed slot update failed); `0` invalid/freed. | stable (additive) |
| `submit_read_file_fixed(loop, file_index u32, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | `IORING_OP_READ` + `IOSQE_FIXED_FILE` with loop-owned staging mapping copied back into caller `bytes` buffer (length restored); result bytes written to buffer; `-1` on failure. | stable (additive) |
| `submit_write_file_fixed(loop, file_index u32, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | `IORING_OP_WRITE` + `IOSQE_FIXED_FILE`, copying caller `bytes` range into loop-owned staging mapping; result bytes written. | stable (additive) |
| `uring_register_buffers(loop, count u32, buf_size u64) -> bool` | `io alloc` | Register fixed-buffer pool (`count` 1..64, `buf_size` 1..1 MiB); false/errno on unsupported/invalid/already-registered/failure. | stable (additive) |
| `uring_unregister_buffers(loop i64) -> bool` | `io alloc` | Unregister/release fixed-buffer pool; false/`EAGAIN` while a pool buffer is busy or `EBADF` when none registered/unsupported. | stable (additive) |
| `submit_read_fixed(loop, file_index u32, buf_index u32, len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | `IORING_OP_READ_FIXED` with fixed file and registered buffer; bytes via `ready_data`; result bytes read. | stable (additive) |
| `submit_write_fixed(loop, file_index u32, buf_index u32, data string, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | `IORING_OP_WRITE_FIXED` with fixed file and registered buffer (data copied into pool buffer); result bytes written. | stable (additive) |
| `uring_registered_file_ops(loop i64) -> u64` | `io alloc` | Successful fixed-file raw submissions; `0` non-io_uring/invalid. | stable (additive) |
| `uring_registered_buf_ops(loop i64) -> u64` | `io alloc` | Successful fixed-buffer raw submissions; `0` non-io_uring/invalid. | stable (additive) |
| `uring_sqpoll_active(loop i64) -> bool` | `io alloc` | True when the loop's raw opt ring used `IORING_SETUP_SQPOLL` (alias of `loop_sqpoll_active`). | stable (additive) |
| `submit_accept_multi(loop, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc` | Multishot accept (`IORING_ACCEPT_MULTISHOT`): one armed request appends a ready entry (token, event_read, `ready_result` fd) per accepted connection while the op stays pending across `F_MORE` completions; terminal CQE/cancel completes it. Duplicate arm on the same fd returns `-1`/`EBUSY`. When multishot is unavailable on an io_uring loop (`ENOSYS`/`EINVAL`/`EOPNOTSUPP` or missing bit 16), degrades to per-operation `submit_accept` and records the fallback count/error; `-1`/`ENOSYS` on epoll/IOCP. | stable (additive) |
| `uring_setup_buf_ring(loop, bgid u32, entries u32, buf_size u64) -> bool` | `io alloc` | Allocate/register provided buffers (`entries` power of two 1..64, `buf_size` 1..64 KiB, `bgid <= 65535`) for multishot recv. Uses `IORING_REGISTER_PBUF_RING` when available (mode `1`) and falls back to legacy `IORING_OP_PROVIDE_BUFFERS` (mode `2`) on `ENOSYS`/`EINVAL`/`EOPNOTSUPP` or `ANIO_IO_URING_PBUF_LEGACY=1`. False with `EINVAL` for invalid size/bgid, `EBUSY` for a duplicate active ring, `ENOSYS` on epoll/IOCP or without bit 32. | stable (additive) |
| `submit_recv_multi(loop, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc` | Multishot recv (`IOSQE_BUFFER_SELECT` + `IORING_RECV_MULTISHOT`): one armed request appends a ready entry (`ready_data`/`ready_result`) per chunk while the op stays pending; provided buffers are recycled after the payload copy and exhaustion reports `ENOBUFS`. Duplicate arm on the same fd returns `-1`/`EBUSY`; missing ring with active bit 32 returns `-1`/`EINVAL`. Degrades to per-operation `submit_recv` with recorded fallback count/error when multishot is unavailable; `-1`/`ENOSYS` on epoll/IOCP. | stable (additive) |
| `uring_pbuf_mode(loop i64) -> u32` | `io alloc` | Active provided-buffer mode: `0` none, `1` `IORING_REGISTER_PBUF_RING`, `2` legacy `IORING_OP_PROVIDE_BUFFERS`; `0` for non-io_uring/invalid/freed loops. | stable (additive) |
| `uring_multishot_fallback_count(loop i64) -> u64` | `io alloc` | Number of multishot accept/recv submissions degraded to per-operation submit because multishot was unavailable; `0` non-io_uring/invalid/freed. | stable (additive) |
| `uring_multishot_fallback_error(loop i64) -> i64` | `io alloc` | Positive OS errno recorded for the last multishot-to-per-op fallback (`ENOSYS`/`EINVAL`/`EOPNOTSUPP`); `0` when none or non-io_uring/invalid/freed. | stable (additive) |
| `uring_multishot_accept_cqes(loop i64) -> u64` | `io alloc` | Delivered multishot accept CQEs (including terminal); `0` non-io_uring/invalid. | stable (additive) |
| `uring_multishot_recv_cqes(loop i64) -> u64` | `io alloc` | Delivered multishot recv CQEs (including terminal); `0` non-io_uring/invalid. | stable (additive) |
| `uring_async_cancels(loop i64) -> u64` | `io alloc` | `IORING_OP_ASYNC_CANCEL` SQEs queued for cancelled raw opt ops; `0` non-io_uring/invalid. | stable (additive) |
| `iosqe_io_link() -> u32` | `(effects)` | `IOSQE_IO_LINK` SQE flag value (`4`). | stable (additive) |
| `iosqe_cqe_skip_success() -> u32` | `(effects)` | `IOSQE_CQE_SKIP_SUCCESS` SQE flag value (`64`). | stable (additive) |
| `err_chain_cancelled() -> i64` | `(effects)` | Stable linked-chain cancellation completion error (`125`). | stable (additive) |
| `uring_chain_state_pending/completed/failed() -> u32` | `(effects)` | Chain state constants `1/2/3`. | stable (additive) |
| `submit_write_ex(loop i64, fd i64, buf i64, len u64, offset u64, token u64, deadline_ms i64, sqe_flags u32) -> i64` | `io alloc` | Submit write with explicit SQE flags (`IOSQE_IO_LINK`/`IOSQE_CQE_SKIP_SUCCESS`); staged host copy on io_uring; synchronous on epoll (`ENOSYS` for manual `IOSQE_IO_LINK`). Returns op id or `-1`/errno (`EBADF`/`EINVAL`/`ENOSYS`/`EAGAIN`). | stable (additive) |
| `submit_shutdown(loop i64, fd i64, how u32, token u64, deadline_ms i64, sqe_flags u32) -> i64` | `io alloc` | Submit `IORING_OP_SHUTDOWN` (`how` 0/1/2) with explicit SQE flags; synchronous on epoll (`ENOSYS` for manual link). Returns op id or `-1`/errno. | stable (additive) |
| `submit_close_ex(loop i64, fd i64, token u64, deadline_ms i64, sqe_flags u32) -> i64` | `io alloc` | Submit close with explicit SQE flags; fd ownership transfers on successful io_uring submit or immediate epoll close. Returns op id or `-1`/errno. | stable (additive) |
| `submit_write_shutdown_close(loop i64, fd i64, buf i64, len u64, offset u64, how u32, skip_mask u32, token u64, deadline_ms i64) -> i64` | `io alloc` | Submit linked `write -> shutdown -> close` chain (`IOSQE_IO_LINK`); `skip_mask` bits `1`/`2` add `IOSQE_CQE_SKIP_SUCCESS` to write/shutdown (bit `4`+ invalid `EINVAL`). Failure short-circuits later ops with `result -1, error err_chain_cancelled()` (`125`). Same sequential semantics on epoll fallback. Returns chain id or `-1`. | stable (additive) |
| `uring_chain_state(loop i64, chain i64) -> u32` | `io alloc` | Chain state `0` unknown, `1` pending, `2` completed, `3` failed. | stable (additive) |
| `uring_chain_error(loop i64, chain i64) -> i64` | `io alloc` | First failure errno of a chain or `0`. | stable (additive) |
| `uring_chain_failed_index(loop i64, chain i64) -> i64` | `io alloc` | First failed chain member index or `-1`. | stable (additive) |
| `uring_chain_ops/completed/cancelled(loop i64, chain i64) -> u32` | `io alloc` | Chain op count (`3`), completed count and cancelled count (`0` unknown). | stable (additive) |
| `uring_chain_op_id(loop i64, chain i64, index u32) -> i64` | `io alloc` | Op id for chain member `0..2`, or `0` unknown/out of range. | stable (additive) |
| `uring_link_chains(loop i64) -> u64`, `uring_link_chains_completed(loop i64) -> u64`, `uring_link_chains_failed(loop i64) -> u64`, `uring_link_cancelled_ops(loop i64) -> u64` | `io alloc` | Loop-wide chain/cancelled-op counters; `0` invalid/freed loops. | stable (additive) |
| `uring_skip_success_submits(loop i64) -> u64`, `uring_skip_success_errors(loop i64) -> u64` | `io alloc` | Skip-success submissions and reported failure completions; `0` invalid/freed loops. | stable (additive) |
| `uring_link_feature_link() -> u32`, `uring_link_feature_skip_success() -> u32` | `(effects)` | Link capability bits `1`/`2`. | stable (additive) |
| `io_uring_link_probe() -> i64` | `io alloc` | Probe raw ring, shutdown opcode `34` and silent skip-success NOP; `0` or positive errno (`ENOSYS`/`EOPNOTSUPP`). | stable (additive) |
| `io_uring_link_capabilities() -> u64` | `io alloc` | Probe link/skip support mask `3` or `0`. | stable (additive) |
| `io_uring_link_capability_error(feature u32) -> i64` | `io alloc` | Probe feature bit `1`/`2`; `0` supported, `EINVAL` invalid, else positive probe errno. | stable (additive) |
| `uring_set_cqe_skip(loop i64, enabled u32) -> bool` | `io alloc` | Explicit opt-in switch for fire-and-forget `IOSQE_CQE_SKIP_SUCCESS` submissions on epoll/io_uring loops (`enabled` `0`/`1`); `false`/`EINVAL` invalid value, `false`/`EBADF` invalid/freed loop, `false`/`ENOSYS` IOCP. | stable (additive) |
| `uring_cqe_skip_enabled(loop i64) -> bool` | `io alloc` | True when fire-and-forget CQE-skip is enabled on an epoll/io_uring loop; false otherwise. | stable (additive) |
| `uring_cqe_skip_requested(loop i64) -> u64` | `io alloc` | Fire-and-forget CQE-skip submissions requested (accepted + rejected); `0` invalid/freed/IOCP. | stable (additive) |
| `uring_cqe_skip_submitted(loop i64) -> u64` | `io alloc` | Fire-and-forget submissions actually submitted with `IOSQE_CQE_SKIP_SUCCESS`; `0` invalid/freed/IOCP. | stable (additive) |
| `uring_cqe_skip_rejected(loop i64) -> u64` | `io alloc` | Fire-and-forget submissions degraded to normal submissions after skip-flag rejection; `0` invalid/freed/IOCP. | stable (additive) |
| `uring_cqe_skip_error(loop i64) -> i64`, `uring_cqe_skip_last_error(loop i64) -> i64` | `io alloc` | Positive errno recorded for the last CQE-skip rejection/degradation; `0` none or invalid/freed/IOCP. | stable (additive) |
| `io_uring_cqe_skip_probe() -> i64` | `io alloc` | Probe raw ring `IOSQE_CQE_SKIP_SUCCESS` support (silent NOP + timeout CQE check); `0` available or positive errno (`ENOSYS`/`EOPNOTSUPP`). | stable (additive) |
| `submit_nop_cqe_skip(loop i64, token u64, deadline_ms i64) -> i64` | `io alloc` | Fire-and-forget NOP marker with `IOSQE_CQE_SKIP_SUCCESS`; requires the loop switch (`-1`/`ENOSYS` when off); no op/request slot or completion on success; degrades to normal submission with recorded errno; positive submission id or `-1`. | stable (additive) |
| `submit_write_cqe_skip(loop i64, fd i64, buf i64, len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc` | Fire-and-forget write with `IOSQE_CQE_SKIP_SUCCESS`; staged host payload retained until `loop_free`; synchronous on epoll; degrades to normal submission with recorded errno; positive submission id or `-1` (`EBADF`/`EINVAL`/`ENOSYS`/`EAGAIN`). | stable (additive) |
| `submit_close_cqe_skip(loop i64, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc` | Fire-and-forget close with `IOSQE_CQE_SKIP_SUCCESS`; fd ownership transfers on io_uring submission or closes synchronously on epoll; degrades to normal submission with recorded errno; positive submission id or `-1` (`EBADF`/`EINVAL`/`ENOSYS`). | stable (additive) |
| `uring_busy_poll_max_us() -> u32` | `(effects)` | Maximum effective user-space io_uring busy-poll window (`1000` microseconds); larger requested values are clamped and the raw requested value recorded. | stable (additive) |
| `uring_set_busy_poll(loop i64, spin_us i64) -> bool` | `io alloc` | Configure the bounded user-space busy-poll window in microseconds before blocking `poll` waits: `0` disables; values above `uring_busy_poll_max_us()` are clamped and the requested value recorded; negative or `> 4294967295` -> `false`/`EINVAL`; invalid/freed/stale loop -> `false`/`EBADF`; valid epoll/IOCP loop -> `false`/`ENOSYS`. User-space adaptive polling only; no kernel busy-poll privilege or `IORING_SETUP_SQPOLL` claim. | stable (additive) |
| `uring_busy_poll_window(loop i64) -> u32` | `io alloc` | Effective clamped busy-poll window in microseconds (`0` disabled/unset, non-io_uring, invalid/freed). | stable (additive) |
| `uring_busy_poll_requested(loop i64) -> u32` | `io alloc` | Last requested busy-poll window in microseconds before clamping (`0` never set/non-io_uring/invalid/freed). | stable (additive) |
| `uring_busy_poll_spins(loop i64) -> u64` | `io alloc` | Busy-poll windows attempted at `poll` entry (only when a nonzero window is set and the poll would block); `0` disabled/non-io_uring/invalid/freed. | stable (additive) |
| `uring_busy_poll_hits(loop i64) -> u64` | `io alloc` | Busy-poll windows that observed a completion before expiry (skipping the blocking wait); `0` disabled/non-io_uring/invalid/freed. | stable (additive) |
| `uring_busy_poll_misses(loop i64) -> u64` | `io alloc` | Busy-poll windows that expired without a completion and fell through to the normal blocking wait; `0` disabled/non-io_uring/invalid/freed. | stable (additive) |
| `op_begin(loop i64, kind u32, token u64, deadline_ms i64) -> i64` | `io alloc` | Begin a pending operation. `deadline_ms == 0` means no deadline; `> 0` stores `now + deadline_ms * 1_000_000` ns on the monotonic clock; `< 0` or overflow is rejected. Returns positive monotonic per-loop id, or `-1` on invalid/freed/stopped loop, bad deadline, id exhaustion (`2^31 - 1` ops) or table exhaustion (16384 slots). | stable |
| `op_finish(loop i64, op i64, result i64, err i64) -> bool` | `io alloc` | Transition pending -> completed, store `result`/`err`, and append one completion record. `false` if not pending/known or the 4096-record completion queue is full (state stays pending). | stable |
| `op_cancel(loop i64, op i64) -> bool` | `io alloc` | Transition pending -> cancelled without appending a completion. `false` if not pending/known (including completed/cancelled/cross-loop/forged/freed-loop ids). | stable |
| `op_state(loop i64, op i64) -> u32` | `io alloc` | State `0` free/unknown, `1` pending, `2` completed, `3` cancelled. | stable |
| `op_token(loop i64, op i64) -> u64` | `io alloc` | Stored operation token, or `0` when unknown/invalid. Token `0` is valid at the op layer. | stable |
| `op_kind(loop i64, op i64) -> u32` | `io alloc` | Stored operation kind, or `0` when unknown/invalid. | stable |
| `op_result(loop i64, op i64) -> i64` | `io alloc` | Stored result, or `0` when unknown/invalid. | stable |
| `op_error(loop i64, op i64) -> i64` | `io alloc` | Stored error, or `0` when unknown/invalid. | stable |
| `op_set_aux(loop i64, op i64, a0 u64, a1 u64, a2 u64, a3 u64) -> bool` | `io alloc` | Store four `u64` extension fields on a pending operation; `false` if unknown or not pending. | stable |
| `op_aux(loop i64, op i64, idx u64) -> u64` | `io alloc` | Read extension field `idx` (`0..3`); `0` when unknown or `idx > 3`. | stable |
| `op_pending_count(loop i64) -> u64` | `io alloc` | Number of pending operations; `0` for invalid/freed loops. | stable |
| `completion_count(loop i64) -> u64` | `io alloc` | Number of queued completion records (`0..4096`); `0` for invalid/freed loops. | stable |
| `completion_op(loop i64, idx u64) -> i64` | `io alloc` | Completion record operation id at `idx`; `0` for out-of-range index or invalid/freed loop. | stable |
| `completion_token(loop i64, idx u64) -> u64` | `io alloc` | Completion record token at `idx`; `0` out of range/invalid. | stable |
| `completion_kind(loop i64, idx u64) -> u32` | `io alloc` | Completion record kind at `idx`; `0` out of range/invalid. | stable |
| `completion_result(loop i64, idx u64) -> i64` | `io alloc` | Completion record result at `idx`; `0` out of range/invalid. | stable |
| `completion_error(loop i64, idx u64) -> i64` | `io alloc` | Completion record error at `idx`; `0` out of range/invalid. | stable |
| `clear_completions(loop i64) -> u64` | `io alloc` | Drop all queued completion records and return the number cleared; `0` for invalid/freed loops or an empty queue. | stable |
| `event_read() -> u32` | `(effects)` | Constant `1`. | stable |
| `event_write() -> u32` | `(effects)` | Constant `2`. | stable |
| `event_error() -> u32` | `(effects)` | Constant `4`. | stable |
| `event_timer() -> u32` | `(effects)` | Constant `8`. | stable |
| `event_signal() -> u32` | `(effects)` | Constant `16` (signal ready entry). | stable (additive) |
| `signal_kind() -> u32` | `(effects)` | Reserved signal-watch operation kind `4120`. | stable (additive) |
| `signal_start(loop i64, sig i64, token u64, ctx u64) -> i64` | `io alloc` | Register a one-shot POSIX signal watch on the loop thread using the AnLangCode `std.process.signal_watch` self-pipe handler: begins a pending op of kind `4120` (`aux0 = sig`, `aux1 = ctx`, `aux2/aux3 = 0`) and returns its positive op id, or `0` on invalid/freed/stopped loop, invalid/uncatchable (`1..64` excluding `9`/`19`) signal, unsupported backend/self-pipe/pipe-full failure, or op-table/exhaustion failure (partial state rolled back). Delivery completes with `result = sig`, `error = 0`, appends a completion record and a ready entry with `events = 16`, `token = op id`, `ready_result = sig`, `ready_op = op id`. | stable (additive) |
| `signal_stop(loop i64, watch i64) -> bool` | `io alloc` | Cancel a pending signal watch without a completion via `op_cancel` (suppresses delivery even if the signal byte is already in the self-pipe); `false` for invalid/freed loop, non-positive/unknown watch, non-kind-4120 op or terminal watch. Removes the handler when no pending watch remains for that signal. | stable (additive) |
| `signal_count(loop i64) -> u64` | `io alloc` | Number of pending signal-watch operations (`kind == 4120`, state pending); `0` for invalid/freed loops. | stable (additive) |
| `err_timeout() -> i64` | `(effects)` | Stable deadline-expiry error code `110` (`ANIO_ERR_TIMEOUT`). | stable |

### Module `anio.tcp` (`src/anio_tcp.anl`)

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `socket_v4() -> i64` | `io alloc` | Create a non-blocking IPv4 TCP stream socket. Returns fd, or `-1` with `last_errno()` preserved. | stable |
| `listen_v4(ip string, port u32, backlog u32) -> i64` | `io alloc` | Create a socket, set `SO_REUSEADDR`, bind to `ip:port` (`port 0` picks an ephemeral port) and listen. Returns fd; on any failure closes the fd and returns `-1` with `last_errno()` preserved. | stable |
| `local_port(fd i64) -> i64` | `io alloc` | Local IPv4 port in host byte order, or `-1` on error (`last_errno()` preserved). | stable |
| `accept(fd i64) -> i64` | `io alloc` | Accept one connection as a non-blocking, close-on-exec socket. Returns new fd, or `-1` with `last_errno()` preserved (`EAGAIN` when no connection is queued). | stable |
| `connect_start(fd i64, ip string, port u32) -> bool` | `io alloc` | Start a non-blocking IPv4 connect. `true` when connected immediately or when connect is in progress (`EINPROGRESS`); `false` otherwise with `last_errno()` preserved. Completion is observed through `add_fd` write/error readiness. | stable |
| `send(fd i64, data string) -> i64` | `io alloc` | Send all bytes of `data` with `MSG_NOSIGNAL` (retrying `EINTR` in `std.os`). Returns bytes sent, or `-1` with `last_errno()` preserved. | stable |
| `recv(fd i64, max_len u64) -> string` | `io alloc` | Single `recv(2)` up to `min(max_len, 16 MiB)` bytes (retrying `EINTR` in `std.os`). Returns received bytes (possibly empty); empty string on EOF, `EAGAIN` or error with `last_errno()` preserved (check `last_errno()` to distinguish). | stable |
| `shutdown_write(fd i64) -> bool` | `io alloc` | Half-close the write side (`shutdown(fd, SHUT_WR)`); `true` on success, `false` with `last_errno()` preserved. | stable |
| `close(fd i64) -> unit` | `io alloc` | Close the socket fd; return value is ignored (`unit`). | stable |
| `last_errno() -> i64` | `io alloc` | Current thread errno value after a socket helper call. | stable |

### Module `anio.udp` (`src/anio_udp.anl`)

Raw non-blocking IPv4 UDP datagram helpers for connected and unconnected
sockets. Caller owns the `i64` fds and drives them with `add_fd`/`remove_fd`/
`poll`; all functions are `io alloc`. Connected API semantics are unchanged.
Unconnected `sendto`/`recvfrom` delegate to AnLangCode `std.os`
`sendto_v4`/`recvfrom_v4` plus source accessors; multicast helpers validate
arguments and bound state, then delegate to `std.os` `setsockopt_ip_mreq` /
`setsockopt_ip_u8` / `getsockopt_ip_u8` with the `IPPROTO_IP`
`ip_add_membership`/`ip_drop_membership`/`ip_multicast_ttl`/
`ip_multicast_loop` constants, preserving kernel errno on rejection.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `socket_v4() -> i64` | `io alloc` | Create a non-blocking IPv4 UDP datagram socket; fd or `-1`. | stable |
| `bind_v4(fd i64, ip string, port u32) -> bool` | `io alloc` | Bind UDP socket to dotted-quad IPv4 address and port; `false` with errno preserved (`EINVAL` bad IP/port, `EBADF` bad fd). | stable |
| `local_port(fd i64) -> i64` | `io alloc` | Local IPv4 port in host byte order; `-1` on error; `0` for an unbound socket. | stable |
| `connect_peer(fd i64, ip string, port u32) -> bool` | `io alloc` | Connect UDP socket to peer IPv4 address and port; `true` when connect returns 0. | stable |
| `send(fd i64, data string) -> i64` | `io alloc` | Send all bytes on a connected datagram socket; bytes sent or `-1` (errno preserved). | stable |
| `recv(fd i64, max_len u64) -> string` | `io alloc` | Single datagram receive up to `max_len`; empty string on `EAGAIN`/error/zero-length datagram (errno preserved). | stable |
| `sendto(fd i64, data string, ip string, port u32) -> i64` | `io alloc` | Non-blocking unconnected `sendto(2)` to per-datagram `ip:port` (no connect; unbound socket auto-binds; `MSG_DONTWAIT`); bytes sent or `-1` with errno preserved (`EBADF` invalid/closed fd, `EINVAL` invalid IP or port > `65535`, `EAGAIN`); empty data sends an empty datagram and returns `0`. | stable (additive) |
| `recvfrom(fd i64, max_len u64) -> string` | `io alloc` | Single non-blocking unconnected `recvfrom(2)` (`MSG_DONTWAIT`, `EINTR` retry); records successful source IPv4/port; received datagram or empty string on `EAGAIN`/error/zero-length datagram with errno preserved (`EBADF` invalid/closed fd). | stable (additive) |
| `recvfrom_peer_ip() -> string` | `io alloc` | Dotted-quad IPv4 source of the most recent successful `recvfrom` on this thread, or `""`. | stable (additive) |
| `recvfrom_peer_port() -> i64` | `io alloc` | Host byte order source port of the most recent successful `recvfrom` on this thread, or `-1`. | stable (additive) |
| `set_membership_v4(fd i64, group string, iface_addr string, join bool) -> bool` | `io alloc` | Join/leave IPv4 multicast group on a bound socket via `IPPROTO_IP` `IP_ADD_MEMBERSHIP`/`IP_DROP_MEMBERSHIP` (`setsockopt_ip_mreq`); validates fd (`EBADF`), group `224.0.0.0/4` (`EINVAL`), interface IPv4 (`EINVAL`) and bound state (`EINVAL`) before the syscall so failures leave state unchanged; `false` preserves kernel errno (duplicate join `EADDRINUSE`, leave non-member `EADDRNOTAVAIL`, `ENOSYS` on non-Linux). | stable (additive) |
| `join_membership_v4(fd i64, group string, iface_addr string) -> bool` | `io alloc` | `set_membership_v4(..., true)`; same validation and kernel errno rules. | stable (additive) |
| `leave_membership_v4(fd i64, group string, iface_addr string) -> bool` | `io alloc` | `set_membership_v4(..., false)`; same validation and kernel errno rules. | stable (additive) |
| `set_multicast_ttl(fd i64, ttl u32) -> bool` | `io alloc` | Set IPv4 multicast TTL via `IPPROTO_IP` `IP_MULTICAST_TTL` (`setsockopt_ip_u8`); validates fd (`EBADF`), `ttl <= 255` (`EINVAL`) and bound state (`EINVAL`) before the syscall; `false` preserves errno and leaves state unchanged. | stable (additive) |
| `set_multicast_loop(fd i64, enabled bool) -> bool` | `io alloc` | Enable/disable IPv4 multicast loopback via `IPPROTO_IP` `IP_MULTICAST_LOOP` (`setsockopt_ip_u8`); validates fd (`EBADF`) and bound state (`EINVAL`) before the syscall; `false` preserves errno. | stable (additive) |
| `get_multicast_ttl(fd i64) -> i64` | `io alloc` | Read back outgoing IPv4 multicast TTL via `IPPROTO_IP` `IP_MULTICAST_TTL` (`getsockopt_ip_u8`): `0..255`, or `-1` with `last_errno()` preserved (`EBADF` invalid/closed fd, `EINVAL` unbound socket, `ENOSYS` on non-Linux). | stable (additive) |
| `get_multicast_loop(fd i64) -> i64` | `io alloc` | Read back IPv4 multicast loopback state via `IPPROTO_IP` `IP_MULTICAST_LOOP` (`getsockopt_ip_u8`): `0` disabled, `1` enabled (Linux normalizes nonzero to `1`), or `-1` with `last_errno()` preserved (`EBADF` invalid/closed fd, `EINVAL` unbound socket, `ENOSYS` on non-Linux). | stable (additive) |
| `last_errno() -> i64` | `io alloc` | Current thread errno value after a socket helper call. | stable |
| `set_reuseaddr(fd i64) -> bool` | `io alloc` | Set `SO_REUSEADDR`; `true` on success. | stable |
| `close(fd i64) -> unit` | `io alloc` | Close the socket fd; return value ignored. | stable |
| `listen_new_v4(ip string, port u32) -> i64` | `io alloc` | Create and bind an IPv4 UDP socket; fd or `-1` after closing on failure (`port 0` ephemeral). | stable |

### Module `anio.op_tcp` (`src/anio_op_tcp.anl`)

Operation-submitting IPv4 TCP helpers built on the `anio` op model. Caller
owns fds; each pending op holds one fd registration with the op id as epoll
token; completion/cancel/expiry unregisters the fd and frees owned buffers.
See [OP_TCP.md](OP_TCP.md) for full semantics and limits.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `kind_connect() -> u32` | `(effects)` | Kind `4097`. | stable |
| `kind_accept() -> u32` | `(effects)` | Kind `4098`. | stable |
| `kind_recv() -> u32` | `(effects)` | Kind `4099`. | stable |
| `kind_send() -> u32` | `(effects)` | Kind `4100`. | stable |
| `submit_connect(loop i64, fd i64, ip string, port u32, token u64, deadline_ms i64) -> i64` | `io alloc` | Begin non-blocking IPv4 connect op. Returns positive op id or `-1` on invalid/freed/stopped loop, bad deadline or exhaustion. Completion `result 0, error 0` on success; `result -1, error errno` on failure. | stable |
| `submit_accept(loop i64, listener_fd i64, token u64, deadline_ms i64) -> i64` | `io alloc` | Submit accept op. Completion `result == accepted fd (>0), error 0` or `result -1, error errno`. | stable |
| `submit_recv(loop i64, fd i64, max_len u64, token u64, deadline_ms i64) -> i64` | `io alloc` | Submit single receive up to `min(max_len, 16 MiB)`. Completion `result = bytes received, error 0`; EOF `result 0, error 0`; error `result -1, error errno`; bytes fetched with `op_data`. `max_len 0` completes immediately `(0,0)`. | stable |
| `submit_send(loop i64, fd i64, data string, token u64, deadline_ms i64) -> i64` | `io alloc` | Copy `data` and submit send op. Completion `result = bytes sent, error 0`; partial sends advance progress and stay pending; error `result = bytes sent so far, error errno`. Empty `data` completes immediately `(0,0)`. | stable |
| `op_data(loop i64, op i64) -> string` | `io alloc` | Owned copy of received bytes for a completed recv op; `""` when unknown/stale/pending/cancelled/timed out/error. | stable |

### Module `anio.worker` (`src/anio_worker.anl`)

Helpers for driving one loop per `std.thread` worker. Each worker thread owns
and mutates its own loop; cross-thread interaction uses `loop_post`,
`loop_post_cancel`, `loop_post_stop` or `loop_wake`/`loop_stop`/`loop_shutdown`.
All three functions have effects `io alloc`.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `run_until_stopped(loop i64, timeout_ms i64) -> i64` | `io alloc` | Poll the loop (each `poll` waits up to `timeout_ms`) until `loop_stopped` is true; returns `0` when stopped, `-1` on invalid/freed loop or poll error. | stable (additive) |
| `poll_bounded(loop i64, max_polls u64, timeout_ms i64) -> i64` | `io alloc` | Run at most `max_polls` `poll` iterations, stopping early when `loop_stopped` is true or poll returns an error; returns summed ready-event count, or `-1` on invalid/freed loop or poll error. | stable (additive) |
| `shutdown(loop i64) -> u64` | `io alloc` | Call `loop_shutdown` (cancel pending ops, clear timers, stop and wake); returns cancelled op count. | stable (additive) |

### Module `anio.signal` (`src/anio_signal.anl`)

POSIX signal-to-loop facade over the `anio` signal-watch operations. Watches are
one-shot; callbacks in `dispatch` are invoked on the loop thread immediately
after `poll` for that poll's signal ready entries.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `kind() -> u32` | `(effects)` | Reserved operation kind `4120`. | stable (additive) |
| `event_signal() -> u32` | `(effects)` | Signal ready-event bit `16`. | stable (additive) |
| `sig_int() -> i64` / `sig_term() -> i64` / `sig_usr1() -> i64` | `(effects)` | Linux/POSIX signal numbers `2` / `15` / `10`. | stable (additive) |
| `start(loop i64, sig i64, token u64, ctx u64) -> i64` | `io alloc` | Forward to `signal_start`; returns watch op id or `0`. `ctx` is stored in op `aux1` and passed to callbacks. | stable (additive) |
| `stop(loop i64, watch i64) -> bool` | `io alloc` | Forward to `signal_stop` (cancel without completion). | stable (additive) |
| `cancel(loop i64, watch i64) -> bool` | `io alloc` | Alias of `stop`. | stable (additive) |
| `count(loop i64) -> u64` | `io alloc` | Forward to `signal_count`. | stable (additive) |
| `dispatch(loop i64, cb (fn (params i64 u64) (ret unit) (effects io alloc task abort))) -> u64` | `io alloc task abort` | For each ready entry from the last `poll` with the signal event bit (`16`), read `sig = ready_result`, `ctx = op_aux(loop, ready_op, 1)`, invoke `cb(sig, ctx)` on the loop thread and return the number of callbacks invoked. Call immediately after `poll` on the loop thread. | stable (additive) |

### Module `anio.dns` (`src/anio_dns.anl`)

DNS wire builder/parser with EDNS(0) OPT requests and response OPT/extended-
rcode parsing, multi-nameserver resolver configuration (including EDNS payload
and TCP-fallback toggles), bounded TTL/LRU cache with optional negative caching
and async connected-UDP query helpers (fallback/retry, TC=1 DNS-over-TCP retry
via `anio.dns_tcp`, CNAME following, cache integration). All result/response
values are immutable strings or opaque handles; malformed or out-of-bounds
wire packets return `0`. See [API.md](API.md) for the full description and
limits.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `qtype_a() -> u16` / `qtype_aaaa() -> u16` / `qtype_cname() -> u16` / `qclass_in() -> u16` | `(effects)` | Constants `1`/`28`/`5`/`1`. | stable (additive) |
| `rcode_noerror/formerr/servfail/nxdomain/notimp/refused() -> u16` | `(effects)` | Constants `0..5`. | stable (additive) |
| `kind_query() -> u32` | `(effects)` | Operation kind `4101` used by `submit_query`. | stable (additive) |
| `max_udp_packet() -> u64` | `(effects)` | Maximum receive payload `65535`. | stable (additive) |
| `edns_default_payload() -> u16` / `edns_min_payload() -> u16` / `edns_max_payload() -> u16` | `(effects)` | EDNS(0) UDP payload constants `1232`/`512`/`65535`. | stable (additive) |
| `tcp_max_response() -> u64` / `tcp_err_timeout() -> i64` / `tcp_err_protocol() -> i64` / `tcp_err_closed() -> i64` / `tcp_err_too_large() -> i64` | `(effects)` | DNS-over-TCP limits/error codes `65535`/`110`/`100101`/`100102`/`100103`. | stable (additive) |
| `resolver_max_nameservers() -> u64` / `resolver_default_attempts() -> u64` / `resolver_max_attempts() -> u64` / `resolver_max_timeout_ms() -> i64` | `(effects)` | Limits/defaults `8` nameservers, `2` attempts, `8` attempts, `600000` ms. | stable (additive) |
| `cache_max_negative_ttl() -> u64` / `cache_entry_positive() -> u64` / `cache_entry_negative() -> u64` | `(effects)` | Limits/kinds `86400` s, `1` positive, `2` negative. | stable (additive) |
| `build_query(id u16, host string, qtype u16) -> string` | `alloc` | Build recursive query without EDNS(0) for A/AAAA/CNAME, class IN; returns `""` for invalid host/label or other qtype. | stable (additive) |
| `build_query_edns(id u16, host string, qtype u16, payload_size u16) -> string` | `alloc` | Build recursive query plus EDNS(0) OPT pseudo-RR (ARCOUNT=1, type 41, CLASS=`payload_size`, TTL 0, RDLENGTH 0); payload must be `512..65535`; `""` otherwise. | stable (additive) |
| `parse_response(packet string) -> i64` | `alloc` | Parse response into result handle or `0` on malformed input (packet >65535 bytes, short header, QR=0, >16 questions, >512 answers/authority/additional records, bad/looping/self/out-of-range compression pointers, length/record mismatch); exposes header, combined rcode, TC, question, A/AAAA/CNAME answers with TTLs and additional-section EDNS(0) OPT fields. | stable (additive) |
| `result_valid(h i64) -> bool` / `result_free(h i64) -> unit` | `alloc` | Validate/check and release a result handle; invalid/freed-safe no-op/false; double use after free is unsupported. | stable (additive) |
| `result_id/result_flags(h i64) -> u64` | `alloc` | Header fields; `0` for invalid handle. | stable (additive) |
| `result_rcode(h i64) -> u64` | `alloc` | Response rcode combined with EDNS(0) extended-rcode high byte (`(ext << 4) | low4`) when present; `0` for invalid handle. | stable (additive) |
| `result_extended_rcode(h i64) -> u64` | `alloc` | Combined 12-bit response rcode (same as `result_rcode`); `0` invalid. | stable (additive) |
| `result_edns_present(h i64) -> bool` | `alloc` | True when an EDNS(0) OPT record was parsed from the additional section; `false` invalid. | stable (additive) |
| `result_edns_payload/result_edns_version/result_edns_ext_rcode/result_edns_flags(h i64) -> u64` | `alloc` | OPT CLASS, version byte, extended-rcode high byte and low-16-bit flags; `0` absent/invalid. | stable (additive) |
| `result_edns_do(h i64) -> bool` | `alloc` | EDNS DNSSEC OK (DO) flag (`0x8000`); `false` absent/invalid. | stable (additive) |
| `result_truncated(h i64) -> bool` | `alloc` | TC flag; `false` for invalid. | stable (additive) |
| `result_question_count/result_question_type/result_question_class(h i64) -> u64` | `alloc` | Question section metadata; `0` for invalid. | stable (additive) |
| `result_question_name(h i64) -> string` | `alloc` | Decoded first question name or `""`. | stable (additive) |
| `result_answer_count(h i64) -> u64` | `alloc` | Number of parsed answers. | stable (additive) |
| `result_answer_owner(h i64, idx u64) -> string` | `alloc` | Decoded owner name or `""` out of range/invalid. | stable (additive) |
| `result_answer_type/result_answer_class/result_answer_ttl(h i64, idx u64) -> u64` | `alloc` | Answer type/class/TTL or `0`. | stable (additive) |
| `result_answer_rdata(h i64, idx u64) -> string` | `alloc` | Raw rdata (A 4 bytes, AAAA 16 bytes), decoded CNAME name, or raw bytes; `""` when empty/invalid. | stable (additive) |
| `result_answer_ipv4(h i64, idx u64) -> string` | `alloc` | Dotted-decimal IPv4 for A records, else `""`. | stable (additive) |
| `result_answer_ipv6(h i64, idx u64) -> string` | `alloc` | RFC 5952 IPv6 text for AAAA records, else `""`. | stable (additive) |
| `result_answer_cname(h i64, idx u64) -> string` | `alloc` | Decoded CNAME target, else `""`. | stable (additive) |
| `result_min_ttl(h i64) -> u64` | `alloc` | Minimum answer TTL, `0` when no answers/invalid. | stable (additive) |
| `resolver_new(ip string, port u32) -> i64` | `alloc` | Create resolver config with one valid dotted-quad IPv4 nameserver and port `0..65535` (defaults: 2 attempts, timeout 0, rotate off, EDNS(0) on with payload `1232`, TCP fallback on); `0` otherwise. | stable (additive) |
| `resolver_nameserver_count(h i64) -> u64` / `resolver_nameserver_ip(h i64, idx u64) -> string` / `resolver_nameserver_port(h i64, idx u64) -> u32` | `alloc` | Nameserver introspection (`0`/`""`/`0` invalid handle or index). | stable (additive) |
| `resolver_add_nameserver(h i64, ip string, port u32) -> bool` | `alloc` | Append IPv4 nameserver (max 8; rejects invalid, duplicate and full); `false` on failure. | stable (additive) |
| `resolver_set_attempts(h i64, attempts u64) -> bool` / `resolver_attempts(h i64) -> u64` | `alloc` | Set/read attempt rounds `1..8` (default 2); `false`/`0` invalid. | stable (additive) |
| `resolver_set_timeout_ms(h i64, timeout_ms i64) -> bool` / `resolver_timeout_ms(h i64) -> i64` | `alloc` | Set/read per-attempt timeout (`0` = caller timeout, max `600000`); rejects negative/too-large. | stable (additive) |
| `resolver_set_rotate(h i64, enabled bool) -> bool` / `resolver_rotate(h i64) -> bool` | `alloc` | Enable/read rotating start nameserver per resolve call. | stable (additive) |
| `resolver_edns_enabled(h i64) -> bool` / `resolver_set_edns(h i64, enabled bool) -> bool` | `alloc` | Read/enable EDNS(0) OPT records on resolver queries (default true); invalid handle `false`. | stable (additive) |
| `resolver_edns_payload(h i64) -> u16` / `resolver_set_edns_payload(h i64, payload u16) -> bool` | `alloc` | Read/set advertised EDNS payload `512..65535` (default `1232`); invalid/out-of-range `false`/`0`. | stable (additive) |
| `resolver_tcp_fallback(h i64) -> bool` / `resolver_set_tcp_fallback(h i64, enabled bool) -> bool` | `alloc` | Read/enable TC=1 DNS-over-TCP retry (default true); invalid handle `false`. | stable (additive) |
| `resolver_ip(h i64) -> string` / `resolver_port(h i64) -> u32` / `resolver_free(h i64) -> unit` | `alloc` | First-nameserver accessors (`""`/`0` invalid) and release. | stable (additive) |
| `resolver_parse_text(text string) -> i64` | `alloc` | Parse resolv.conf text: all valid IPv4 `nameserver` entries (port 53, max 8, duplicates ignored) plus `options` `attempts:1..8`, `timeout:1..600` and `rotate`; `0` when none. | stable (additive) |
| `resolver_load(path string) -> i64` | `io alloc` | Read file (max 64 KiB) and parse as resolv.conf; `0` on failure/no nameserver. | stable (additive) |
| `resolver_load_default() -> i64` | `io alloc` | `resolver_load("/etc/resolv.conf")`. | stable (additive) |
| `cache_new(capacity u64) -> i64` | `alloc` | Create cache capacity `1..64`; `0` otherwise. | stable (additive) |
| `cache_free(h i64) -> unit` | `alloc` | Release cache handle. | stable (additive) |
| `cache_count(h i64) -> u64` / `cache_capacity(h i64) -> u64` | `alloc` | Live entry count/capacity; `0` invalid. | stable (additive) |
| `cache_clear(h i64) -> unit` | `alloc` | Drop all entries. | stable (additive) |
| `cache_set_negative_ttl(h i64, ttl_s u64) -> bool` / `cache_negative_ttl(h i64) -> u64` | `alloc` | Configure/read negative-cache TTL (`0` disables, max `86400`); `false`/`0` invalid or out of range. | stable (additive) |
| `cache_put(h i64, host string, qtype u16, response string, ttl_s u64, now_ns u64) -> bool` | `alloc` | Insert/update normalised host key as positive entry with expiry `now_ns+ttl_s*1e9`; reuses an expired slot, then a free slot, then evicts LRU; rejects invalid handles, empty/long host (>256) or response (>2048). | stable (additive) |
| `cache_put_negative(h i64, host string, qtype u16, response string, ttl_s u64, now_ns u64) -> bool` | `alloc` | Insert negative entry when negative caching is enabled; TTL is min(`ttl_s`, configured) with `ttl_s == 0` using configured TTL; `false` disabled/invalid. | stable (additive) |
| `cache_get(h i64, host string, qtype u16, now_ns u64) -> string` | `alloc` | Cached response if live at `now_ns` (touches LRU, drops expired), else `""`. | stable (additive) |
| `cache_entry_kind(h i64, host string, qtype u16, now_ns u64) -> u64` | `alloc` | `0` miss/expired, `1` positive, `2` negative. | stable (additive) |
| `cache_purge_expired(h i64, now_ns u64) -> u64` | `alloc` | Drop entries expired at `now_ns`, return removed count. | stable (additive) |
| `cache_live_count(h i64, now_ns u64) -> u64` | `alloc` | Entries live at `now_ns` (positive and negative). | stable (additive) |
| `cache_ttl(h i64, host string, qtype u16, now_ns u64) -> i64` | `alloc` | Remaining whole seconds or `-1`. | stable (additive) |
| `cache_remove(h i64, host string, qtype u16) -> bool` | `alloc` | Remove matching entry; `true` when removed. | stable (additive) |
| `submit_query(loop i64, resolver_ip string, resolver_port u32, host string, qtype u16, token u64, timeout_ms i64) -> i64` | `io alloc` | Begin kind-4101 op with op deadline, build non-EDNS query (transaction id = op id low 16 bits), create/connect UDP socket, send query, register read readiness with token = op id and action `aux3=5`; return positive op id or `-1` on validation/setup failure. Completion/expiry/cancel closes the owned fd and frees the receive buffer. | stable (additive) |
| `submit_query_edns(loop i64, resolver_ip string, resolver_port u32, host string, qtype u16, token u64, timeout_ms i64, payload_size u16) -> i64` | `io alloc` | Same as `submit_query` with an EDNS(0) OPT record advertising `payload_size` (`512..65535`); `-1` on invalid payload/setup failure. | stable (additive) |
| `submit_query_with(loop i64, resolver i64, host string, qtype u16, token u64, timeout_ms i64) -> i64` | `io alloc` | `submit_query` using nameserver 0 of a resolver config handle and applying its EDNS setting; `-1` invalid resolver. | stable (additive) |
| `submit_query_with_index(loop i64, resolver i64, idx u64, host string, qtype u16, token u64, timeout_ms i64) -> i64` | `io alloc` | `submit_query` using nameserver `idx` and applying resolver EDNS setting; `-1` invalid resolver or out-of-range index. | stable (additive) |
| `op_response(loop i64, op i64) -> string` | `io alloc` | Raw response bytes for completed successful query op; `""` otherwise. | stable (additive) |
| `take_result(loop i64, op i64) -> i64` | `io alloc` | Parse completed response, verify id == query id, return result handle; `0` on pending/error/timeout/cancel/malformed/id mismatch. | stable (additive) |
| `resolve(loop i64, resolver_ip string, resolver_port u32, host string, qtype u16, timeout_ms i64) -> i64` | `io alloc` | Submit with default EDNS payload `1232` and TC=1 TCP retry, poll until terminal, verify transaction id and return parsed result; `0` on failure with `last_errno()` mapped; leaves completion record queued. | stable (additive) |
| `resolve_with(loop i64, resolver i64, host string, qtype u16, timeout_ms i64) -> i64` | `io alloc` | Apply resolver EDNS/TCP-fallback settings, try up to `attempts` rounds over configured nameservers (rotated start when enabled) with resolver or argument per-attempt timeout; accepts NOERROR/NXDOMAIN, retries timeout/transport/malformed/SERVFAIL/other rcodes; returns parsed result (last reply if all fail) or `0` with `last_errno()` mapped. | stable (additive) |
| `query_tcp(loop i64, ip string, port u32, query_packet string, timeout_ms i64) -> string` | `io alloc` | Forwarder to `anio.dns_tcp.query_tcp`: one length-prefixed DNS-over-TCP exchange with deadlines, 65535 cap and connection close; raw response body or `""` with `last_errno()` set. | stable (additive) |
| `tcp_error_name(code i64) -> string` | `(effects)` | Stable name for mapped DNS-over-TCP codes (`success`, `timeout`, `connection_refused`, `tcp_protocol`, `tcp_peer_closed`, `tcp_response_too_large`, ...). | stable (additive) |
| `resolve_follow(loop i64, resolver i64, host string, qtype u16, timeout_ms i64, max_hops u64) -> i64` | `io alloc` | Resolve A/AAAA following CNAME answer chains up to `max_hops` (`0` = 8, >16 invalid); returns final/non-NOERROR result or `0` on loop/self-target/hop limit/error. | stable (additive) |
| `resolve_with_cache(loop i64, resolver i64, cache i64, host string, qtype u16, timeout_ms i64, now_ns u64) -> i64` | `io alloc` | Return live cached result or perform query; caches non-truncated NOERROR answers with `result_min_ttl` and NOERROR NODATA/NXDOMAIN with `cache_negative_ttl` when enabled; `now_ns` drives expiry; `0` invalid handles/failure. | stable (additive) |
| `last_errno() -> i64` | `io alloc` | Last socket/DNS-over-TCP helper errno, including mapped DNS-over-TCP codes. | stable (additive) |

### Module `anio.dns_tcp` (`src/anio_dns_tcp.anl`)

DNS-over-TCP single-query transport using `anio.op_tcp` connect/send/recv
action ops (`kinds 4097..4100`), per-op deadlines, 2-byte big-endian length
prefix, response cap 65535, connection close and `last_errno()` mapping. Works
on epoll, io_uring and `ANIO_IO_URING_DISABLE=1` fallback loops.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `max_response() -> u64` | `(effects)` | Maximum DNS-over-TCP message size from the 2-byte length prefix (`65535`). | stable (additive) |
| `err_timeout() -> i64` | `(effects)` | Timeout error `110` (matches `anio.err_timeout()`). | stable (additive) |
| `err_protocol() -> i64` | `(effects)` | Framing error `100101` (short/truncated prefix, zero-length frame, short body). | stable (additive) |
| `err_closed() -> i64` | `(effects)` | Peer closed before sending any response byte (`100102`). | stable (additive) |
| `err_too_large() -> i64` | `(effects)` | Query/response exceeds the 65535-byte framing limit (`100103`). | stable (additive) |
| `map_error(code i64) -> i64` | `(effects)` | Normalize failure code: `0` ok, `110` timeout, positive OS/protocol errno preserved, non-positive becomes `EIO`. | stable (additive) |
| `error_name(code i64) -> string` | `(effects)` | Stable name (`success`, `timeout`, `connection_refused`, `connection_reset`, `broken_pipe`, `invalid_argument`, `io_failed`, `tcp_protocol`, `tcp_peer_closed`, `tcp_response_too_large`, ...). | stable (additive) |
| `query_tcp(loop i64, ip string, port u32, query_packet string, timeout_ms i64) -> string` | `io alloc` | Send one length-prefixed query to an IPv4 nameserver, read one length-prefixed response (cap 65535), verify framing and close; raw body or `""` with `last_errno()` mapped. Empty query/port >65535 -> `EINVAL`; query >65535 -> `err_too_large`; `timeout_ms == 0` means no deadline. | stable (additive) |

### Module `anio.tls` (`src/anio_tls.anl`)

Asynchronous TLS transport over a caller-owned non-blocking TCP fd, wrapping
AnLangCode `std.tls` stepwise memory-BIO handles. Imports `anio.anl`,
`std/os.anl`, `std/errno.anl` and `std/tls.anl`. Op kinds `4110` handshake,
`4111` read, `4112` write; pending ops use action `aux3 = 6` (`aux0 = fd`,
`aux1` op-owned ciphertext/protocol output buffer, `aux2` connection handle).
The loop never executes TLS I/O or closes the caller fd: ready entries remain
visible with token = op id for `anio.tls.step()` after `poll()`, while
finish/cancel/expiry unregister the fd and free `aux1`. One pending op per
connection; write data capped at 1 MiB; Linux epoll (`loop_backend == 1`) only.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `kind_handshake() -> u32` / `kind_read() -> u32` / `kind_write() -> u32` | `(effects)` | Op kinds `4110`/`4111`/`4112`. | stable (additive) |
| `state_init/handshaking/established/peer_closed/closed/failed/invalid() -> u64` | `(effects)` | State constants `0`/`1`/`2`/`3`/`4`/`5`/`255`. | stable (additive) |
| `err_tls_invalid() -> i64` / `err_tls_unavailable() -> i64` / `err_tls_tcp() -> i64` / `err_tls_handshake() -> i64` / `err_tls_verify() -> i64` / `err_tls_timeout() -> i64` / `err_tls_peer_closed() -> i64` / `err_tls_io() -> i64` / `err_tls_closed() -> i64` | `(effects)` | Error codes `100001`/`100002`/`100003`/`100004`/`100005`/`110`/`100007`/`100008`/`100009`. `err_tls_timeout()` aliases `anio.err_timeout()`. | stable (additive) |
| `client_new(loop i64, fd i64, host string, ca_file string, verify bool, alpn string) -> i64` | `io alloc` | Create a stepwise TLS client over caller-owned non-blocking `fd` (SNI and hostname verification when `verify`; comma-separated strict ALPN when non-empty). Returns positive connection handle, or `0` on invalid loop/fd or provider failure (raw `std.tls` code via `provider_last_error()`; 2 runtime_unavailable, 5 verify_failed). | stable (additive) |
| `client_new_ticket(loop i64, fd i64, host string, ca_file string, verify bool, alpn string, ticket string) -> i64` | `io alloc` | `client_new` plus `session_set(ticket)` before the first handshake step; `0` on failure. | stable (additive) |
| `server_ctx_new(cert_file string, key_file string, alpn string) -> i64` | `io alloc` | Create a shared stepwise TLS server context from PEM cert/key files and ALPN list; `0` on failure. | stable (additive) |
| `server_ctx_free(ctx i64) -> unit` | `io alloc` | Release a server context handle (live connections keep a reference). | stable (additive) |
| `server_ctx_add_sni(ctx i64, hostname string, cert_file string, key_file string) -> bool` | `io alloc` | Register an SNI certificate/key override before `server_new`. | stable (additive) |
| `server_ctx_set_client_ca(ctx i64, ca_file string, require bool) -> bool` | `io alloc` | Request/verify client certificates against a CA PEM file. | stable (additive) |
| `server_new(loop i64, fd i64, ctx i64) -> i64` | `io alloc` | Create a stepwise TLS server connection over caller-owned `fd`; connection handle or `0`. | stable (additive) |
| `handshake_start(loop i64, conn i64, token u64, deadline_ms i64) -> i64` | `io alloc` | Begin handshake op on a `state_init` connection; positive op id or `-1` on invalid conn/loop, busy connection or bad deadline. Completion `result 0, error 0` on success; `-1` plus mapped error on failure; deadline expiry `result 0, error 110`. | stable (additive) |
| `write_start(loop i64, conn i64, data string, token u64, deadline_ms i64) -> i64` | `io alloc` | Encrypt `data` (up to 1 MiB) and queue ciphertext; partial writes and `EAGAIN` keep the op pending with write interest. Completion `result str.len(data), error 0` or `-1` with mapped error; deadline expiry `0`/`110`. Wrong-state/wrong-size complete inline `-1` with `err_tls_invalid()`/`err_tls_closed()`. | stable (additive) |
| `read_start(loop i64, conn i64, max_len u64, token u64, deadline_ms i64) -> i64` | `io alloc` | Read up to `max_len` decrypted application bytes; extra decrypted bytes remain buffered for later reads. Completion `result bytes, error 0`; peer `close_notify`/EOF `result 0, error 0` with `state_peer_closed`; failure `-1` with mapped error; `max_len == 0` completes immediately `(0,0)`; deadline expiry `0`/`110`. | stable (additive) |
| `step(loop i64, conn i64) -> i64` | `io alloc` | Drive the pending op with non-blocking fd I/O after `poll()`: returns `1` pending, `0` idle/completed/finalized (including timeout/cancel cleanup), `-1` invalid handle/loop. | stable (additive) |
| `cancel(loop i64, conn i64) -> bool` | `io alloc` | Cancel pending op without a completion (`op_state 3`), abort connection (`state_closed`) and release the provider TLS handle; `false` when idle/invalid/already terminal. | stable (additive) |
| `close(loop i64, conn i64) -> unit` | `io alloc` | Cancel any pending op, unregister fd, release TLS state and free conn buffers/handle; idempotent, never closes the caller-owned fd. | stable (additive) |
| `op_data(loop i64, op i64) -> string` | `io alloc` | Owned copy of plaintext for a completed successful read op; `""` for pending/cancelled/timed-out/error/unknown or after the next read op on the connection/`close`. | stable (additive) |
| `conn_state(conn i64) -> u64` / `pending_op(conn i64) -> i64` / `fd(conn i64) -> i64` | `alloc` | Connection state (or `state_invalid()`), active op id (or `0`) and caller-owned fd (or `-1`) for invalid handles. | stable (additive) |
| `last_error(conn i64) -> i64` | `alloc` | Last op error stored on the connection (`0` if none). | stable (additive) |
| `partial_writes(conn i64) -> u64` / `would_block_count(conn i64) -> u64` | `alloc` | Partial ciphertext send bursts and `EAGAIN`/`EWOULDBLOCK`/`EINTR` fallback event counters. | stable (additive) |
| `provider_last_error() -> i64` | `io alloc` | Raw `std.tls.last_error()` provider code after the last provider call (`0` ok, `1` invalid, `2` unavailable, `3` tcp, `4` handshake, `5` verify, `6` timeout, `7` peer_closed, `8` io). | stable (additive) |
| `error_name(code i64) -> string` | `(effects)` | Name for an `anio.tls` op error code (`ok`, `timeout`, `tls_invalid_argument`, `tls_runtime_unavailable`, `tls_tcp_failed`, `tls_handshake_failed`, `tls_verify_failed`, `tls_peer_closed`, `tls_io_failed`, `tls_closed`, `unknown`). | stable (additive) |
| `version(conn i64) -> string` / `cipher(conn i64) -> string` / `alpn_selected(conn i64) -> string` / `sni(conn i64) -> string` | `io alloc` | Negotiated/peer metadata via `std.tls`; `""` for invalid/closed handles. | stable (additive) |
| `peer_cert_subject(conn i64) -> string` / `peer_cert_cn(conn i64) -> string` | `io alloc` | Peer certificate names; `""` for invalid/closed handles. | stable (additive) |
| `peer_cert_verified(conn i64) -> bool` / `session_reused(conn i64) -> bool` | `io alloc` | Provider verification/resumption flags; `false` for invalid/closed handles. | stable (additive) |
| `session_ticket(conn i64) -> string` | `io alloc` | Serialized session ticket for resumption; `""` if invalid/closed/unavailable. | stable (additive) |
| `session_set(conn i64, ticket string) -> bool` | `io alloc` | Offer a saved ticket before `handshake_start`; `false` for invalid/closed/non-init/busy/malformed. | stable (additive) |

Dependency note: `anio.tls` is the only anio module that imports `std.tls`
(the dependency remains `std.os`/`std.tls` ← `anio.tls` ← callers; the core
`anio` loop module does not import `std.tls`). Existing `anio`,
`anio.tcp`, `anio.op_tcp`, `anio.udp`, `anio.pipe` and `anio.dns` APIs are
unchanged. The minimal missing `std.tls` primitive is a stepwise
`close_notify`/`shutdown_step` output; local `close()` is therefore a teardown
without a TLS `close_notify` record (peer `close_notify` is recognized on read).

### Module `anio.uring` (`src/anio_uring.anl`)

Public facade for provider selection, probing, io_uring operations and
completion-queue observability, plus forwarders for the multishot/provided-
buffer operations and the link-chain / `IOSQE_CQE_SKIP_SUCCESS` helpers. Every
function is `stable (additive)`; all are `(effects io alloc)` except
`provider_*` constants `(effects)`. The full Phase 2 opt-in io_uring surface
remains exported by module `anio`; `anio.uring` forwards the multishot and
link-chain subsets under short names.

| Signature | Semantics and failure rules |
| --- | --- |
| `provider_auto/epoll/iocp/io_uring() -> u32` | Pure provider ids `0/1/2/3`. |
| `probe_raw() -> i64` | Raw `io_uring_setup`/`io_uring_enter`/`io_uring_register` probe: `0` available or positive OS errno (`ENOSYS` when `ANIO_IO_URING_DISABLE=1`). |
| `probe() -> i64` | Full availability (raw probe plus mapped ring init/destroy): `0` or positive errno. |
| `available() -> bool` | `true` when `probe() == 0`. |
| `loop_new_io_uring() -> i64` | Loop requesting io_uring; on setup failure falls back to epoll and records fallback errno. |
| `loop_new_with_backend(backend u32) -> i64` | Forwarder to module `anio`. |
| `loop_fallback_error(loop) -> i64` | Forwarder to module `anio`. |
| `loop_provider_requested(loop) -> u32` | Forwarder to module `anio`. |
| `submit_read(loop, fd, buf, len, offset, token, deadline_ms) -> i64` | Forwarder to module `anio` io_uring zero-copy read. |
| `submit_write(loop, fd, buf, len, offset, token, deadline_ms) -> i64` | Forwarder to module `anio` io_uring zero-copy write. |
| `submit_accept(loop, fd, token, deadline_ms) -> i64` | Forwarder to module `anio` accept (IOCP/io_uring by backend). |
| `submit_connect(loop, fd, ip, port, token, deadline_ms) -> i64` | Forwarder to module `anio` connect (IOCP/io_uring by backend). |
| `submit_poll(loop, fd, events, token, deadline_ms) -> i64` | Forwarder to module `anio` `POLL_ADD` op. |
| `submit_close(loop, fd, token, deadline_ms) -> i64` | Forwarder to module `anio` `CLOSE` op (fd ownership transfers on submission). |
| `submit_timeout(loop, timeout_ms, token) -> i64` | Forwarder to module `anio` kernel timeout op. |
| `submit_recv(loop, fd, max_len, token, deadline_ms) -> i64` | Forwarder to module `anio` legacy ring-owned recv. |
| `submit_send(loop, fd, data, token, deadline_ms) -> i64` | Forwarder to module `anio` legacy ring-owned send. |
| `dead_letters(loop) -> u64`, `cq_harvested(loop) -> u64`, `pending_requests(loop) -> u64`, `cancels(loop) -> u64`, `loop_timeouts(loop) -> u64` | Forwarders to module `anio` counters. |
| `submit_accept_multi(loop, fd, token, deadline_ms) -> i64`, `submit_recv_multi(loop, fd, token, deadline_ms) -> i64` | Forwarders to module `anio` multishot submissions (including per-operation fallback recording). |
| `setup_buf_ring(loop, bgid, entries, buf_size) -> bool`, `buf_ring_mode(loop) -> u32` | Forwarders to `uring_setup_buf_ring` / `uring_pbuf_mode`. |
| `multishot_fallback_count(loop) -> u64`, `multishot_fallback_error(loop) -> i64` | Forwarders to the multishot fallback counters. |
| `multishot_accept_cqes(loop) -> u64`, `multishot_recv_cqes(loop) -> u64`, `async_cancels(loop) -> u64` | Forwarders to the multishot/cancel counters. |
| `iosqe_io_link()/iosqe_cqe_skip_success() -> u32`, `err_chain_cancelled() -> i64` | Forwarders for link/skip constants. |
| `submit_write_ex/submit_shutdown/submit_close_ex/submit_write_shutdown_close(...) -> i64` | Forwarders to module `anio` link/skip submission helpers (same signatures/semantics). |
| `uring_chain_state/error/failed_index/ops/completed/cancelled/op_id(...)`, `uring_link_chains*`, `uring_skip_success_*` | Forwarders to module `anio` chain status and counter helpers. |
| `io_uring_link_probe/capabilities/capability_error(...)` | Forwarders to module `anio` link/skip capability probes. |
| `set_cqe_skip(loop, enabled) -> bool`, `cqe_skip_enabled(loop) -> bool` | Forwarders to `uring_set_cqe_skip` / `uring_cqe_skip_enabled`. |
| `cqe_skip_requested/submitted/rejected(loop) -> u64`, `cqe_skip_error(loop) -> i64`, `cqe_skip_last_error(loop) -> i64` | Forwarders to the fire-and-forget CQE-skip counters and recorded rejection errno. |
| `io_uring_cqe_skip_probe() -> i64` | Forwarder to `io_uring_cqe_skip_probe()`. |
| `submit_nop_cqe_skip/submit_write_cqe_skip/submit_close_cqe_skip(...) -> i64` | Forwarders to module `anio` fire-and-forget CQE-skip submissions (same signatures/semantics). |
| `busy_poll_max_us() -> u32`, `set_busy_poll(loop, spin_us) -> bool` | Forwarders to `uring_busy_poll_max_us` / `uring_set_busy_poll` (bounded user-space busy-poll window; `false`/`EBADF` or `ENOSYS` on invalid/freed/non-io_uring loops). |
| `busy_poll_window(loop) -> u32`, `busy_poll_requested(loop) -> u32`, `busy_poll_spins(loop) -> u64`, `busy_poll_hits(loop) -> u64`, `busy_poll_misses(loop) -> u64` | Forwarders to the matching module `anio` busy-poll queries/counters. |

### Module `anio.file` (`src/anio_file.anl`)

Worker-pool-backed asynchronous file operations on the op model. A bounded
`std.thread` pool coordinated by `std.sync` mutexes/atomics (state in `bytes`
buffers) executes blocking file calls off the loop thread and signals
`loop_wake(loop)` on completion; `harvest`/`poll` transfer finished jobs into
the loop completion queue via `op_finish`. Loop-facing functions are called on
the loop thread; worker threads never touch loop state. See [OP_MODEL.md](OP_MODEL.md)
§8 for lifecycle, cancellation/deadline rules and memory strategy.

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `pool_new(loop i64, max_workers u32, queue_cap u32) -> i64` | `io alloc task` | Create a worker pool bound to a live loop. `max_workers 0` = 2 (range 1..16), `queue_cap 0` = 64 (range 1..1024). Returns positive pool handle or `0` on invalid/freed loop, out-of-range parameters or allocation failure. | stable (additive) |
| `pool_valid(pool i64) -> bool` | `alloc task` | True while the pool handle is live; false for `<= 0`, forged or freed handles. | stable (additive) |
| `pool_loop(pool i64) -> i64` | `alloc task` | Loop handle bound to the pool, or `0` for invalid/freed pool. | stable (additive) |
| `pool_shutdown(pool i64) -> bool` | `io alloc task` | Stop accepting submissions, mark queued jobs to finish on the next harvest with `ECANCELED` (`125`), let running jobs finish, join all workers. Idempotent; `false` for invalid/freed pool. Does not mutate loop ops; harvest afterwards to complete them. | stable (additive) |
| `pool_free(pool i64) -> bool` | `io alloc task` | Shut down and release the pool: join workers, free job payloads, unharvested read result buffers, worker contexts, state buffer, mutex and atomic handle; stale handles rejected afterwards. `false` for invalid/freed pool. | stable (additive) |
| `pool_poll(pool i64) -> bool` | `io alloc task` | Non-blocking pump: reap finished workers and start queued jobs; `true` while the pool handle is live. | stable (additive) |
| `pool_active_workers(pool i64) -> u64` | `alloc task` | Current live worker thread count; `0` for invalid/freed pool. | stable (additive) |
| `pool_live_jobs(pool i64) -> u64` | `alloc task` | Queued/running/unharvested job count; `0` for invalid/freed pool. | stable (additive) |
| `submit_open(loop, pool, path string, mode string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit open with `r`/`rb`, `w`/`wb` or `a`/`ab`; completion `result = fd (>0), error 0` or `result -1, error errno`. Invalid path/mode complete the returned op with `EINVAL`/`ENAMETOOLONG`; submission refusal returns `-1`. | stable (additive) |
| `submit_read(loop, pool, fd i64, buf i64, buf_off u64, max_len u64, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit chunked read from `fd` into caller-owned `bytes` buffer `buf[buf_off..buf_off+max_len)` (logical length unchanged; buffer must stay live while pending). Completion `result = bytes read (0 EOF), error 0` or `result -1, error errno` (`EINVAL` invalid buffer/range at submit; `EBADF` bad fd). | stable (additive) |
| `submit_read_at(loop, pool, fd i64, buf i64, buf_off u64, max_len u64, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit positional read from `fd` at byte `offset` (worker-pool `pread`, fd offset unchanged) into caller-owned `bytes` `buf[buf_off..buf_off+max_len)`; completion `result = bytes read (0 EOF), error 0` or `result -1, error errno` (`EINVAL` invalid buffer/range/offset overflow, `EBADF` bad fd). | stable (additive) |
| `submit_write(loop, pool, fd i64, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit write of copied `data` to `fd`; completion `result = bytes written, error 0` or `result -1, error errno`; data above 64 MiB completes with `EFBIG`. | stable (additive) |
| `submit_write_at(loop, pool, fd i64, data string, offset u64, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit positional write of copied `data` at byte `offset` (worker-pool `pwrite`, fd offset unchanged); completion `result = bytes written, error 0` or `result -1, error errno` (`EBADF`, `EFBIG` above 64 MiB, `EINVAL` offset/range overflow). | stable (additive) |
| `submit_stat(loop, pool, path string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit async stat (io_uring STATX or worker fallback); completion `result = size (>=0), error 0` or `result -1, error errno`; mode/mtime/kind via `op_stat_mode`/`op_stat_mtime`/`op_stat_kind`. | stable (additive) |
| `submit_close(loop, pool, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit close of `fd`; completion `result 0, error 0` or `result -1, error errno` (`EBADF`). | stable (additive) |
| `submit_read_file(loop, pool, path string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit whole-file read (1 MiB chunks, binary-safe, max `max_bytes()`). Completion `result = owned bytes handle (>0), error 0` (read length via `bytes.len`; free the handle with `bytes.free` after inspection) or `result -1, error errno` (`ENOENT`/`EACCES`/`EISDIR`/`EFBIG`/`EINVAL`/`ENAMETOOLONG`). | stable (additive) |
| `submit_write_file(loop, pool, path string, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit create/truncate write of all `data` (max `max_bytes()`); completion `result = bytes written, error 0` or `result -1, error errno`. | stable (additive) |
| `submit_append_file(loop, pool, path string, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit create/append write of all `data` (max `max_bytes()`); completion `result = bytes written, error 0` or `result -1, error errno`. | stable (additive) |
| `submit_append(loop, pool, path string, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Alias of `submit_append_file`. | stable (additive) |
| `cancel(loop, pool, op i64) -> bool` | `io alloc task` | Cancel pending file op: `op_cancel(loop, op)` (no completion) and remove/free queued job or mark running job to discard its result; `true` if the loop op was pending, `false` otherwise. Direct `anio.op_cancel` is also honored at harvest (late result discarded and freed). | stable (additive) |
| `harvest(loop, pool i64) -> u64` | `io alloc task` | Drain finished worker jobs into the loop completion queue (`op_finish`) and return delivered count. Cancelled/timed-out/stale results are freed and dropped; a full 4096-record completion queue defers delivery to a later harvest. `0` for invalid pool/loop mismatch. | stable (additive) |
| `poll(loop, pool i64, timeout_ms i64) -> i64` | `io alloc task` | Run `anio.poll(loop, timeout_ms)` and then harvest finished file jobs; returns the `anio.poll` ready-event count (`-1` on syscall error). Deadline expiry uses the loop's normal `err_timeout()` completion. | stable (additive) |
| `op_data(loop i64, op i64) -> string` | `io alloc` | Copy of the result bytes for a completed `submit_read_file` op; empty for pending/error/other/unknown ops. Does not free the result handle. | stable (additive) |
| `op_stat_mode(loop i64, op i64) -> i64` / `op_stat_mtime(loop i64, op i64) -> i64` / `op_stat_kind(loop i64, op i64) -> u64` | `io alloc` | Metadata for a completed successful `submit_stat` op (`mode & 07777`, mtime seconds, kind 1 regular/2 dir/3 symlink/4 other); `-1`/`0` otherwise. | stable (additive) |
| `max_bytes() -> u64` | `(effects)` | Whole-file operation byte cap `67108864` (64 MiB). | stable (additive) |
| `kind_open() -> u32` | `(effects)` | Kind `8193`. | stable (additive) |
| `kind_read() -> u32` | `(effects)` | Kind `8194`. | stable (additive) |
| `kind_write() -> u32` | `(effects)` | Kind `8195`. | stable (additive) |
| `kind_append() -> u32` | `(effects)` | Kind `8196`. | stable (additive) |
| `kind_close() -> u32` | `(effects)` | Kind `8197`. | stable (additive) |
| `kind_read_file() -> u32` | `(effects)` | Kind `8198`. | stable (additive) |
| `kind_write_file() -> u32` | `(effects)` | Kind `8199`. | stable (additive) |
| `kind_stat() -> u32` | `(effects)` | Kind `8200`. | stable (additive) |
| `kind_read_at() -> u32` | `(effects)` | Kind `8201`. | stable (additive) |
| `kind_write_at() -> u32` | `(effects)` | Kind `8202`. | stable (additive) |

### Module `anio.simd` (`src/anio_simd.anl`)

Stateless pure-AnLang buffer classification, framing/newline/header scans,
UTF-8 validation, small-buffer copy/fill and checksum/hash helpers. Every
accelerated operation has a public scalar reference and a runtime feature
check; `ANIO_SIMD_DISABLE=1` (or any nonzero value) forces scalar reference
paths, while unset/`"0"` selects the SIMD `u8x32` paths. The semantics are
identical on both paths and in interpreter/native builds; lowering follows
the compiler `--cpu` target (baseline legalizes vectors, `x86-64-v3`/`native`
uses AVX2) and no host CPUID probe is performed. No loop state, op kinds,
action codes, fds or `std.os` primitives are added. A separate pure-AnLang
benchmark driver (`bench/anl/anio_simd_bench.anl`, runner
`bench/simd_runner.py`, `make simd-bench` / `make simd-bench-test`) measures
the dispatch path against `ANIO_SIMD_DISABLE=1` with per-row scalar parity;
the 2026-12-22 artifact reports parity PASS, large gains on scan/copy/fill/
UTF-8 and `find_header_end` (3.48-3.65x), modest `classify_mask` gains
(1.21-1.29x), ~1.0x `fnv1a64`/`adler32`, and a default no-regression gate
(`min_throughput_ratio=0.97` per `(cpu, workload)` cell, cells record
`throughput_ratio`/`throughput_pass`, gate records `status`,
`min_throughput_ratio` and `failed_cells`) that PASSes on all 24 cells
(documented in [BENCHMARKS.md](BENCHMARKS.md); no Phase 2 or non-Linux claim).

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `feature_none() -> u32` | `(effects)` | Feature mask constant `0`. | stable (additive) |
| `feature_scalar() -> u32` | `(effects)` | Feature mask bit `1`: scalar reference path. | stable (additive) |
| `feature_u8x16() -> u32` | `(effects)` | Feature mask bit `2`: 16-byte vector path. | stable (additive) |
| `feature_u8x32() -> u32` | `(effects)` | Feature mask bit `4`: 32-byte vector path. | stable (additive) |
| `scalar_forced() -> bool` | `io alloc` | True when `ANIO_SIMD_DISABLE` is set to a nonempty value other than `"0"`. | stable (additive) |
| `features() -> u32` | `io alloc` | Active runtime feature mask: `1` when scalar-forced, otherwise `7`. | stable (additive) |
| `available() -> bool` | `io alloc` | True when `features()` contains `feature_u8x16()` or `feature_u8x32()`. | stable (additive) |
| `vector_width() -> u32` | `io alloc` | Preferred block width: `32` when SIMD is active, `0` when scalar-forced. | stable (additive) |
| `path() -> u32` | `io alloc` | Active dispatch path: `0` scalar reference, `1` SIMD. | stable (additive) |
| `find_byte(s string, b u32, from u64) -> u64` | `io alloc` | First index `>= from` equal to `b & 0xFF` (SIMD blocks + scalar tail); `U64_MAX` when absent/out of range. | stable (additive) |
| `scalar_find_byte(s string, b u32, from u64) -> u64` | `alloc` | Scalar reference with identical semantics. | stable (additive) |
| `find_any(s string, set string, from u64) -> u64` | `io alloc` | First index `>= from` whose byte is in `set`; sets longer than 8 bytes use the scalar reference; `U64_MAX` when absent/empty/out of range. | stable (additive) |
| `scalar_find_any(s string, set string, from u64) -> u64` | `alloc` | Scalar reference with identical semantics. | stable (additive) |
| `count_byte(s string, b u32) -> u64` | `io alloc` | Count occurrences of `b & 0xFF` (SIMD + popcount, scalar tail). | stable (additive) |
| `scalar_count_byte(s string, b u32) -> u64` | `alloc` | Scalar reference with identical result. | stable (additive) |
| `find_newline(s string, from u64) -> u64` | `io alloc` | First CR (`13`) or LF (`10`) index at or after `from`; `U64_MAX` when absent/out of range. | stable (additive) |
| `scalar_find_newline(s string, from u64) -> u64` | `alloc` | Scalar reference with identical semantics. | stable (additive) |
| `find_header_end(s string, from u64) -> u64` | `io alloc` | Offset immediately after the first blank line (CRLF or LF line ending followed by another CRLF/LF line ending) at or after `from`; `U64_MAX` when absent/out of range. | stable (additive) |
| `scalar_find_header_end(s string, from u64) -> u64` | `io alloc` | Scalar-reference blank-line scan with identical semantics. | stable (additive) |
| `class_control() -> u32` | `(effects)` | Classification kind `1`: C0 controls `0x00..0x1F` and DEL `0x7F`. | stable (additive) |
| `class_space() -> u32` | `(effects)` | Classification kind `2`: ASCII whitespace `0x09..0x0D` and space `0x20`. | stable (additive) |
| `class_digit() -> u32` | `(effects)` | Classification kind `3`: ASCII digits `0x30..0x39`. | stable (additive) |
| `class_alpha() -> u32` | `(effects)` | Classification kind `4`: ASCII letters `A-Z`/`a-z`. | stable (additive) |
| `class_non_ascii() -> u32` | `(effects)` | Classification kind `5`: bytes `>= 0x80`. | stable (additive) |
| `byte_in_class(b u32, kind u32) -> bool` | `(effects)` | Scalar reference single-byte classification (`b & 0xFF`); false for unknown kinds. | stable (additive) |
| `classify_mask(s string, off u64, kind u32) -> u32` | `io alloc` | Bit `i` set when byte `off+i` (`i < min(32, len-off)`) is in `kind`; invalid kind/offset returns `0` (SIMD with padded tail clipped). | stable (additive) |
| `scalar_classify_mask(s string, off u64, kind u32) -> u32` | `alloc` | Scalar reference with identical mask semantics. | stable (additive) |
| `find_class(s string, kind u32, from u64) -> u64` | `io alloc` | First index `>= from` whose byte is in `kind`; `U64_MAX` when absent/unknown kind/out of range. | stable (additive) |
| `scalar_find_class(s string, kind u32, from u64) -> u64` | `alloc` | Scalar reference with identical semantics. | stable (additive) |
| `utf8_valid(s string) -> bool` | `io alloc` | Strict UTF-8 validation (rejects overlongs, surrogates, code points above U+10FFFF, truncation and bad continuation bytes) with `u8x32` ASCII fast blocks. | stable (additive) |
| `scalar_utf8_valid(s string) -> bool` | `alloc` | Scalar reference with identical result. | stable (additive) |
| `utf8_invalid_index(s string) -> u64` | `io alloc` | Start index of the first invalid UTF-8 sequence, or `U64_MAX` when valid. | stable (additive) |
| `scalar_utf8_invalid_index(s string) -> u64` | `alloc` | Scalar reference with identical result. | stable (additive) |
| `copy_bytes(dst i64, dst_off u64, src string, src_off u64, len u64) -> bool` | `io alloc` | Copy `src[src_off:src_off+len]` into live `bytes` `dst` at `dst_off` in 32-byte batches with scalar tail; `false` without modifying `dst` for invalid/freed handle or out-of-range offsets (ranges must satisfy `dst_off <= len(dst)`, `len <= len(dst)-dst_off`, `src_off <= len(src)`, `len <= len(src)-src_off`). | stable (additive) |
| `scalar_copy_bytes(dst i64, dst_off u64, src string, src_off u64, len u64) -> bool` | `alloc` | Scalar reference byte-by-byte copy with identical validation/result. | stable (additive) |
| `fill_bytes(dst i64, off u64, len u64, b u32) -> bool` | `io alloc` | Fill live `bytes` `dst[off:off+len]` with `b & 0xFF` using 32-byte-unrolled 8-byte stores and scalar tail; `false` without modification for invalid/freed handle or out-of-range offsets (`off <= len(dst)`, `len <= len(dst)-off`). | stable (additive) |
| `scalar_fill_bytes(dst i64, off u64, len u64, b u32) -> bool` | `alloc` | Scalar reference byte-by-byte fill with identical validation/result. | stable (additive) |
| `fnv1a64(s string) -> u64` | `io alloc` | FNV-1a 64-bit hash processing 8-byte loaded blocks with scalar tail. | stable (additive) |
| `scalar_fnv1a64(s string) -> u64` | `alloc` | Scalar reference with identical output. | stable (additive) |
| `adler32(s string) -> u32` | `io alloc` | Standard Adler-32 checksum processing 8-byte loaded blocks with scalar tail. | stable (additive) |
| `scalar_adler32(s string) -> u32` | `alloc` | Scalar reference with identical output. | stable (additive) |

## 4. Error model

- **Return-code sentinels are the primary error channel.** Constructors
  (`loop_new`, `timer_start`, `socket_v4`, `listen_v4`, `local_port`, `accept`)
  return `0` (loop/timer) or `-1` (sockets) on failure. `poll` returns `-1`
  only on a syscall error and `0` on a stopped/invalid loop. Predicates
  (`add_fd`, `remove_fd`, `timer_stop`, `shutdown_write`, `connect_start`)
  return `false` on failure. `recv` returns an empty string on EOF, `EAGAIN`
  or error.
- **Validation failures in the loop module do not report errno.** Invalid,
  negative, stale or freed loop handles, zero token, zero mask, negative fd and
  unknown timer ids are rejected with the sentinel above without a new syscall.
  `add_fd`/`remove_fd` and `poll` pass through the underlying epoll error state;
  callers that need the errno value must query it immediately.
- **Negative-case/error-code matrix.** The stable negative behavior of the
  public surface is verified by `make negative-matrix-test`
  (`tests/anio_negative_matrix_smoke.py`): each case asserts its documented
  sentinel (`0`, `-1`, `false`, empty string) and errno/error code
  (`0` for no-errno validation rejects; OS errno values such as `EINVAL=22`,
  `EBADF=9`, `ENOENT=2`, `EEXIST=17`, `ENOSYS=38`; completion errors such as
  `err_timeout()=110`) plus per-case invariants (fd count does not increase;
  pending ops, timers and completions return to zero). io_uring operations on
  an epoll loop return `-1`/`false` with `ENOSYS` (unavailable feature/backend
  masks or capability bits return `EINVAL`); `ANIO_IO_URING_DISABLE=1` makes
  the probe return `ENOSYS` and loop creation fall back to epoll with
  `loop_fallback_error=ENOSYS` and reason `1`. The program prints
  `NEG_CASE ok=<api>.<case> errno=<n>` per case and `NEG_MATRIX_OK cases=N`
  with identical interpreter/native output (ASan/LSan when available).
- **Completion error codes are explicit values.** `err_timeout()` returns
  `110` (`ANIO_ERR_TIMEOUT`); `poll` deadline expiry appends a completion with
  `result == 0`, `error == 110`, and marks the op completed with the same
  values. `op_finish` stores arbitrary caller `result`/`err` values unchanged.
  These codes are not platform errno pass-throughs. `anio.op_tcp` uses these
  stable values for deadlines and reports socket failures as `result -1` (send:
  bytes sent so far) with `error == errno`; `error == 0` on success. `anio.dns`
  uses the same deadline error `err_timeout()` (`110`) with `result 0`; query
  socket failures complete with `result -1, error errno`. DNS wire errors are
  not completion errors: `parse_response` returns `0` on malformed packets,
  `take_result` returns `0` on malformed/mismatched replies, and response rcodes
  / TC are exposed in parsed result handles (`result_rcode`, `result_truncated`).
  `anio.tls` uses `err_timeout()` (`110`) with `result 0` for deadline expiry
  and stable TLS errors `100001..100009` (table in
  [OP_MODEL.md](OP_MODEL.md) §6); socket hard errors report raw `std.os` errno
  with `result -1`, peer close `close_notify`/EOF completes a read with
  `result 0, error 0`, and constructors return `0` with
  `provider_last_error()` reporting the `std.tls` code (for example `2`
  runtime unavailable / `5` verify failure). `anio.tls` does not alter
  existing errno/sentinel conventions of other modules.
- **Socket errors use `last_errno()`.** `anio.tcp` returns raw values from the
  `std.os` wrappers, which preserve errno per call. Callers may observe, among
  others: `EAGAIN`/`EWOULDBLOCK` from `accept` or `recv` when nothing is ready,
  `EINPROGRESS` handled by `connect_start`, `EINTR` from a `poll` whose
  `epoll_wait` was interrupted (returns `-1`), and ordinary socket errors from
  `socket_v4`, `listen_v4` (`EADDRINUSE`, `EACCES`, `EINVAL`), `bind_v4`,
  `accept` (`EMFILE`, `EBADF`), `connect_start` (`ECONNREFUSED`, `ENETUNREACH`,
  `EAFNOSUPPORT`), `send`/`recv` (`EPIPE`, `ECONNRESET`, `EBADF`, `EINVAL`) and
  `shutdown_write` (`ENOTCONN`, `EBADF`).
- **Errors are per-call, not sticky.** Neither `anio` nor `anio.tcp` clears or
  re-throws persistent error state, except that `last_errno()` reflects the
  current thread's errno and is therefore overwritten by any intervening
  `std.os` syscall. Always read `last_errno()` immediately after a failing
  call. `std.anio` must pass raw sentinel values and errno codes through
  unchanged, must not translate or swallow `-1`/`0`/`false`/empty-string
  results, and must preserve the "query errno immediately" contract.
- **Thread-locality.** The errno value read by `last_errno()` is the AnLangCode
  runtime's thread-local errno; it is not shared between threads.

## 5. Completion, cancellation and timer semantics

- **Ready list lifetime.** `poll` replaces the ready list each iteration;
  entries from a previous `poll` are invalidated (out-of-range reads return
  `0`). The ready buffer holds up to 128 entries. A single `poll` fires at most
  64 due timers; I/O events are appended after timer events until the 128-entry
  cap is reached (the runtime's `epoll_wait` returns a bounded batch of up to
  64 raw events), and excess events are dropped rather than queued across
  polls. Callers must drain readiness after each `poll`.
- **Ordering.** Timer events from one `poll` are emitted in nondecreasing
  1 ms expiry-tick order (tiered timing wheel cascade and FIFO due list);
  timers expiring in the same millisecond have unspecified relative order.
  Timer entries precede I/O entries in the ready list. I/O
  entries are in `epoll_wait` return order, which provides no ordering
  guarantee. Callers must not rely on ordering between I/O events or between
  an I/O event and a timer in the same batch beyond timers-before-I/O.
- **One-shot vs repeating timers.** `timer_start(loop, delay_ms, 0)` schedules
  a single firing and removes the timer. `repeat_ms > 0` reschedules the same
  id at `now + repeat_ms` after each firing (saturating arithmetic on
  conversion to nanoseconds), firing at most once per `poll`; `timer_count`
  stays at 1 while a repeating timer is armed. Timer events carry
  `events == 8` and `token == id`.
- **`timer_stop`.** Cancels a pending timer by removing it from the timing
  wheel or due list (O(1) id-hash lookup); no
  event is produced. It returns `false` for unknown, non-positive, already
  fired/removed ids and invalid/freed loops. A repeating timer may be stopped
  between polls; stopping after a timer fired returns `false`.
- **`loop_wake` / `loop_stop` wakeup.** `loop_wake` signals the wakeup eventfd
  (epoll/io_uring, where io_uring holds an internal wake-eventfd poll SQE) or
  posts `PostQueuedCompletionStatus(port, 0, 0, NULL)` (IOCP key 0, token 0)
  without stopping the loop; a blocked `poll` wakes and returns `0`
  (after processing due timers/ops) and the wake packet is never reported.
  `loop_stop` sets the stop flag and calls `loop_wake`; a blocked `poll` wakes
  and returns `0`, with ready state cleared. Subsequent
  `poll` calls on a stopped but valid loop also return `0` immediately without
  firing timers, expiring operations or draining I/O events; `timer_start`
  returns `0` and `op_begin` returns `-1` on a stopped loop. `loop_free` remains valid and releases the loop and its pending timers.
- **Cross-thread post/control queue.** On epoll and io_uring, `loop_new`
  creates a loop-owned nonblocking pipe registered for read readiness with
  internal token 0 and a 4 KiB drain buffer; `loop_post`, `loop_post_cancel`
  and `loop_post_stop` each write one atomic 32-byte record (kind, a, b,
  reserved) from any thread and wake `poll`. `collect_io` (epoll) or the
  io_uring token-0 poll harvest drains the pipe when readiness is observed:
  posted ready events are appended to the ready list (up to the 128-entry cap;
  unread records stay in the pipe for later polls), cancel requests invoke
  `op_cancel` on the loop thread, and stop requests set the stop flag so `poll`
  returns `0` with ready state cleared. Concurrent 32-byte writes are
  kernel-atomic on the pipe; queue-full or write errors make `loop_post*`
  return `false`. On IOCP only ready-event posts are supported (`iocp_post`
  with key=token, bytes=events); `loop_post_cancel`/`loop_post_stop` return
  `false` in this slice.
- **POSIX signal watches.** `signal_start` lazily creates a loop-owned
  nonblocking self-pipe (epoll/io_uring only; IOCP returns `0`), registers its
  read end for read readiness with internal token 0, begins a pending one-shot
  operation of kind `4120` with `aux0 = sig`, `aux1 = user ctx`, and installs
  an AnLangCode `std.process.signal_watch` handler on the pipe write fd (up to
  8 watcher fds per signal, duplicate watch idempotent). The async-signal
  handler only writes the signal number byte. On the next `poll` the pipe is
  drained on the loop thread; for each byte every pending watch for that signal
  completes (`result = sig`, `error = 0`), appends a completion record, and
  appends a ready entry (`events = 16`, `token = watch op id`,
  `ready_result = sig`, `ready_op = watch op id`). When the last pending watch
  for a signal is completed or cancelled, `signal_unwatch` removes the handler
  and restores the previous disposition. `signal_stop`/`anio.signal.cancel`
  cancels a pending watch (no completion); cancellation suppresses a ready
  entry even if the signal byte was already written. `loop_shutdown` cancels
  pending signal watches through `op_cancel`; `loop_free` unwatches any
  remaining pending watches, then closes the self-pipe and frees its drain
  buffer. `signal_kind() = 4120`, `event_signal() = 16`.
- **Graceful shutdown.** `loop_shutdown` (and `anio.worker.shutdown`) runs on
  the loop thread, cancels every pending operation through `op_cancel` (so
  action fds are unregistered, signal watches unwatch their last handler, and
  owned buffers freed without completions), clears pending timers (zeroes the
  timer table header and frees its id hash, resetting the live count), sets the
  stop flag, clears ready counts and wakes a blocked `poll`; it
  returns the cancelled op count. Callers on other threads use `loop_post_stop`
  (or `loop_wake` plus a loop-thread check) instead. Listener/socket fds remain
  caller-owned; signal self-pipe fds are loop-owned and close on `loop_free`.
- **`poll` timeout rules.** `timeout_ms < 0` waits for I/O, the wakeup eventfd
  or the earliest timer or pending operation deadline (never an unbounded sleep
  if a timer or operation deadline is pending). `timeout_ms == 0` is
  non-blocking (unless a timer or operation deadline is already due, in which
  case `epoll_wait` is still called with timeout 0 and due timers/operations
  are processed). `timeout_ms > 0` waits at most `timeout_ms`, shortened to the
  earliest timer or operation deadline; nanoseconds-to-milliseconds conversion
  rounds up.
  `poll` returns the total count of ready entries (timer + I/O) or `-1` if
  `epoll_wait` returns an error (ready state is cleared on that path).
- **Reserved-token filtering.** The wakeup eventfd is registered with token
  `0`. When `epoll_wait` reports token `0`, `poll` drains the eventfd and does
  not store the event, so token `0` never appears in
  `ready_token`/`ready_count`. `add_fd` rejects token `0`; all user tokens
  (including nonzero timer ids and caller tokens) are returned unchanged.
- **Operation states and transitions.** Pending (`1`) is created only by
  `op_begin`. Legal transitions are pending -> completed (`2`) via `op_finish`
  or deadline expiry, and pending -> cancelled (`3`) via `op_cancel`. Duplicate
  finish, cancel after complete, cancel twice, finish after cancel, and calls
  on unknown/forged/cross-loop/freed-loop ids are deterministic failures
  (`false` / `0` / `-1`) with no state change and no completion. Cancelled ops
  never append completions. A terminal record's state/fields remain readable
  until its slot is recycled by later `op_begin` calls; after recycling the old
  id reports state `0`/unknown.
- **Operation ids and cross-loop rejection.** Ids are
  `(seq << 32) | loop_tag`: a per-loop 31-bit sequence starting at `1` (never
  reused; exhaustion returns `-1`) and a nonzero 32-bit fingerprint of the
  full tagged loop handle. Ids are strictly monotonic within a loop; a
  32-bit tag collision between distinct loops is theoretically possible but
  negligible. Passing an id from one loop to another (including a freed loop)
  is rejected without touching memory.
- **Deadline expiry.** After harvesting I/O completions/readiness and
  dispatching ready action ops, `poll` expires remaining pending ops whose
  nonzero deadline is `<=` the monotonic time read for that iteration, up to
  64 per poll, in `(deadline_ns, op_id)` order; a completion already observed
  in the same poll wins over a deadline that elapsed during the wait. Expiry appends a completion (`result 0`,
  `error err_timeout()`) and decrements the pending count. `poll` computes its
  wait from the earliest timer or pending op deadline; `timeout_ms == 0` stays
  non-blocking while still expiring already-due ops. If the completion queue is
  full, expiry pauses and the op remains pending until completions are cleared
  and `poll` runs again. Operation deadlines do not emit ready events and do
  not change the `poll` return value.
- **DNS query action semantics.** `anio.dns.submit_query` begins a kind-4101
  op with the caller deadline, stores `aux0=fd`, `aux1=owned bytes receive
  buffer`, `aux2=query transaction id`, `aux3=5`, and registers the connected
  UDP socket with `add_fd` read readiness using the op id as token. On
  readiness `poll` receives one datagram into `aux1` (shrinking its logical
  length), completes the op with `result = byte count`, `error 0` and retains
  `aux1` for `op_response`; zero-length datagrams complete with result/error
  `0`. `op_unregister_fd` closes the loop-owned socket and clears `aux0` on
  completion, deadline expiry and cancellation; `op_free_buf` frees `aux1` on
  cancellation/expiry/error/slot reuse and `loop_free` closes any still-owned
  DNS socket and frees its buffer. Because the action owns the fd, callers must
  not close `op_aux(loop, op, 0)` themselves, and the fd field is `0` after any
  terminal transition. `take_result` verifies the transaction id against
  `aux2` (low 16 bits of op id) before returning a parsed result handle, so
  late or misrouted replies are rejected without affecting the loop state.
- **TCP operation semantics.** `submit_*` registers the caller-owned fd with
  `add_fd` using the op id as epoll token (user token stays in the op record)
  and attaches action metadata through `op_aux`/`op_set_aux`. One pending op
  per fd. `poll` harvests and dispatches ready I/O before expiring due deadlines, so
  readiness observed in the same poll wins over a deadline that elapsed during
  the wait; ready entries remain visible in ready list with `ready_token == op_id`. Completion
  or cancel unregisters the fd (never closes it); accept result is an
  unregistered caller-owned fd. Cancel appends no completion; deadline expiry
  reports `result 0, error err_timeout()`. Second finish and cancel after
  terminal state fail deterministically. If the completion queue is full when
  a ready op could complete, poll leaves it pending with its fd registered; an
  inline-completing submit that cannot enqueue cancels the op and returns `-1`.
  Send buffers are copied at submission; partial writes stay pending; recv
  buffers are capped at 16 MiB and freed on timeout/cancel/error/slot
  reuse/`loop_free`.
- **TLS transport semantics.** `anio.tls` submits op kinds `4110..4112` with
  action `aux3 = 6` (caller-owned fd in `aux0`, op-owned ciphertext/protocol
  output buffer in `aux1`, connection handle in `aux2`). The loop leaves ready
  entries visible with token = op id and never performs TLS I/O or closes the
  caller fd; `step(loop, conn)` drives non-blocking `recv_into`/`read_step`
  and `write_step`/`send_from` (retaining partial-write offsets and re-arming
  write/read interest on `EAGAIN`/`EWOULDBLOCK`/`EINTR`) after each `poll()`.
  Cancellation (`cancel` or direct `op_cancel` followed by `step`), finish and
  deadline expiry (`result 0, error err_timeout()`, next `step`/`close`
  transitions to `state_failed`) all unregister the fd and free `aux1`; TLS
  provider handles are released on terminal error/timeout/cancel/close.
  `close` is idempotent, cancels any pending op and frees connection state
  without closing the caller fd. One pending op per connection; reads buffer
  decrypted excess bytes for later `max_len` reads; peer `close_notify`/EOF
  completes reads with `result 0, error 0` and `state_peer_closed`; write data
  is capped at 1 MiB; `step` retries a queue-full `op_finish` without losing
  the result; no stepwise `std.tls` close_notify primitive exists, so local
  close does not emit a close_notify record.
- **Bounded completion queue.** Completions are stored in a fixed 4096-record
  FIFO buffer allocated in `loop_new`; `poll` and `op_finish` never grow it.
  Retrieval is index-bounded by `completion_count`; out-of-range indexes return
  `0` without out-of-bounds access. `clear_completions` atomically resets the
  queue count to `0` and returns the prior count. There is no individual pop
  accessor yet. Loop memory for operations is bounded by peak concurrent
  pending ops (slots are reused after finish/cancel) plus the fixed completion
  queue.
- **IOCP completions and ready metadata.** On Windows, `submit_recv`/`send`/
  `accept`/`connect` bind an operation to a native overlapped request. `poll`
  harvests `GetQueuedCompletionStatusEx` batches (up to 64 entries), matches
  entries by completion key (= fd) and nonzero runtime request token, finishes
  the bound op (`op_finish` with result/error), and appends a ready entry with
  `event_read`/`event_write` (or `event_error` on failure), `result`
  (bytes/new fd/0), `error` (mapped AnLang errno or 0), `op_id` and receive
  data copy. At most one live pending submission per fd is allowed in this
  slice; extra submissions return `-1`. Cancel/deadline/remove_fd mark the
  pending record stale and call `CancelIoEx`, draining the eventual
  `ECANCELED` completion without appending a completion or ready event.
  Completions harvested while the 4096-record completion queue is full are
  deferred in pending state-3 records (preserving harvest order) and `poll`
  uses a zero wait until delivered; callers must clear completions. A 0-byte
  recv completion reports EOF with `event_read`, result 0.
- **io_uring completions, cancellation and dead-letter cleanup.** On Linux
  backend `3`, `submit_recv`/`submit_send`/`submit_accept`/`submit_connect`
  bind kinds `1..4`, and `submit_read`/`submit_write`/`submit_poll`/
  `submit_close`/`submit_timeout` bind kinds `10..14`. `poll` harvests up to 64
  CQEs per `io_uring_peek` snapshot batch (up to 8 batches per iteration), maps
  `user_data` to request slots, finishes the bound op (`op_finish`) and emits a
  ready entry with `ready_token` = op token, `ready_result`/`ready_error`/
  `ready_op` (and `ready_data` for legacy ring-owned recv, populated from the
  loop receive buffer). Token-0 `POLL_ADD` completions for the loop-owned
  post-queue pipe and lazily created signal self-pipe drain those pipes into
  ready entries/op completions without emitting a user ready entry and re-arm
  their poll. Negative kernel results map to `result = -1`,
  `error = -res`; timeout `-ETIME` maps to result `0`, error `err_timeout()`;
  explicit timeout ops emit `event_timer`. Zero-copy `submit_read`/
  `submit_write` use caller `bytes` buffers (caller must keep them live and
  unmodified until completion); legacy recv/send buffers are loop-owned and
  freed only after their CQE is harvested or the ring is destroyed.
  Cancellation and deadline expiry mark the request slot dead immediately
  (op terminal state) because the current `std.os` surface has no
  `IORING_OP_ASYNC_CANCEL`; the late CQE is discarded as a dead letter
  (`io_uring_dead_letters`), never producing a duplicate completion or ready
  event, and the slot is reclaimed when it arrives or on `loop_free`.
  `add_fd`/`remove_fd` arm/re-arm `POLL_ADD` per registration with raw
  `revents` mapped to read/write/error bits; late removed-fd completions are
  dead-lettered. If the fixed 4096-record completion queue is full, harvested
  completions are deferred in request state `3` (preserving order) and `poll`
  uses zero wait until the caller clears completions. Internal wait timeouts
  (up to 24 tracked), one wake-eventfd poll and fd registrations (including the
  loop-owned post pipe and signal pipe) share the bounded 128-slot `std.os`
  request table and 64 fd-registration slots; exhaustion reports `EAGAIN`. Setup/probe failure
  records a positive OS errno in `loop_fallback_error` when `io_uring`/`auto`
  falls back to epoll; `ANIO_IO_URING_DISABLE=1` forces `ENOSYS`.
- **io_uring batch submit/harvest and completion coalescing.** On backend `3`,
  SQEs queued by `submit_nop`/chain ops and the other raw/high-level builders
  are not flushed per operation; `poll`/`uring_flush` coalesce all queued SQEs
  on each ring into one `io_uring_enter` (high-level ring via
  `io_uring_submit`, raw opt ring via `core_raw_ring_enter`). Submit attempts
  are bounded and retry partial submissions (remaining queued SQEs) and
  retryable `EINTR`/`EBUSY` errors without losing work; a fatal rejection
  leaves queued SQEs for the next flush. `uring_batch_enters` counts submit/retry
  attempts, `uring_batch_submitted` counts accepted SQEs,
  `uring_batch_coalesced` counts SQEs accepted beyond the first per enter
  (`sum(max(0, accepted_per_enter - 1))`), and `uring_batch_rejected` counts
  retryable/partial/fatal rejections; existing `uring_batch_submits`/
  `uring_batch_harvests`/`uring_batch_cqes` still count batched submit/harvest
  calls. One harvest drains up to `batch_size` CQEs per peek/raw harvest call
  (up to 8 rounds per `poll`), so a single enter can harvest multiple CQEs.
  Single-SQE submission flow, completion/fd ownership and leak invariants are
  unchanged. Epoll and explicit `ANIO_IO_URING_DISABLE=1`/feature-disabled
  fallback loops return `0` from `uring_flush`, record the fallback
  errno/reason and keep all batch/coalescing counters at `0` (never claiming
  coalesced enters); `submit_nop` returns `-1`/`ENOSYS` there.
  `tests/anio_uring_batch_smoke.py` (`make uring-batch-test`) covers
  interpreter/native parity, ASan/LSan, raw/high-level coalescing, linked
  `IOSQE_IO_LINK` chains in a batched enter, partial/`EINTR`/`EBUSY` retry,
  fatal-rejection recovery, boundaries/negatives, epoll/fallback parity and
  fd-leak checks with `URING_BATCH_PASS case=...`/`URING_BATCH_OK` markers.
- **io_uring multishot accept/recv and provided buffers.** On opt-in loops
  with bit `16`/`32`, `submit_accept_multi` arms one
  `IORING_OP_ACCEPT`+`IORING_ACCEPT_MULTISHOT` SQE and `submit_recv_multi`
  arms one `IORING_OP_RECV`+`IORING_RECV_MULTISHOT`+`IOSQE_BUFFER_SELECT`
  SQE; each CQE carrying `F_MORE` (bit 1) keeps the same op pending and emits
  a ready entry (accepted fd for accept; copied payload `ready_data`, result
  bytes and recycled buffer id for recv), so callers do not re-arm per
  completion. Terminal CQEs complete the op exactly once; cancellation marks
  the slot dead, queues `IORING_OP_ASYNC_CANCEL`, recycles any provided
  buffer, and discards late CQEs as dead letters until the request slot is
  reclaimed (`io_uring_pending_requests` back to 0, dead-letter counter
  incremented). A second multishot arm on an already-armed fd returns `-1`
  with `EBUSY`; a duplicate buffer-ring setup returns `false` with `EBUSY`;
  invalid ring sizes/bgid return `false` with `EINVAL`; calling recv_multi
  with an active bit but no ring returns `-1` with `EINVAL`; buffer
  exhaustion produces a terminal `ENOBUFS` (`105`) completion/ready error.
  Provided buffers use `IORING_REGISTER_PBUF_RING` (mode `1`) when the kernel
  accepts it, with automatic fallback to legacy
  `IORING_OP_PROVIDE_BUFFERS` (mode `2`) on `ENOSYS`/`EINVAL`/`EOPNOTSUPP`
  (or forced by `ANIO_IO_URING_PBUF_LEGACY=1`); buffers are returned only
  after the payload copy completes. On this host (`Linux 7.3.0-15-generic`,
  x86_64) both mechanisms were probed: PBUF_RING register succeeded and mode
  `1` was selected by default, while the legacy mode `2` path was exercised
  and verified with the env switch and in
  `tests/anio_uring_multishot_smoke.py` (`make uring-multishot-test`).
  When multishot is unavailable on an io_uring loop (`bit` absent or kernel
  rejects the multishot SQE with `ENOSYS`/`EINVAL`/`EOPNOTSUPP`), the
  submission degrades to per-operation `submit_accept`/`submit_recv` (one
  completion per call), increments `uring_multishot_fallback_count`, and
  records the positive errno in `uring_multishot_fallback_error`—explicit,
  never silent. On epoll/IOCP the multishot helpers return `-1`/`ENOSYS`
  (or `false`/`ENOSYS`) and fallback counters remain `0`; explicit epoll
  fallback from `loop_new_uring_opts` still records
  `loop_fallback_error`/`loop_fallback_reason` and runs the shared loop
  scenario. Freed loops reject every new getter/submission (`0`/`-1`/`false`
  with `EBADF` for submissions/setup) without touching memory.
- **io_uring loop options (`SQPOLL`/`SINGLE_ISSUER`/deferred taskrun).** On an
  opt-in loop the raw ring setup attempts requested option flags together:
  `IORING_SETUP_SQPOLL` (bit 8, `sq_thread_idle` from
  `ANIO_IO_URING_SQPOLL_IDLE` or 1000 ms), `IORING_SETUP_SINGLE_ISSUER` (bit
  64) and `IORING_SETUP_DEFER_TASKRUN` (bit 128, also sets
  `SINGLE_ISSUER`). A setup failure (`EPERM`/`ENOSYS`/`EINVAL` or any other
  positive errno) degrades one flag at a time in the order SQPOLL, deferred
  taskrun, `SINGLE_ISSUER`, retrying without it; each rejection increments
  `loop_opt_fallback_count`, records `loop_opt_fallback_error` and the
  corresponding per-option error, clears that bit from `loop_opt_features`,
  and leaves the loop on io_uring with the standard userspace
  `io_uring_enter` submit path (no epoll fallback). In particular the
  kernel-rejected `SQPOLL`+deferred-taskrun combination degrades to
  `SINGLE_ISSUER`+deferred taskrun with the SQPOLL rejection recorded; a
  kernel without deferred taskrun degrades to `SINGLE_ISSUER` or standard
  flags as further rejections occur. `loop_sqpoll_active`/
  `uring_sqpoll_active`, `loop_single_issuer` and `loop_defer_taskrun`
  report the flags actually recorded on the raw ring; all option queries
  return `false`/`0` on epoll/IOCP/invalid/freed loops. `ANIO_IO_URING_OPT_DISABLE`
  remains the env switch that forces explicit epoll fallback (reason `10`).
- **Freed/stale loops.** `loop_free` closes loop-owned resources and frees the
  loop arena (state block plus ready/op/completion/registration tables), the
  timer table and its id hash, the receive-data buffer, any loop-owned post/control pipe and
  lazily created signal self-pipe fds and drain buffers, and (on io_uring) the
  request-table `bytes` buffer after destroying the ring (which
  cancels/unmaps/closes it and releases pending kernel requests); remaining
  pending signal watches are unwatched via `std.process.signal_unwatch` before
  the self-pipe closes. No tombstone header is retained. A loop
  handle carries a generation and stores its full tagged value in the state
  block; validation checks `bytes.is_live` on the decoded arena handle and
  compares the stored self handle and magic before any field access. Every
  subsequent operation on a freed/stale handle is rejected with its failure
  sentinel (`0`, `-1`, `false`, empty ready entry, or no-op for
  `loop_free`/`loop_stop`); no use-after-free occurs, and a new loop reusing
  the same arena address receives a new generation. The same rules apply to
  handle `0`, negative values and forged/non-loop handles.
- **File operations (`anio.file`).** Submit functions begin a plain loop op
  (`aux3 == 0`, kinds `8193..8199`) and enqueue a job in a pool bound to that
  loop; they return the stable op id or `-1` on refusal. Worker threads execute
  blocking `std.os` file calls and store results in the mutex-protected pool
  job table, then call `loop_wake(loop)`. `harvest(loop, pool)` (also called by
  `poll(loop, pool, timeout_ms)` after `anio.poll`) calls `op_finish` on the
  loop thread for jobs whose op is still pending; cancelled/timed-out ops have
  their late worker results (and read-file result handles) freed and dropped
  without a completion. `cancel(loop, pool, op)` calls `op_cancel` (no
  completion) and removes a queued job immediately, marks a running job to
  discard its result, or frees a finished job's result; direct `anio.op_cancel`
  is also honored at harvest. Deadline expiry is evaluated by `anio.poll` using
  the loop's normal rule (`result 0`, `error == 110`). Pool queue/job caps are
  bounded (`queue_cap` 1..1024, `max_workers` 1..16, job table
  `queue_cap + max_workers`), whole-file ops are capped at 64 MiB in 1 MiB
  read/write chunks, and `pool_shutdown` marks queued jobs to finish on harvest with
  `ECANCELED` (`125`) while letting running jobs finish. `pool_free` joins all
  workers and frees job payloads, unharvested result handles, worker contexts,
  pool state, mutex and atomic handle. `std.thread.spawn` in the AnLangCode
  interpreter is synchronous, so blocking worker file calls block interpreter
  runs; native builds provide true worker threads. Worker results are
  delivered only on the loop thread; the loop itself stays single-threaded.

## 6. Versioning and compatibility rules

- **Pre-1.0 semantic versioning.** Minor bumps (`0.x.0`) cover phases and
  additive API changes; patch bumps (`0.x.y`) cover fixes and documentation.
  Semantic changes to an existing stable function (changing return
  conventions, event bits, timeout behavior, failure sentinels, effects or
  ordering guarantees) require a version bump and a note in this document and
  `CHANGELOG.md`. Per [STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) §7, breaking
  changes require an RFC issue and a deprecation note.
- **Additions in minor releases.** New modules, new functions, new event
  bits/constants and new optional capabilities may be added in a minor bump
  without breaking callers; existing names, signatures, effect sets and
  sentinel semantics must not change. Removal or incompatible signature change
  requires a major bump after 1.0 (a documented breaking change with RFC before
  1.0).
- **Deprecation window.** A function slated for removal or semantic change
  remains available for at least one minor release with a documented shim or a
  migration note in `CHANGELOG.md`; it is marked deprecated in this document
  before removal. Removal is never silent.
- **Vendored snapshot bumps.** `anlang/lib/vendor/anio/` carries the header
  `; vendored from Antruly/anio @ <sha>` in each vendored file. Bumping that
  `<sha>` requires, in the same coordinated change: (1) a release tag in this
  repository for the snapshot, (2) a `CHANGELOG.md` entry describing public
  additions/changes since the previous snapshot, (3) an update to this
  `docs/STABLE_API.md` when the public surface or semantics changed, and
  (4) recording the new commit in both repositories' changelogs. The snapshot
  `ecb4328` corresponds to API version `0.1` as documented here.
- **No C ABI obligation for AnLang callers.** anio is consumed as `.anl`
  modules; the module ids, function signatures, effect sets and return
  conventions above are the compatibility contract. Internal helpers, private
  functions, `std.os` call details, the loop handle encoding and the arena
  state-block layout are implementation details and may change in any release.

## 7. What `std.anio` may rely on

Guarantees the thin adapter may depend on:

- Module ids `anio`, `anio.signal`, `anio.tcp`, `anio.op_tcp`, `anio.worker`,
  `anio.dns`, `anio.dns_tcp`, `anio.tls`, and for every exported function the exact name,
  parameter types, return type and effect set in §3.
- Module id `anio.simd` and its exact exported names/signatures/effects in §3:
  feature mask constants `0/1/2/4`, `features()`/`available()`/
  `vector_width()`/`path()`/`scalar_forced()` runtime check semantics with
  `ANIO_SIMD_DISABLE` override, `U64_MAX` not-found sentinel for scans,
  classification kinds `1..5` and clipped 32-bit masks, strict UTF-8
  validation and invalid-sequence start index, `copy_bytes`/`fill_bytes`
  range validation that returns `false` without modifying the destination on
  invalid/freed handles or out-of-range offsets, scalar reference outputs
  matching SIMD outputs, and no loop/op/fd/std.os state.
- Module ids `anio`, `anio.tcp`, `anio.op_tcp`, `anio.dns`, `anio.dns_tcp` and `anio.uring`,
  and for every exported function the exact name, parameter types, return type
  and effect set in §3 (and `anio.signal`).
- Provider selection: `ANIO_BACKEND` values `epoll` (default), `io_uring`
  (alias `uring`), `auto`, `iocp`; unknown values fail with `0` and `EINVAL`;
  `loop_new_with_backend(0..3)`; `loop_backend` reports `1` epoll, `2` IOCP,
  `3` io_uring; `io_uring`/`auto` fall back to epoll on setup failure while
  `loop_fallback_error` returns the recorded positive errno and
  `loop_provider_requested` the requested id; `ANIO_IO_URING_DISABLE=1` forces
  the probe to `ENOSYS`; `io_uring_probe_raw` exercises raw
  setup/enter/register and `io_uring_probe` also verifies mapped ring init.
- DNS helpers: `build_query`/`parse_response` wire semantics (A/AAAA/CNAME,
  compression pointers with loop/bounds rejection, section-count and packet-size
  limits, TTL/TC/rcode, malformed input returns `0`), opaque
  result/resolver/cache handles, multi-nameserver resolv.conf text/file parsing
  (`attempts`/`timeout`/`rotate`), bounded TTL/LRU cache with optional negative
  caching and entry kinds/purge/live counts, `submit_query`/
  `build_query_edns`/OPT response accessors (`result_edns_present`/`payload`/
  `version`/`ext_rcode`/`flags`/`do`, combined `result_rcode`/
  `result_extended_rcode`), resolver EDNS/TCP-fallback toggles,
  `submit_query`/`submit_query_edns`/`submit_query_with`/
  `submit_query_with_index` returning op ids with loop-owned socket cleanup on
  completion/expiry/cancel, `op_response`/`take_result` (transaction-id
  checked), `resolve`/`resolve_with` fallback/retry wrappers with TC=1
  DNS-over-TCP retry through `anio.dns_tcp.query_tcp` (2-byte length prefix,
  connect/send/recv deadlines, 65535 cap, connection close, mapped
  `last_errno` codes `110`/OS errno/`100101`/`100102`/`100103`),
  `resolve_follow` CNAME-chain following with loop protection and
  `resolve_with_cache` cache integration.
  Limits: IPv4 nameserver transport over connected UDP (epoll/io_uring
  readiness backends, including `ANIO_IO_URING_DISABLE=1` epoll fallback), no
  search-domain application/hosts/IPv6 resolver transport; DNS-over-TCP
  fallback is a single query per connection to the same nameserver and
  DNS-over-TLS is not implemented.
- TCP operation helpers: `anio.op_tcp` submit/kind/data functions with stable
  op ids, completion result/error conventions, `op_data` snapshot copy,
  cancellation/deadline cleanup of epoll registration and owned buffers, and
  `poll` dispatching ready events to pending action ops without changing the
  ready-event count.
- TLS transport helpers: `anio.tls` client/server constructors over caller-owned
  fd, `handshake_start`/`read_start`/`write_start` op kinds `4110..4112` with
  action-6 cleanup, `step` driving non-blocking TLS I/O after `poll`, stable
  TLS op error codes `100001..100009` (and `110` deadline expiry), peer-close
  EOF semantics, `op_data` plaintext snapshots, `cancel`/`close` semantics,
  session ticket save/offer/queries, and provider fallback (`0` constructors
  with `provider_last_error()`). Limits: Linux epoll only, one pending op per
  connection, 1 MiB writes, caller-owned fds, and no stepwise `close_notify`
  output primitive (documented minimal `std.tls` gap).
- Stable loop-handle validity rules (`0`, stale, freed and forged handles rejected), positive
  non-zero timer ids, reserved token `0` filtering, and event-mask bit values
  `1/2/4/8` via the constant accessors.
- The operation model: `op_begin`/`op_finish`/`op_cancel`/`op_state` and
  field accessors, `op_pending_count`, `completion_count` and five completion
  field accessors, `clear_completions`, and `err_timeout() == 110`; monotonic
  per-loop never-reused ids, cross-loop/forged/freed rejection, deterministic
  state transitions, deadline expiry in `poll` with deterministic ordering and
  at most 64 expiries per poll, and the fixed 4096-record bounded completion
  queue with out-of-range reads returning `0`.
- Stable token mapping through `ready_token`: timer tokens equal the id
  returned by `timer_start`, and caller-supplied nonzero I/O tokens registered
  with `add_fd` are returned unchanged on readiness.
- A completion/ready list with result/error reporting: `poll` returns the
  ready count or `-1`; each entry yields token plus event mask; timer events
  use bit `8`, I/O events use read/write/error bits; socket helpers report
  errors through return sentinels plus `last_errno()`.
- Timers use monotonic time (`std.time.monotonic_ns`), one-shot and repeating
  semantics, per-poll firing caps and deterministic cancellation via
  `timer_stop`.
- The `anio.file` module surface: module id `anio.file`, exact exported
  signatures/effects above, plain-op kinds `8193..8199`, result/error
  conventions (including owned `bytes` handle results for `submit_read_file`
  and errno values `ENOENT`/`EACCES`/`EISDIR`/`EINVAL`/`EBADF`/`EFBIG`/
  `ENAMETOOLONG`/`ECANCELED`), pool bound to one loop with bounded
  workers/queue/job table, `harvest`/`poll` completion delivery on the loop
  thread, deterministic cancel/deadline cleanup with late-result discard, and
  `pool_shutdown`/`pool_free` join/release semantics with no leaked fds or
  result handles.
- `loop_wake` and `loop_stop` wake a blocked `poll` (eventfd on epoll/io_uring,
  `PostQueuedCompletionStatus` key 0 on IOCP) and cause `poll` to return
- Provider selection: `ANIO_BACKEND` values `epoll` (default), `io_uring`
  (alias `uring`), `auto`, `iocp`; unknown values fail with `0` and `EINVAL`;
  `loop_new_with_backend(0..3)`; `loop_backend` reports `1` epoll, `2` IOCP,
  `3` io_uring; `io_uring`/`auto` fall back to epoll on setup failure while
  `loop_fallback_error` returns the recorded positive errno and
  `loop_provider_requested` the requested id; `ANIO_IO_URING_DISABLE=1` forces
  the probe to `ENOSYS`; `io_uring_probe_raw` exercises raw
  setup/enter/register and `io_uring_probe` also verifies mapped ring init.
- Thread-safe cross-thread paths: `loop_post` enqueues ready events (nonzero
  token/events) for delivery by the loop thread's next `poll`; `loop_post_cancel`
  requests cancellation of a pending op (processed on the loop thread, no
  completion); `loop_post_stop` requests loop stop (processed on the loop
  thread; `poll` returns `0` with ready state cleared). Each returns `false`
  on invalid/freed/stopped loops or a full queue. `loop_shutdown` /
  `anio.worker.shutdown` cancel pending ops, clear timers, stop and wake on the
  loop thread and return the cancelled op count.
- Worker helpers in `anio.worker` (`poll_bounded`, `run_until_stopped`,
  `shutdown`) operate on one loop owned by the calling worker thread; multiple
  loops may run concurrently on separate `std.thread` workers.
- Multiple listeners may be created on distinct ports (including ephemeral
  `port 0`) with `listen_v4`; each may be registered with its own loop/worker.
- No hidden fd or per-loop memory leaks in the loop: `loop_new` releases
  partial fds/buffers on failure; `loop_free` closes loop-owned
  epoll/wakeup fds (or IOCP port or io_uring ring + wake eventfd), cancels/
  drains pending IOCP requests best-effort, destroys the io_uring ring and
  frees its request table, frees owned action-op/request buffers, the timer
  heap, the receive-data buffer and the loop `std.mem` arena (state block and
  ready/op/completion/registration tables); `listen_v4` closes its fd on
  failure; `loop_free` never closes caller-owned fds (except `submit_close`
  fd ownership transferred to the kernel on successful submission).
- No hidden allocation on the epoll `poll` hot path; allocation happens in
  `loop_new`, when `timer_start` exhausts timer slots (geometric table doubling
  via `bytes.reserve` + `bytes.set_len`, up to 524288 slots) or grows/rebuilds
  the timer id-hash table (up to 1048576 entries), and when `op_begin` grows the
  op table (geometric doubling up to 16384 slots). IOCP `poll` only grows the loop receive-data buffer when a
  completed recv payload is appended; deferral/ready buffers are preallocated.
- Single-threaded loop ownership: loop-mutating functions are loop-thread only;
  errno via `last_errno()` is thread-local. Cross-thread interaction is limited
  to `loop_post`, `loop_post_cancel`, `loop_post_stop`, `loop_wake` and
  `loop_stop`; the loop handle must stay valid (not freed) while any other
  thread may still call them. General cross-thread mutation, operation
  submission or completion inspection is not guaranteed.

Explicitly **not** guaranteed at the current surface (baseline snapshot
`ecb4328` plus the unreleased operation model, TCP-op helpers and async file
module):

- No closure-based callback API and no `(fnref ...)` completion callbacks yet;
  only the polling/ready-event model exists.
- No multiple in-flight operations on one fd or per-fd operation queues; TCP
  operation support is limited to connect/accept/single recv/send (no
  shutdown/close op, no streaming/gather send, no UDP op integration, no
  cross-thread submission). Op cancellation covers operations, not fds.
- No process-wide monotonic op-id counter across loops (ids are monotonic per
  loop and isolated by loop tag); no per-op deadline refresh/extend; no
  individual completion pop; no completion queue growth beyond 4096 records and
  no retention of arbitrarily old recycled op slots.
- No thread-safe op submission or cross-thread completion; loop mutation stays
  single-threaded.
- The Phase 2 opt-in io_uring slice implements batched submit/harvest,
  registered files/buffers, SQPOLL (with configurable idle and recorded
  standard-submit-path fallback), `SINGLE_ISSUER`, deferred taskrun, multishot
  accept/recv with a provided buffer ring, fixed-file/fixed-buffer operations,
  `IORING_OP_ASYNC_CANCEL` for raw opt ops, `IOSQE_IO_LINK` chains /
  `IOSQE_CQE_SKIP_SUCCESS` with chain status queries and sequential epoll
  fallback plus the explicit-loop-option fire-and-forget CQE-skip slice
  (`uring_set_cqe_skip`, `submit_*_cqe_skip`, requested/submitted/rejected
  counters and recorded rejection errno), and regular-file async operations (`open`/`read`/`write`/`close`/
  `stat` via raw opt-ring kinds `25..29` when the backend is io_uring, with
  capability probes `io_uring_file_probe`/`io_uring_file_capabilities`/
  `io_uring_file_capability_error`, `uring_file_check` preflight and
  `uring_file_fallback_count`/`error`/`reason` accounting plus
  `ANIO_IO_URING_FILE_DISABLE`), with per-host capability probes and explicit
  epoll fallback/reason. On io_uring loops the regular-file route enables its
  64-slot `IORING_REGISTER_FILES` table by default (reusing
  `uring_register_file`'s slot lifecycle/teardown), submits read/write SQEs
  with `IOSQE_FIXED_FILE` bound to a reused slot per fd, and releases slots on
  successful close completion before the close returns; fixed fallback reasons
  `7` (registration unsupported/disabled), `8` (slots full, `EMFILE`) and `9`
  (slot update failed) route that operation through the worker pool with the
  existing counter/error/reason and fd lifecycle semantics. New probes/counters
  are `io_uring_file_fixed_probe`, `uring_file_fixed_slots`,
  `uring_file_fixed_active`, `uring_file_fixed_slots_used`,
  `uring_file_fixed_ops` and `uring_file_last_submit_reason`; diagnostic
  `ANIO_IO_URING_FILE_FIXED_DISABLE=1` simulates fixed-file unavailability.
  Covered by `make uring-file-fixed-test`
  (`tests/anio_uring_file_fixed_smoke.py`).
  Not guaranteed/implemented yet: SQPOLL CPU affinity, provided buffer
  incremental/bundle modes, adaptive busy polling, and kernel async-cancel for
  legacy high-level ring requests (still dead-letter drained).
  Raw opt resources are bounded (64 SQ entries, 128 shared request slots, 64
  file slots, 64 registered buffers <= 1 MiB each, one provided buffer ring
  <= 64 entries x 64 KiB); legacy high-level requests share the 128-request
  table with internal wait timeouts/fd poll registrations.
- No unified UDP operation API or thread-pool fallback yet; `anio.udp`
  provides connected-datagram helpers plus unconnected `sendto`/`recvfrom`
  with per-datagram destination and source reporting
  (`recvfrom_peer_ip`/`recvfrom_peer_port`) driven by `add_fd`, and real
  IPv4 multicast membership/TTL/loopback helpers
  (`set_membership_v4`/`join_membership_v4`/`leave_membership_v4`,
  `set_multicast_ttl`/`set_multicast_loop`,
  `get_multicast_ttl`/`get_multicast_loop`) on bound sockets via AnLangCode
  `std.os` `setsockopt_ip_mreq`/`setsockopt_ip_u8`/`getsockopt_ip_u8`
  (`make udp-multicast-test` exercises real loopback group send/receive);
  `anio.dns` adds one loop-owned connected-UDP receive action (`aux3 = 5`,
  kind 4101) for async DNS queries on the epoll readiness path, and `anio.tls` adds externally stepped
  TLS transport action `aux3 = 6` (kinds `4110..4112`) on the epoll readiness
  path. DNS exports add multi-nameserver IPv4 resolver configs
  (`attempts`/`timeout`/`rotate`), bounded TTL/LRU caching with optional
  negative entries, CNAME chain following and cache-integrated resolution over
  repeated kind-4101 ops, plus EDNS(0) OPT requests with configurable payload
  (default 1232), response OPT/extended-rcode parsing and TC=1 DNS-over-TCP
  retry via `anio.dns_tcp` (2-byte length prefix, connect/send/recv deadlines,
  65535 cap, connection close, mapped `last_errno`); search-domain
  application, `/etc/hosts`, IPv6 resolver transport and DNS-over-TLS are not
  implemented yet. TLS transport limits: one pending op per connection, 1 MiB writes,
  caller-owned fds, no TLS readiness on IOCP, and no stepwise `std.tls`
  `close_notify`/`shutdown_step` output primitive (local `close` is a local
  teardown while peer `close_notify` is recognized on read). Unix sockets and
  remaining async filesystem helpers (`stat`/`rename`/`unlink`/`mkdir`) remain
  future work; async file open/read/write/append/close and whole-file helpers
  live in `anio.file` on a `std.thread` worker pool used on the portable path
  for all backends rather than native overlapped/io_uring file I/O. The Linux
  epoll, Linux io_uring and Windows IOCP (socket overlapped subset,
  interpreter-verified) backends exist today.
- IOCP limits in this slice: one in-flight submission per fd, 64
  registrations/64 pending slots, 256 runtime requests, copied string
  recv/send buffers, no overlapped file/UDP wrappers, no per-request cancel,
  no Windows native codegen build; see [IOCP.md](IOCP.md).
- No cross-thread loop mutation or thread-safe operation submission/completion
  queue; cross-thread interaction is limited to ready-event posts
  (`loop_post`), cancel/stop requests (`loop_post_cancel`/`loop_post_stop`,
  epoll/io_uring; IOCP ready-event posts only) and `loop_wake`/`loop_stop`.
- No `SO_REUSEPORT` / same-port multi-listener support: AnLangCode `std.os`
  does not expose the socket option; multiple listeners use distinct ports.
  POSIX signal integration is one-shot `signal_watch` self-pipe watches on
  epoll/io_uring (SIGKILL/SIGSTOP and non-POSIX/IOCP rejected); there is no
  `signalfd`, signal mask, `sigwait` or process-wide signal dispatcher, and
  signals arriving while the self-pipe is full may be coalesced/dropped.
- No fd embedded in loop handles or timer ids; TCP fds stay caller-owned.
- No ordering guarantee among I/O events, or between timers with equal
  deadlines.
- No injectable clock or deterministic timer-advance hook for tests yet;
  timers read `std.time.monotonic_ns` directly.
- No guarantee that events beyond the per-poll caps (64 timer firings,
  128 total ready entries, bounded `epoll_wait` batch) are retained across
  polls, except that cross-thread `loop_post` records remain in the loop-owned
  pipe (and signal self-pipe bytes remain in that pipe) until a later `poll`
  drains them.

## 8. Conformance and verification

The stable surface is checked by the repository tests:

```sh
cd /home/zwy/dev/anio
ANLANG_ROOT=/home/zwy/AnLangCode make test      # tests/anio_timer_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make simd-scan-test # tests/anio_simd_scan_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make simd-bench-test # tests/anio_simd_bench_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make negative-matrix-test # tests/anio_negative_matrix_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make tcp-test  # tests/anio_tcp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make op-test       # tests/anio_op_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make op-tcp-test   # tests/anio_op_tcp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make udp-test      # tests/anio_udp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make udp-unconnected-test # tests/anio_udp_unconnected_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make udp-multicast-test # tests/anio_udp_multicast_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make pipe-test     # tests/anio_pipe_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make dns-test      # tests/anio_dns_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make dns-tcp-test  # tests/anio_dns_tcp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make dns-cache-test # tests/anio_dns_cache_smoke.py (runs uring-eval-abort-test first)
ANLANG_ROOT=/home/zwy/AnLangCode make uring-eval-abort-test # tests/anio_uring_eval_abort_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make net-advanced-test # tests/anio_net_advanced_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make signal-wakeup-test # tests/anio_signal_wakeup_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make loop-hooks-test # tests/anio_loop_hooks_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make tls-transport-test # tests/anio_tls_transport_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make file-test     # tests/anio_file_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make iocp-test     # tests/anio_iocp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make mem-test      # tests/anio_mem_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make uring-test    # tests/anio_uring_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make uring-stress-test # tests/anio_uring_stress_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make bench-matrix-test # tests/anio_bench_matrix_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make bench-workloads-test # tests/anio_bench_workloads_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make uring-bench-test # tests/anio_uring_bench_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make uring-busypoll-test # tests/anio_uring_busypoll_smoke.py
```

`make simd-scan-test` runs `tests/anio_simd_scan_smoke.py` in interpreter
and native modes (baseline plus `--cpu native`) with identical output, native
ASan/LSan and a separate `ANIO_SIMD_DISABLE=1` scalar-forced interpreter/native
parity pass. It checks feature constants/runtime flag toggling, scan/
classification/header/UTF-8 vectors and scalar-vs-SIMD parity across length
boundaries, copy/fill validation and untouched destinations on rejection,
checksum parity with AnLangCode `std.hash`, `/proc/self/fd` stability, and
prints `SIMD_SCAN_CAPS`, `SIMD_SCAN_DIGEST`, per-case
`SIMD_SCAN_PASS case=<name>` and `SIMD_SCAN_OK`.

`make simd-bench-test` runs `tests/anio_simd_bench_smoke.py`: the pure-AnLang
benchmark driver `bench/anl/anio_simd_bench.anl` is executed in interpreter
and native modes (baseline and `--cpu native`) with default and
`ANIO_SIMD_DISABLE=1` scalar-forced caps (`path=1 features=7 width=32` vs
`path=0 features=1 width=0`), requiring identical canonical `result`/`sink`
values and `SIMD_BENCH_DIGEST` across all runs and per-row `parity=ok` for all
12 workloads; native ASan/LSan runs and invalid-argument rejection are also
checked. It then exercises `bench/simd_runner.py` (`--mode quick`,
`baseline` and `native` profiles, schema-1 JSON + Markdown) requiring
recomputed medians/throughput from raw repetitions, a passing parity block,
and truthful positive and strict negative `GATE status=PASS|FAIL` output:
the positive case uses the default `min_throughput_ratio=0.97` and prints the
threshold, while the negative case uses an explicit unreachable threshold and
requires non-zero exit with a non-empty `failed_cells` list; zero/negative
thresholds are rejected. `make simd-bench` runs the full mode and writes
`bench/results/2026-12-22-simd-zwy-unbuntu26.json`: scalar/SIMD parity PASS,
default 0.97-gate PASS with no failed cells, large measured speedups on
scans/copy/fill/UTF-8, 3.48-3.65x `find_header_end` after inlining the SIMD
newline scan, 1.21-1.29x `classify_mask`, and ~1.0x `fnv1a64`/`adler32`; no
public API changes and no Phase 2/non-Linux claim. The test prints
`SIMD_BENCH_PASS case=<name>` markers for capabilities, parity, ASan,
arguments, runner artifacts and the negative gate.

`make negative-matrix-test` runs `tests/anio_negative_matrix_smoke.py` in
interpreter and native modes with identical line-by-line output and a native
AddressSanitizer/LeakSanitizer pass when `libasan` is available. Its
table-driven generated program contains 104 negative/boundary cases across
loop invalid/freed/forged handles, timers, op model unknown/cancelled ids, fd
duplicate/unknown/out-of-range registration, io_uring-on-epoll `ENOSYS`/`EINVAL`
and `ANIO_IO_URING_DISABLE=1` fallback, signal invalid signals/duplicate
unregister, DNS invalid hostnames/timeouts, UDP/TCP invalid addresses/ports/fds
and worker invalid parameters; every case asserts its stable return/errno and
fd/pending/timer/completion invariants and prints `NEG_CASE ok=<api>.<case>
errno=<n>` followed by `NEG_MATRIX_OK cases=104`.

`make loop-hooks-test` runs `tests/anio_loop_hooks_smoke.py` in interpreter
and native modes with identical line-by-line output on explicit epoll,
io_uring and `ANIO_IO_URING_DISABLE=1` epoll-fallback loops: prepare/check
registration order, idle non-blocking branch and skip with pending timers or
ready events, timer/timeout wait computation, registration/duplicate/invalid
kind/handle/loop rejection, queries and slot-reuse ordering, stale/forged/
cross-loop handles, nested run/run_once rejection, register/unregister during
a phase, stop from prepare/idle/check and `run` until stop, wakeup
interrupting poll, `/proc/self/fd` leak checks, raw `LOOP_HOOKS_PASS case=...`
markers and `LOOP_HOOKS_OK`, with a native ASan/LSan pass when `libasan` is
available.

`make test` builds and runs an interpreter and native AnLang program covering
one-shot timers, repeating timers, cancellation, ordering, timeout, stop-before
fire, loop free/stale-handle behavior and event constants. `make tcp-test` covers
`anio.tcp` loopback listen/accept/connect/send/recv/shutdown/close plus
`add_fd`/`remove_fd` readiness. `make op-test` covers operation begin/finish,
states and accessors, cancel and illegal transitions, unknown/forged/cross-loop
/freed-loop rejection, deadline expiry and ordering, non-blocking poll,
monotonic never-reused ids, timer/fd integration, bounded 1000-cycle reuse
with completion clearing, and an AddressSanitizer native pass when `libasan` is
available. `make op-tcp-test` covers loopback TCP connect/accept/recv/send op
submissions, readiness/`ready_events` observation, payload/token/result
verification, `op_data`, deadline timeout with `err_timeout()`, deterministic
cancel with fd reuse, stale/forged/negative/cross-loop/duplicate rejects and
completion queue bounds/clear in interpreter and native modes (with an
AddressSanitizer native pass when `libasan` is available). `make file-test` covers
`anio.file` pool lifecycle/validation, cross-loop and stale-handle rejection,
async open/read/write/append/close and whole-file helpers, 1.15 MiB binary
read/write/append round-trips, 12 concurrent jobs, errno mapping
(`ENOENT`/`EACCES` (when non-root)/`EISDIR`/`EINVAL`/`EBADF`), deadline expiry
with late-result discard, pending/direct cancellation, bounded queue/job
capacity, repeated pool cycles, `/proc/self/fd` leak checks and ASan native
pass in interpreter and native modes; a generated native-only FIFO program
covers blocked-worker deadline expiry and deterministic queued/running
cancellation with real threads (the interpreter spawns workers synchronously).
`make dns-test` covers DNS wire query vectors and invalid host/qtype rejects,
A/AAAA/CNAME/compressed-name/TTL/multi-answer/NXDOMAIN/TC response parsing,
malformed packets (short header, QR=0, bad label type, out-of-range and looping
compression pointers, truncated rdata, answer-count bound), resolver
config/resolv.conf text and file loading, bounded TTL cache put/get/TTL/LRU
eviction/remove/clear, and async queries against a local Python UDP mock
(A/AAAA/CNAME/NXDOMAIN/TC/malformed/id-mismatch), deadline timeout
(`err_timeout()` with owned-fd cleanup), deterministic cancellation with no
completion, resolver-handle integration and `resolve_with` in interpreter and
native modes. `make dns-tcp-test` (`tests/anio_dns_tcp_smoke.py`) covers
TC=1 UDP replies retried over TCP to the same local nameserver with a 2-byte
length prefix and full answer parsing, EDNS(0) OPT request payloads (default
1232 and configurable 1400) and response OPT/DO/extended-rcode parsing,
resolver EDNS/TCP-fallback toggles, TCP deadline timeout, connect failure
(ECONNREFUSED), peer close, malformed/zero length prefix and truncated body
mapping through `last_errno()`/`tcp_error_name()`, local 65535/EINVAL rejects,
and epoll/io_uring/`ANIO_IO_URING_DISABLE=1` fallback parity in interpreter and
native modes (raw `DNS_TCP_PASS case=...` markers and `DNS_TCP_OK` summary). `make
dns-cache-test` (`tests/anio_dns_cache_smoke.py`) covers
A/AAAA/CNAME wire and query paths, malformed-packet bounds (question/section
counts, oversize packet, pointer bounds/self/loops, rdlength/CNAME mismatch),
multi-nameserver resolv.conf parsing and options, nameserver list limits,
multi-nameserver timeout fallback/retry, CNAME chain following with loop
protection, negative cache configuration/entry kinds/purge/independent
handles, and `resolve_with_cache` positive/NXDOMAIN/disabled-negative behaviour
in interpreter and native modes on both epoll and io_uring (with epoll fallback
marker when io_uring is unavailable). `make uring-eval-abort-test`
(`tests/anio_uring_eval_abort_smoke.py`) deterministically queues a DNS reply,
sleeps past the 20 ms op deadline and asserts the harvested completion wins on
both backends while a silent peer still expires with `err_timeout()`; the
`dns-cache-test` target runs it first (fix commit `2262d84`). `make net-advanced-test` covers multiple listeners on distinct ephemeral
ports each served by its own loop+`std.thread` worker, four independent
loopback client workers through `anio.op_tcp`, cross-thread `loop_post`
ready events (FIFO tokens/events), blocked-`poll` wakeup via `loop_wake`,
cross-thread `loop_post_cancel`/`loop_post_stop`, `loop_shutdown` graceful
shutdown (pending action/generic ops cancelled, timers cleared, listener fd
unregistered, loop reusable), and `anio.worker` helpers (`poll_bounded`,
`run_until_stopped`, `shutdown`) in interpreter and native modes. `SO_REUSEPORT`
same-port listener sharing is intentionally not exercised (documented `std.os`
gap). `make signal-wakeup-test` covers thread-safe `loop_post`/
`loop_post_cancel`/`loop_post_stop`/`loop_wake` on both epoll and io_uring
(including bursts beyond the 128-entry ready cap, four-worker post stress,
cross-thread timer wakeup preserving the pending timer, stop/cancel races and
idempotent `loop_free`), plus POSIX signal watches for SIGINT/SIGTERM/SIGUSR1
(kind `4120` completions, `event_signal` ready entries, `anio.signal.dispatch`
callbacks, cancel-before/after-raise suppression, `loop_shutdown` cancellation
and self-pipe cleanup) in interpreter and native modes, with a native
AddressSanitizer/LeakSanitizer pass when `libasan` is available. `make
tls-transport-test` runs real loopback TLS against both
in-loop AnLang client/server connections and a Python TLS server: handshake,
ALPN/SNI/certificate query, multi-record encrypted echo, bounded `max_len`
read buffering, partial-write/backpressure `EAGAIN` fallback, session ticket
resumption, graceful peer close (`close_notify` -> EOF `0/0` +
`state_peer_closed`, write rejected `err_tls_closed`), hostname verification
failure (`err_tls_verify`), handshake/read deadline expiry (`err_timeout()`
`110`), wrapper and direct `op_cancel`, peer close/malformed-handshake errors,
invalid handles/wrong-state ops/idempotent close and provider fallback
(`provider_last_error()`), in interpreter and native modes. `make iocp-test`
exercises the backend/API surface on Linux (epoll compatibility, `loop_wake`,
ready metadata, submit-helper fallbacks) in interpreter and native modes. `make
mem-test` covers repeated loop/op/timer create/release cycles, forged and stale
handle rejection (including a live non-loop `bytes` handle and tagged forgeries),
op-slot growth/reuse, timer-heap capacity reuse, pending-resource cleanup on
`loop_free`, and a native AddressSanitizer/LeakSanitizer pass with leak
detection enabled. `make uring-test` runs `tests/anio_uring_smoke.py` in
interpreter and native modes (with an AddressSanitizer native pass when
`libasan` is available): it asserts the raw `io_uring_setup`/`enter`/`register`
probe, runs the shared loop/timer/fd/op scenario on both epoll and io_uring
backends, exercises io_uring connect/accept/zero-copy read/write/poll/close/
timeout and legacy recv/send completion mapping, verifies cancel and deadline
late-CQE dead-letter cleanup, checks `ANIO_BACKEND` provider selection and
explicit `ENOSYS` fallback via `ANIO_IO_URING_DISABLE=1`, and prints a visible
`SKIP io_uring unavailable` marker (while still testing epoll fallback) when
the host kernel/qemu rejects io_uring. `make uring-stress-test` runs
`tests/anio_uring_stress_smoke.py` with a parity profile (reduced identical
workload in interpreter and native with compared outputs) and a native-only
full profile, plus an AddressSanitizer/LeakSanitizer native pass when
`libasan` is available. It covers both epoll and io_uring loops with thousands
of op begin/finish/cancel cycles (`3000` finish/cancel pairs plus a `130`-op
batch per backend in the full profile), deadline expiry batches, cancellation
and deadline dead-letter reclaim, `2000`-timer and `64`-repeating timer storms,
`1000` fd register/unregister cycles per backend with late poll dead-letter
accounting, `96` loop create/destroy cycles exceeding the 64-slot ring table,
counter invariants (`pending_requests`, `dead_letters`, `cq_harvested`,
`cancels`, `loop_timeouts`, pending/completion counts) and a `/proc/self/fd`
leak check; error paths cover negative/unknown fds, duplicate finish/cancel,
closed-fd `EBADF` completion, raw `std.os` ring and loop request/fd-table
`EAGAIN` saturation with recovery, and a separate process asserting explicit
`ANIO_IO_URING_DISABLE=1` `ENOSYS` probe/fallback/skip. The interpreter's fixed
1,000,000-step budget keeps full-size counts native-only (matching
`docs/BENCHMARKS.md`), while interpreter/native parity uses the reduced
profile. `make uring-opt-test` runs
`tests/anio_uring_opt_smoke.py` in interpreter and native modes with identical
output (capability probes with truthful SKIP lines, explicit epoll fallback
with recorded reason/errno, batched NOP submit/harvest, fixed-file/fixed-buffer
ops with caller-buffer copyback and `ready_data`, SQPOLL, multishot accept and
multishot recv with provided buffer ring and async-cancel cleanup, plus the
pure-AnLang `bench/anl/anio_uring_opt_bench.anl` schema-1 comparison JSON,
lenient positive and strict negative gate output and an
`ANIO_IO_URING_DISABLE=1` skip/fallback run); the committed measured sample is
`bench/results/linux-uring-opt-2026-12-22-zwy-unbuntu26.json` and is
summarised in [BENCHMARKS.md](BENCHMARKS.md). `make uring-sqpoll-test` runs
`tests/anio_uring_sqpoll_smoke.py` in interpreter and native modes with
identical output and raw `SQPOLL_CAP`/`SQPOLL_PASS` markers: option parsing
and invalid-bit rejection, capability detection (all eight feature bits),
`ANIO_IO_URING_SQPOLL_IDLE`/force-errno switches, SQPOLL/`SINGLE_ISSUER`/
deferred-taskrun setup plus real kernel rejection of the SQPOLL+deferred
combination and simulated `EPERM`/`ENOSYS`/`EINVAL` fallback to the standard
submit path with recorded errno/count, epoll/io_uring submit-completion
correctness, explicit epoll fallback with reason `1`/`10`, and per-case
`/proc/self/fd` leak checks. `make bench-matrix-test` runs the benchmark drivers in quick
interpreter+native mode, then the full matrix (`bench/run.sh --matrix --reps 5`)
and validates `bench/results/<date>-<host>.json`/`.md`: medians recomputed from
raw runs, Phase 1 gate ratios/geomeans, Phase 2 target status and unverified
workload lists (100k timers, 10k timer cancellations, TCP/UDP echo, 1k DNS
burst and RSS per 1k timers/connections against libuv/Asio). It validates the
measurement and honest reporting; the committed 2026-12-22 result is a Phase 1
gate FAIL on the 1k concurrent DNS burst (all timer/cancellation/TCP/UDP/RSS
cells pass in that run) and Phase 2 NOT_MET, so no parity or +30-50% claim is
made. The same IOCP program is run on the Windows 10 VM through
the host kernel/qemu rejects io_uring. `make uring-bench-test` runs
`tests/anio_uring_bench_smoke.py`: it invokes the pure-AnLang benchmark
harness (`bench/run_uring.sh`) in quick mode on both epoll and io_uring
backends and asserts schema-1 JSON under the `linux-` results prefix with
timer/TCP/op rows, p50/p99/RSS metrics and raw runs in interpreter and native
modes (timer/op correctness counts and reported backend ids); it also asserts
that a threshold gate failure exits non-zero and prints measured values, and
that `ANIO_IO_URING_DISABLE=1` records io_uring rows as `skip` with explicit
`SKIP`/`fallback=epoll` markers without fabricating metrics. The full
io_uring/epoll benchmark artifacts and gate/Phase 2 outcome are documented in
[BENCHMARKS.md](BENCHMARKS.md) (`bench/run_uring.sh --full --reps 5` ->
`bench/results/linux-*.json`); no public API surface changes. The same IOCP program is run on the Windows 10 VM through
`tests/anio_iocp_smoke.py --vm`, covering IOCP completion-port setup,
`loop_wake`/`loop_stop` wakeup, timers, `add_fd`/`remove_fd`, `submit_*`
validation/rollback, overlapped accept/connect/send/recv, `ready_data`,
deadline expiry, cancellation and completion records. Raw guest output is
recorded in [evidence/iocp_win10.txt](evidence/iocp_win10.txt). All targets
default `ANLANG_ROOT` to `$(HOME)/AnLangCode`.

The Windows IOCP slice uses the `std.os` builtins `iocp_post` / `iocp_cancel`
exported by AnLangCode main (`9f9e3f0`); on non-Windows these compile to
ENOSYS stubs and are covered by AnLangCode's `tests/iocp_stub_smoke.py`.

`make uring-busypoll-test` runs `tests/anio_uring_busypoll_smoke.py` in
interpreter and native modes with identical output: positive busy-poll hit
skips the blocking wait (no internal timeout SQE), timeout miss expires and
falls through to the normal blocking wait, window `0`/unset preserves existing
behavior with zero spins, over-max requests clamp and record the requested
value, negative/freed loops return `EINVAL`/`EBADF`, epoll and
`ANIO_IO_URING_DISABLE=1` fallback loops return `ENOSYS` with zero counters and
unchanged epoll semantics, facade forwarders are checked, pending requests
return to zero, `/proc/self/fd` is unchanged and a native AddressSanitizer/
LeakSanitizer pass runs when `libasan` is available. The window is bounded
user-space adaptive polling only and does not enable or claim kernel busy-poll
or `IORING_SETUP_SQPOLL` privileges.

`make uring-batch-test` runs `tests/anio_uring_batch_smoke.py` in interpreter
and native modes with identical output plus a native ASan/LSan pass when
`libasan` is available, and a separate `ANIO_IO_URING_DISABLE=1` process
parity check. It asserts high-level and raw opt-ring SQE coalescing (one
`io_uring_enter` flushing multiple queued SQEs, single-SQE flush unchanged, one
harvest draining multiple CQEs), linked `IOSQE_IO_LINK` write→shutdown→close
success and failure chains submitted in one batched enter, partial-submission
and `EINTR`/`EBUSY` retry behavior with `uring_batch_enters`/`submitted`/
`coalesced`/`rejected` deltas, fatal rejection recovery leaving SQEs queued,
batch-size/empty-flush/invalid/freed-loop boundaries, epoll and explicit
fallback parity with recorded fallback error/reason and zero coalescing
counters, and `/proc/self/fd` leak checks; raw markers are
`URING_BATCH_PASS case=<name>` and `URING_BATCH_OK` (with
`URING_BATCH_SKIP case=<name>` when io_uring is unavailable).

A future AnLangCode consumer test, `tests/anio_adapter_smoke.py` invoked by
`make anio-adapter-test`, should exercise the vendored thin adapter
(`anlang/lib/std/anio.anl`) through the same public names: import acyclic
check, loop create/poll/stop/free, timer one-shot/repeat/cancel, fd readiness
via `add_fd`/`remove_fd`/`ready_token`/`ready_events`, token stability, and
vendored header `; vendored from Antruly/anio @ <sha>` matching the pinned
snapshot. That test belongs to AnLangCode; this repository's `make test` and
`make tcp-test` remain the pre-vendor gate.

Pre-vendor checklist for any standard-library vendor PR:

1. Release tag cut in this repository for the snapshot commit.
2. `CHANGELOG.md` entry for the release covering public additions/changes.
3. `docs/STABLE_API.md` updated to match the exported surface and semantics
   exactly, with the snapshot sha and API version current.
4. Vendored snapshot sha recorded; `anlang/scripts/vendor_anio.sh <sha>` run
   in AnLangCode, headers updated to `; vendored from Antruly/anio @ <sha>`,
   and the diff verified idempotent.
5. `make test`, `make negative-matrix-test`, `make tcp-test`, `make op-test`, `make op-tcp-test`,
   `make udp-test`, `make udp-unconnected-test`, `make udp-multicast-test`,
   `make dns-test`, `make dns-tcp-test`, `make dns-cache-test`,
   `make uring-eval-abort-test`, `make net-advanced-test`,
   `make signal-wakeup-test`, `make loop-hooks-test`, `make tls-transport-test`, `make uring-test`,
   `make uring-bench-test`, `make uring-busypoll-test`,
   `make uring-batch-test`, `make uring-stress-test`,
   `make simd-scan-test`, `make simd-bench-test` and `make file-test` green
   here, and the AnLangCode
   adapter conformance test green after vendoring; both changelogs updated.
## 9. References

- [evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md) — cross-platform
  capability matrix, raw Linux/Windows VM logs, screenshot, benchmark reruns
  and known gaps.
- [API.md](API.md) — concise function tables for `anio`, `anio.signal`,
  `anio.tcp`, `anio.op_tcp`, `anio.worker`, `anio.udp`, `anio.pipe`,
  `anio.dns`, `anio.dns_tcp`, `anio.tls`, `anio.uring`, `anio.file` and `anio.simd`.
- [OP_MODEL.md](OP_MODEL.md) — operation states/transitions, id/token
  lifetime rules, deadline semantics, completion queue bounds, error codes and
  memory strategy.
- [OP_TCP.md](OP_TCP.md) — operation-submitting TCP helpers, fd/token/action
  integration, result/error conventions and limits.
- [STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) — normative anio ↔ AnLang standard
  library boundary contract (§3 adapters/vendoring, §4 vendor flow, §7
  stability/versioning).
- [ROADMAP.md](ROADMAP.md) — phases and AnLang integration plan (step 5
  requires this document before vendoring).
- [IOCP.md](IOCP.md) — Windows IOCP backend architecture, completion-port
  lifecycle, overlapped operations, wakeup, socket/file mapping, primitives
  and VM test evidence.
- [ARCHITECTURE.md](ARCHITECTURE.md) — internal loop model, state header,
  timer table/id hash and ready buffer layout.
- [ANLANG.md](ANLANG.md) — AnLang-first implementation boundary and polling
  API overview.
- [CHANGELOG.md](../CHANGELOG.md) — release history and public changes.