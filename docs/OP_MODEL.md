# Operation model: ids, completions, cancellation and deadlines

Status: implemented in `src/anio.anl` (module `anio`), pure AnLang with a
per-loop `std.mem` arena for the state and table storage and a reusable
`bytes`-backed tickless hierarchical timing wheel (with an id hash table and
FIFO due list); Linux epoll, Windows IOCP and Linux io_uring backends share
the same op model, with io_uring integration in `src/anio.anl` and the provider
facade `src/anio_uring.anl` (`anio.uring`). Normative requirements come from
[STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) §2 and RFC Antruly/anio#6.

This document describes the low-level polling/op model exported by the loop:
stable operation ids, per-operation states, deterministic cancellation,
per-operation deadlines, a bounded completion queue and event-driven fd
actions. TCP stream helpers built on this model are specified in
[OP_TCP.md](OP_TCP.md); DNS wire/async query helpers live in `anio.dns`
(`src/anio_dns.anl`, kind `4101`, action `aux3 = 5`; EDNS(0) OPT requests and
response OPT/extended-rcode parsing, multi-nameserver fallback/retry, CNAME
following and cache integration issue repeated kind-4101 ops without adding
action codes; truncated (TC=1) UDP replies are retried with DNS-over-TCP via
`anio.dns_tcp` (`src/anio_dns_tcp.anl`) using `anio.op_tcp`
connect/send/recv action ops, so no new kind or action code is added), and
asynchronous TLS
transport over AnLangCode `std.tls` stepwise handles lives in `anio.tls`
(`src/anio_tls.anl`, kinds `4110..4112`, action `aux3 = 6`), documented in
[API.md](API.md) and [STABLE_API.md](STABLE_API.md). POSIX signal-to-loop
integration lives in `anio.signal` (`src/anio_signal.anl`): one-shot pending
ops of kind `4120` backed by a loop-owned nonblocking self-pipe fed by the
AnLangCode `std.process.signal_watch` handler, completed as signal ready events
(`event_signal()` = `16`) with optional `dispatch` callbacks. Async file
helpers on this model are implemented in `src/anio_file.anl` (module
`anio.file`, kinds `8193..8199`) and described in §8. Existing loop, timer,
ready-event, fd-registration and `anio.tcp` APIs are unchanged. The
network-advanced slice adds graceful bulk cancellation (`loop_shutdown`),
cross-thread ready-event posts (`loop_post`) and cross-thread cancel/stop
requests (`loop_post_cancel`/`loop_post_stop`) processed by the loop thread on
its next `poll` (epoll and io_uring), plus `anio.worker` helpers for one loop
per `std.thread` worker; operations themselves remain loop-thread owned. The
loop hook slice adds ordered idle/prepare/check hook slots and hooked
`run`/`run_once` iterations using static `(fnref NAME)` + `ctx u64` callbacks
(§12).
## 1. Public API

All functions below are in module `anio` (`src/anio.anl`) and have effects
`io alloc`, except `err_timeout()` which is pure `(effects)`. The separate
`anio.file` module completes plain ops through the same records/completion
queue; its functions are listed in §8 and [STABLE_API.md](STABLE_API.md).

| Function | Semantics |
| --- | --- |
| `op_begin(loop i64, kind u32, token u64, deadline_ms i64) -> i64` | Begin a pending operation and return its positive stable id, or `-1` on invalid/freed/stopped loop, negative or overflowing deadline, id exhaustion, or table full at the maximum capacity. |
| `op_finish(loop i64, op i64, result i64, err i64) -> bool` | Transition a pending operation to completed, store `result`/`err`, append one completion record. `false` if not pending, unknown, forged, cross-loop, or the completion queue is full. |
| `op_cancel(loop i64, op i64) -> bool` | Transition a pending operation to cancelled without appending a completion; the terminal record stores `result = -1` and `error = err_cancelled()` (`125`). `false` if not pending/known. |
| `op_cancel_ex(loop i64, op i64) -> i64` | Explicit stable-errno cancellation: `0` when a pending op was cancelled (same transition as `op_cancel`), `EBADF` (`9`) invalid/freed loop, `EINVAL` (`22`) non-positive op id, `ENOENT` (`2`) unknown/stale/cross-loop id, `EALREADY` (`114`) already completed, `ECANCELED` (`125`) already cancelled. No completion is ever appended. |
| `op_state(loop i64, op i64) -> u32` | State: `0` free/unknown, `1` pending, `2` completed, `3` cancelled. |
| `op_token(loop i64, op i64) -> u64` | Operation token, `0` when unknown/evicted/free loop. |
| `op_kind(loop i64, op i64) -> u32` | Operation kind, `0` when unknown/evicted/free loop. |
| `op_result(loop i64, op i64) -> i64` | Stored result, `0` when unknown/evicted/free loop. |
| `op_error(loop i64, op i64) -> i64` | Stored error, `0` when unknown/evicted/free loop. |
| `op_set_aux(loop i64, op i64, a0 u64, a1 u64, a2 u64, a3 u64) -> bool` | Store four `u64` extension fields on a pending op. `false` if not pending/known. |
| `op_aux(loop i64, op i64, idx u64) -> u64` | Read extension field `idx` (`0..3`); `0` when unknown or `idx > 3`. Readable on terminal records until slot recycling. |
| `op_pending_count(loop i64) -> u64` | Number of operations currently in state pending. |
| `completion_count(loop i64) -> u64` | Number of completion records currently queued (`0..4096`). |
| `completion_op(loop i64, idx u64) -> i64` | Operation id of completion `idx`, or `0` out of range. |
| `completion_token(loop i64, idx u64) -> u64` | Token of completion `idx`, or `0` out of range. |
| `completion_kind(loop i64, idx u64) -> u32` | Kind of completion `idx`, or `0` out of range. |
| `completion_result(loop i64, idx u64) -> i64` | Result of completion `idx`, or `0` out of range. |
| `completion_error(loop i64, idx u64) -> i64` | Error of completion `idx`, or `0` out of range. |
| `clear_completions(loop i64) -> u64` | Drop all queued completion records and return the number cleared. |
| `event_signal() -> u32` | Signal ready-event bit `16`. |
| `signal_kind() -> u32` | Reserved signal-watch operation kind `4120`. |
| `signal_start(loop i64, sig i64, token u64, ctx u64) -> i64` | Register a one-shot POSIX signal watch (kind `4120`, `aux0 = sig`, `aux1 = ctx`); returns watch op id or `0`. |
| `signal_stop(loop i64, watch i64) -> bool` | Cancel a pending signal watch without completion (alias in `anio.signal` is `cancel`). |
| `signal_count(loop i64) -> u64` | Pending signal-watch operation count. |
| `hook_prepare()/hook_idle()/hook_check() -> u32` | Pure hook-kind constants `1`/`2`/`3` (effects `(effects)`). |
| `loop_hook_register(loop i64, kind u32, ctx u64) -> i64` | Register an ordered hook slot (kind `1` prepare, `2` idle, `3` check) with user `ctx`; returns a loop-tag/slot/order-tagged positive handle or `0` for invalid/freed/stopped loop, invalid kind, duplicate active `(kind, ctx)`, 64-slot table full or allocation failure. |
| `loop_hook_unregister(loop i64, handle i64) -> bool` | Remove an active hook; `false` for invalid/freed loop or unknown/stale/removed/cross-loop handle. |
| `loop_hook_count(loop i64, kind u32) -> u64` | Active hooks for `kind`; `0` invalid kind/loop. |
| `loop_hook_total(loop i64) -> u64` | Total active hooks; `0` invalid/freed. |
| `loop_hook_handle(loop i64, kind u32, index u64) -> i64` | Handle of the `index`-th active hook of `kind` in registration order; `0` out of range/invalid. |
| `loop_hook_ctx(loop i64, handle i64) -> u64` | Stored ctx for an active handle; `0` invalid/stale. |
| `loop_hook_kind(loop i64, handle i64) -> u32` | Hook kind for an active handle; `0` invalid/stale. |
| `loop_hook_valid(loop i64, handle i64) -> bool` | Active handle membership query. |
| `run_once(loop i64, timeout_ms i64, prepare_cb fn, idle_cb fn, check_cb fn) -> i64` | One hooked iteration: prepare -> idle/conditional timeout -> poll -> check; returns ready-event count, `-1` invalid/freed/nested/syscall error, `0` stopped. |
| `run(loop i64, timeout_ms i64, prepare_cb fn, idle_cb fn, check_cb fn) -> i64` | Repeat hooked iterations until stopped or failure; returns summed ready-event count or `-1`. |
| `err_timeout() -> i64` | Stable deadline-expiry completion error code `110` (`ANIO_ERR_TIMEOUT`). |
| `err_cancelled() -> i64` | Stable cancellation error code `125` (`ANIO_ERR_CANCELLED`; same numeric value as Linux `ECANCELED` and `err_chain_cancelled()`). Stored in `op_result`/`op_error` as `-1`/`125` on cancellation and used as the stable outcome code. |
| `timer_cancel(loop i64, id i64) -> i64` | Explicit stable-errno timer cancellation: `0` cancelled, `EBADF` (`9`) invalid/freed loop, `EINVAL` (`22`) non-positive id, `ENOENT` (`2`) unknown/fired/already cancelled. No timer event is produced. |
| `cancel_fd(loop i64, fd i64) -> i64` | Cancel every pending operation bound to `fd` (action ops with `aux0 == fd`, plain io_uring request slots with that fd and IOCP pending submissions) and unregister `fd` from the loop without closing it. Stable return: `0` cancelled/unregistered, `EBADF` (`9`) invalid/freed loop or negative fd, `ENOENT` (`2`) nothing pending or registered. |
| `close_fd_pending(loop i64, fd i64) -> i64` | Deterministic close-while-pending: cancel all pending operations bound to `fd`, unregister `fd`, then close it. Stable return: `0` closed, `EBADF` (`9`) invalid/freed loop, negative fd or close failure. Pending ops become state `3` with `result -1, error err_cancelled()`, append no completion and emit no ready event. |

Cross-thread control APIs interacting with this model (module `anio`):
`loop_post_cancel(loop, op)` queues a cancellation request from another thread;
the loop thread processes it during the next `poll` by calling `op_cancel`
(same pending -> cancelled transition, no completion, action fd/buffer
cleanup). `loop_shutdown(loop)` runs on the loop thread, calls `op_cancel` for
every pending op, clears pending timers, clears pending signal watches (which
unwatches handlers when their last pending op is removed), sets the stop flag
and wakes a blocked `poll`, returning the number of cancelled ops.
`loop_post`/`loop_post_stop` carry ready-event and stop requests over the same
cross-thread queue (loop-owned nonblocking pipe on epoll/io_uring; IOCP supports
only `loop_post` via `iocp_post`); no operation is created or completed off the
loop thread.

Signal watches (`anio.signal`, module `anio`): `signal_start` lazily creates a
loop-owned nonblocking self-pipe (fields `280`/`288`/`296`), registers its read
end for readiness with internal token `0`, begins a pending op of kind `4120`
with `aux0 = signal number`, `aux1 = user ctx`, `aux2 = aux3 = 0`, and installs
the `std.process.signal_watch` handler on the loop's write fd. The POSIX signal
handler only writes one byte (the signal number) to the pipe. On the next
`poll`, the loop drains the pipe on the loop thread: for each delivered signal,
every pending operation of kind `4120` with `aux0 == sig` transitions pending ->
completed with `result = sig`, `error = 0` (one completion record appended) and
a ready entry is appended with `events = event_signal()` (`16`),
`token = op id`, `ready_result = sig`, `ready_op = op id`. Up to the 128-entry
ready cap applies; completions remain in the completion queue. When the last
pending watch for a signal is completed or cancelled, the loop calls
`std.process.signal_unwatch` for that signal, which restores the previous
disposition. `signal_stop` cancels pending watches via `op_cancel` (no
completion); cancellation suppresses ready entries even if the signal byte was
already written to the pipe. `signal_start` rejects invalid/uncatchable signals
(`1..64`, excluding `SIGKILL` `9`, `SIGSTOP` `19`), stopped/freed loops and
IOCP/non-POSIX backends (`0`); if `signal_watch` fails, the op is cancelled and
`0` returned. Signal ops are loop-thread owned like all other operations;
`anio.signal.dispatch(loop, cb)` is the thin callback walk over the last
`poll`'s signal ready entries (`cb(sig, op_aux(loop, op, 1))`), invoked on the
loop thread immediately after `poll`. `loop_free` unwatches remaining
pending signal watches before closing the self-pipe and freeing its drain
buffer. If the self-pipe write fails with `EAGAIN` the signal byte is dropped
(the handler ignores write errors and never allocates).

io_uring-specific submission helpers (`submit_read`, `submit_write`,
`submit_poll`, `submit_close`, `submit_timeout`) and loop provider selectors
(`loop_new_with_backend`, `loop_fallback_error`, `loop_provider_requested`,
`backend_*`, `io_uring_probe*`, `io_uring_*` stats) are additive public
functions described in [API.md](API.md) and [STABLE_API.md](STABLE_API.md);
their operation kinds and ready-event mapping are listed in §10.

Tokens may be any `u64` at the op layer, including `0`; only `add_fd` reserves
token `0` for the loop's wakeup eventfd (and epoll post-queue pipe). Kinds
may be any `u32`; `anio.op_tcp` reserves kinds `4097..4100` for
connect/accept/recv/send, `anio.dns` reserves kind `4101` for async query
(`anio.dns.submit_query`/`submit_query_edns`) and `anio.dns_tcp.query_tcp`
reuses `anio.op_tcp` kinds `4097..4100` for its connect/send/recv TCP
retry, and `anio.tls` reserves kinds `4110..4112` for TLS
handshake/read/write (`src/anio_tls.anl`), and `anio.signal` reserves kind
`4120` for one-shot POSIX signal watches (`aux0 = sig`, `aux1 = user ctx`,
`aux2 = aux3 = 0`). `aux3` values `1..4` are
`anio.op_tcp` action codes, `5` is the loop-built-in DNS query receive action
(`aux0` socket fd owned by the loop, `aux1` owned receive buffer, `aux2` query
transaction id), and `6` is the externally stepped TLS transport action
(`aux0` caller-owned fd, `aux1` op-owned ciphertext/protocol output buffer,
`aux2` TLS connection handle). A plain op has `aux3 == 0` and its aux fields
are opaque caller data (never freed or interpreted by the loop). For action
ops (`aux3 != 0`), `aux0` is the fd, `aux1` an owned `bytes` buffer handle,
`aux2` a recv max length / send progress offset / DNS query id / TLS
connection handle; the loop unregisters the fd and frees `aux1` on
cancel/expiry/error/send completion/slot reuse as documented in
[OP_TCP.md](OP_TCP.md). For action `5` it also closes the loop-owned socket fd
and clears `aux0`; for action `6` it never runs TLS I/O or closes the
caller-owned fd—ready entries stay visible with token = op id and
`anio.tls.step()` performs the non-blocking TLS work, while expiry/cancel/finish
cleanup (fd unregister, `aux1` free) still happens in the loop.

Stateless scan/copy helpers (`anio.simd`, source `src/anio_simd.anl`) are
plain pure-AnLang functions outside the op table: they allocate no loop state,
introduce no op kinds or action codes, open no fds and never touch deadlines,
completions or readiness. Each accelerated helper (`find_byte`/`find_any`/
`count_byte`, newline/header boundary scans, `classify_mask`/`find_class`,
`utf8_valid`/`utf8_invalid_index`, `copy_bytes`/`fill_bytes`, `fnv1a64`/
`adler32`) has a public `scalar_*` reference (or `byte_in_class`) and a
runtime feature check (`features()`/`available()`/`vector_width()`/`path()`;
`ANIO_SIMD_DISABLE=1` forces the scalar reference paths) so stdlib adapters can
use the same surface on every backend/build target without changing op
semantics. See [API.md](API.md) and [STABLE_API.md](STABLE_API.md); `make
simd-scan-test` checks scalar/SIMD parity in interpreter and native modes, and
`make simd-bench-test` (`bench/anl/anio_simd_bench.anl`,
`bench/simd_runner.py`) validates the scalar-vs-SIMD benchmark driver over all
12 helpers without creating loop/op/fd state; its 2026-12-22 artifact
(`bench/results/2026-12-22-simd-zwy-unbuntu26.json`) reports parity PASS, the
measured scan/copy/fill/UTF-8 gains, 3.48-3.65x `find_header_end` after
inlining the SIMD newline scan, and default 0.97-gate PASS for all 24 cells
(no op model, kind or action-code change).

## 2. Operation states and transitions

Per-operation state values:

| Value | Name | Meaning |
| --- | --- | --- |
| `0` | free/unknown | Empty record, unknown id, evicted/recycled id, or invalid/freed loop. |
| `1` | pending | Operation is active and may be finished, cancelled, or expired by its deadline. |
| `2` | completed | Finished by `op_finish` or deadline expiry; one completion was appended. |
| `3` | cancelled | Cancelled by `op_cancel`/`op_cancel_ex`/`cancel_fd`/`close_fd_pending`; no completion was appended; the record stores `result = -1`, `error = err_cancelled()` (`125`). |

Legal transitions:

| From | Trigger | To | Completion appended | Return |
| --- | --- | --- | --- | --- |
| — | `op_begin` (allocates/initializes slot) | pending | no | id > 0 |
| pending | `op_finish(loop, op, result, err)` | completed | yes (`result`, `err`) | `true` |
| pending | deadline passes and `poll` expires it | completed | yes (result `0`, error `err_timeout()`) | — |
| pending | `op_cancel(loop, op)` / `op_cancel_ex` | cancelled | no | `true` / `0` |
| pending | `cancel_fd(loop, fd)` / `close_fd_pending(loop, fd)` (bound op) | cancelled | no | `0` |
| completed | `op_finish` | unchanged | no | `false` |
| completed | `op_cancel` | unchanged | no | `false` |
| completed | `op_cancel_ex` | unchanged | no | `EALREADY` (`114`) |
| cancelled | `op_finish` | unchanged | no | `false` |
| cancelled | `op_cancel` | unchanged | no | `false` |
| cancelled | `op_cancel_ex` | unchanged | no | `ECANCELED` (`125`) |
| unknown/free/forged/cross-loop | any op operation | unchanged | no | `false` / `0` / `-1` (or `ENOENT`/`EINVAL`/`EBADF` for `op_cancel_ex`) |

All illegal transitions are rejected deterministically without modifying state
or appending a completion. There is no transition back to pending: ids are
never reused.

A completed or cancelled record keeps its state and fields until its slot must
be recycled for a new `op_begin`. After recycling, the old id resolves to state
`0`/unknown and its accessors return `0`. Callers that need long-term results
should read the completion record or the op fields before issuing enough new
operations to evict the slot (or use the completion queue as the record of
finished work).

## 3. Operation ids, tokens and lifetime

- **Encoding**: an operation id is a positive signed `i64` composed of a
  per-loop monotonically increasing 31-bit sequence in the high bits and a
  nonzero 32-bit loop tag in the low bits:
  `id = (seq << 32) | loop_tag`, with `seq` starting at `1`.
- **Monotonic and never reused**: within one loop each successful `op_begin`
  increments `seq` by one. Ids are strictly increasing and are never reused for
  the lifetime of the loop, including after finish/cancel and slot recycling.
  After `2^31 - 1` operations `op_begin` returns `-1` instead of wrapping.
- **Loop tag**: the tag is a 32-bit mixed fingerprint of the full tagged loop
  handle (arena handle plus generation). Distinct live loops receive distinct
  handles; a reused arena address gets a new generation, and freed loops are
  not retained as tombstones. A collision of the 32-bit fingerprint is
  theoretically possible but not observable in normal use. A cross-loop id is
  rejected before scanning the target loop's table because its low 32 bits do
  not match the target loop's tag, and a matching record must also carry the
  exact id.
- **No process-wide counter**: pure AnLang has no hidden global mutable state
  (see AnLangCode `STDLIB_DESIGN.md`), so the counter is per loop. Ids are
  monotonic within each loop and isolated between loops via the loop tag rather
  than globally monotonic across all loops.
- **Token mapping**: `op_begin` stores the caller's `token` unchanged; it is
  returned by `op_token` and copied verbatim into completion records. Tokens
  are independent of ids and may repeat across operations. `token == 0` is
  valid at the op layer. `kind` is stored zero-extended from `u32`.
- **Forged/invalid ids**: negative ids, ids with the wrong loop tag, unknown
  positive ids, and ids from a freed loop are rejected with the failure
  sentinel of each function; no memory outside the loop's owned buffers is
  touched. Record accesses are bounded by the table capacity and validated
  state/id fields.

## 4. Deadlines, timeouts and clock source

- **Clock**: deadlines use the monotonic clock (`std.time.monotonic_ns`,
  `CLOCK_MONOTONIC` on Linux) converted from caller milliseconds. Timers and
  operation deadlines share the same clock source.
- **`deadline_ms == 0`**: no deadline (stored as `0`); the operation only
  finishes through `op_finish`/`op_cancel`.
- **`deadline_ms > 0`**: deadline is `now_ns + deadline_ms * 1_000_000`.
  `deadline_ms` is an `i64`; negative values are rejected with `-1`.
  Overflowing millisecond-to-nanosecond conversion (`deadline_ms >
  18446744073709`) or absolute deadline addition is rejected with `-1` without
  creating an operation.
- **`poll(loop, timeout_ms)` expiry**: after the backend wait returns, `poll`
  fires due timers, collects I/O readiness/completions (epoll readiness, IOCP
  completions, io_uring CQEs) and dispatches ready action ops, then reads the
  current monotonic time and expires operations that remain pending whose
  stored deadline is nonzero and `<= now`. A completion observed in the same
  poll therefore wins over a deadline that elapsed during the wait (for
  example an already-queued DNS reply CQE when a slow interpreter iteration
  crosses the operation deadline); operations with no observed completion
  still expire with `result == 0`, `error == err_timeout()`. Existing loop
  timers fire in the same iteration; operation expiry does not emit ready
  events and does not change the `poll` return value (the ready-event count).
- **Deterministic order**: expired operations are emitted in
  `(deadline_ns ascending, op_id ascending)` order. Up to 64 operations are
  expired per `poll`; if more are due, the remaining operations stay pending
  and are expired on subsequent polls (whose wait is computed as `0` because
  the earliest deadline is already due).
- **Wait computation**: `compute_wait` considers the earliest pending timer
  horizon (or `0` when a timer is already on the due list) and the earliest
  pending operation deadline, and shortens the `epoll_wait` timeout to the
  earliest of those and the caller `timeout_ms`. The wheel horizon is recomputed
  by scanning live timer slots only when marking it dirty (for example after a
  cancelled horizon timer).
  `timeout_ms == 0` remains non-blocking, but `poll` still expires any
  operation whose deadline has already passed. `timeout_ms < 0` waits until the
  earliest timer/operation deadline, I/O readiness, or wakeup.
- **Expiry completion**: an expired operation transitions to completed with
  `result == 0` and `error == err_timeout()` (`110`), copied to a completion
  record, and decrements `op_pending_count`. It is no longer pending and cannot
  be finished/cancelled afterwards. For action ops (`aux3 != 0`) expiry also
  unregisters the fd from epoll and frees the owned buffer before the slot is
  pushed on the reuse list; for DNS query action `aux3 = 5` it closes the
  loop-owned socket fd and clears `aux0` as part of unregistration.
- **Stopped/freed loops**: `op_begin` returns `-1` on a stopped loop; a stopped
  loop's `poll` returns `0` immediately without firing timers or expiring
  operations (unchanged stop semantics). A freed loop rejects all operation
  calls with their failure sentinels and frees its op/completion buffers.
- **Completion queue full**: if the completion queue is full when a deadline is
  due, expiry of that operation pauses (the operation stays pending) until the
  caller clears completions and polls again. No completion is silently
  dropped. `op_finish` returns `false` without changing state when the queue
  is full.

No injectable clock is provided yet; tests use real monotonic time with short
deadlines.

## 5. Completion queue and bounds

- **Record fields** (40 bytes, little-endian `u64` each): `op_id`, `token`,
  `kind`, `result`, `error`. Signed `result`/`error` and `op_id` are stored as
  two's-complement `u64`; `kind` is zero-extended from `u32`.
- **Queue capacity**: fixed at 4096 records (163840 bytes) allocated in
  `loop_new`. Append is FIFO in finish/expiry order. The queue never grows on
  the `poll` hot path or per event; `poll` itself performs no allocation.
- **Bounded retrieval**: completion records are addressed by index
  `0 .. completion_count(loop) - 1`. Indexes outside that range (including
  `UINT64_MAX`), and any access on an invalid/freed loop, return `0` without an
  out-of-bounds access. `clear_completions` resets the count to `0` and
  returns the previous count; calling it again returns `0`. There is no
  individual pop accessor in this version; callers snapshot/consume the range
  and clear.
- **No overflow growth**: appending to a full queue fails as described in §4;
  memory per loop is bounded independent of the number of operations or events.

## 6. Error codes

| Code | Constant | Meaning |
| --- | --- | --- |
| `110` | `err_timeout()` | Operation deadline expired. Completion `result` is `0`, `error` is `110`; op record state becomes completed with the same result/error. `anio.tls.err_tls_timeout()` is an alias for this value. |
| `125` | `err_cancelled()` | Stable cancellation error code (`ANIO_ERR_CANCELLED`, numeric `125`, same value as Linux `ECANCELED` and `err_chain_cancelled()`). A cancelled op record stores `result = -1`, `error = 125` and appends no completion; explicit cancellation APIs return `0` when applied and the stable rejection codes `EBADF` (`9`), `EINVAL` (`22`), `ENOENT` (`2`), `EALREADY` (`114`) or `ECANCELED` (`125`) as documented above. |
| `100001` | `anio.tls.err_tls_invalid()` | TLS invalid argument/state (including write data > 1 MiB). |
| `100002` | `anio.tls.err_tls_unavailable()` | TLS provider/runtime or supported backend unavailable. |
| `100003` | `anio.tls.err_tls_tcp()` | TLS TCP transport failure. |
| `100004` | `anio.tls.err_tls_handshake()` | TLS handshake failure. |
| `100005` | `anio.tls.err_tls_verify()` | TLS certificate/hostname verification failure. |
| `100007` | `anio.tls.err_tls_peer_closed()` | Peer closed transport during handshake / abrupt close. |
| `100008` | `anio.tls.err_tls_io()` | TLS record I/O or allocation failure. |
| `100009` | `anio.tls.err_tls_closed()` | Operation attempted on a closed/failed/peer-closed TLS connection. |

`ANIO_ERR_TIMEOUT` is an anio-stable code (numeric `110`, also Linux
`ETIMEDOUT` by coincidence; it is not a platform errno pass-through). For
`anio.tls`, socket hard errors report raw `std.os` errno values with `result
-1`; provider codes 1..5/7/8 map to `100001..100008`, provider code 6 maps to
`110`, and `provider_last_error()` returns the raw `std.tls` code (constructors
return `0` with provider code 2/5 on unavailable runtime or CA failure). Results
and errors supplied to `op_finish` are caller-defined `i64` values and are
returned unchanged. Validation failures use the documented sentinels (`-1`,
`false`, `0`) rather than errno; loop-module operations do not set or read
errno. `anio.tcp` error reporting through `last_errno()` is unchanged.
`make negative-matrix-test` (`tests/anio_negative_matrix_smoke.py`) pins the
stable negative sentinel/errno matrix for unknown/cancelled/cross-loop/freed op
ids, invalid deadlines, timers, fd registration, io_uring epoll/fallback
errors, signal watches, DNS, UDP/TCP and worker helpers, including
`err_timeout()=110` deadline expiry and `ENOSYS`/`EINVAL`/`EBADF`/`EEXIST`/
`ENOENT` errno expectations.
`anio.file` reports positive POSIX errno values in the completion/op `error`
field (`ENOENT`/`EACCES`/`EISDIR`/`EINVAL`/`EFBIG`/`EBADF`/`ENAMETOOLONG`, plus
`ECANCELED` for queued jobs cancelled by `pool_shutdown`), with `result -1`;
see §8.

## 6.1 Cancellation and close-while-pending semantics

- **Explicit cancellation API.** `timer_cancel(loop, id)` cancels a pending
  timer; `op_cancel_ex(loop, op)` cancels any pending op (generic op, TCP
  read/write/connect/accept action op, DNS/TLS/file op or low-level io_uring
  submission); `cancel_fd(loop, fd)` cancels every pending operation bound to
  an fd and unregisters the fd without closing it. All three return a stable
  errno: `0` when the cancellation was applied, `EBADF` for invalid/freed loops
  or negative fds/ids as specified, `EINVAL` for non-positive ids, `ENOENT` for
  unknown/stale/already-terminated targets, `EALREADY` for completed ops and
  `ECANCELED` for already-cancelled ops. The existing boolean helpers
  (`timer_stop`, `op_cancel`, `anio.file.cancel`, `anio.op_tcp.cancel`) are
  unchanged and use the same underlying transition.
- **Terminal cancellation result.** Cancelling a pending operation sets state
  `3`, `result = -1`, `error = err_cancelled()` (`125`), decrements
  `op_pending_count`, unregisters action fds, frees owned buffers and appends
  no completion record or ready event. A later `poll` therefore cannot deliver
  a completion/callback for the cancelled operation; late io_uring CQEs are
  discarded as dead letters (and an accepted fd returned by a cancelled
  accept CQE is closed so it cannot leak). Repeating cancellation on the
  cancelled op fails deterministically (`op_cancel` returns `false`,
  `op_cancel_ex` returns `ECANCELED`); cancelling a completed/expired op fails
  (`false` / `EALREADY`) without changing its stored result/error.
- **Close-while-pending.** `close_fd_pending(loop, fd)` (also wrapped as
  `anio.tcp.close_pending`, `anio.udp.close_pending` and
  `anio.pipe.close_pending`) cancels every pending op bound to the fd, removes
  its loop registration (epoll/io_uring) and then closes the fd. The cancelled
  ops append no completion, emit no ready event and leave pending/completion
  counters at zero; the fd count returns to the pre-open baseline and the
  descriptor can be reused safely. `anio.pipe.cancel_pending_pair` /
  `close_pending` apply the same rules to both encoded pipe ends. Callers that
  close an fd directly must cancel pending ops first with `op_cancel_ex` /
  `cancel_fd` / `op_cancel` (or use `close_fd_pending`) so cancellation and
  close are deterministic. `loop_shutdown` cancels all pending ops and clears
  pending timers with the same terminal record fields.
- **Verification.** `make cancel-semantics-test`
  (`tests/anio_cancel_semantics_smoke.py`) drives a table of timer, op-model,
  TCP read/write/connect/accept, UDP, pipe, loop-shutdown and low-level
  io_uring cancellation/close cases across explicit epoll, requested io_uring
  and `ANIO_IO_URING_DISABLE=1` fallback loops, asserting stable errnos, fd
  counts, zero pending/completion/timer counters, duplicate-cancel and
  cancel-completed negatives, no completion/ready delivery after cancel,
  interpreter/native line-by-line parity (`CANCEL_PASS case=<op>.<phase>
  errno=<n>`, `CANCEL_SEMANTICS_OK cases=41`) and a native ASan/LSan pass.

## 7. Loop lifecycle and memory strategy

- **Loop state and arena**: `loop_new` allocates one `std.mem` arena (initial
  payload 262144 bytes, growing up to the `std.mem` 16 MiB cap) containing the
  384-byte state block at arena offset 32, followed by the ready table, op
  table, completion queue, ready-metadata table and backend registration /
  pending tables. Field offsets below are relative to the state block start
  (absolute arena offsets are `field + 32`): `0` backend handle, `8` wakeup
  handle, `16` timer table `bytes` handle, `24` live timer count, `32` next timer id,
  `40` stopped, `48` ready count, `56` timer-ready count, `64` ready arena
  offset, `72` timer slot capacity (records), `80` op-table arena offset, `88` op-slot
  capacity, `96` next op sequence, `104` pending count, `112` completion arena
  offset, `120` completion count, `128` loop tag, `136` op-slot high-water
  count, `144` reuse-list head (slot + 1 encoded, `0` empty), `152` backend tag
  (`1` epoll, `2` IOCP, `3` io_uring), `160` IOCP/io_uring registration-table
  arena offset, `168` IOCP pending-submission table arena offset, `176` IOCP
  receive-data `bytes` handle, `184` IOCP delivery-order counter, `192`
  ready-metadata arena offset, `200` full tagged loop handle, `208` loop magic,
  `216` post-pipe read fd (epoll/io_uring; `0` on IOCP), `224` post-pipe write
  fd (epoll/io_uring; `0` on IOCP), `232` 4 KiB post drain buffer `bytes`
  handle, `240` lazy hook-table `bytes` handle (`0` until first registration),
  `248` run/run_once in-progress reentrancy flag (`0` idle, `1` running),
  `256` io_uring ctl arena offset, `264` recorded
  provider fallback errno, `272` requested provider id, `280` signal self-pipe
  read fd (`UINT64_MAX` when uninitialized; `0` on IOCP), `288` signal
  self-pipe write fd (`UINT64_MAX` when uninitialized; `0` on IOCP), `296`
  1 KiB signal drain buffer `bytes` handle (`0` when uninitialized), `304..376`
  reserved. The state block is 384 bytes. Ready entries remain 16 bytes
  (token, events); completion metadata (result, error, op_id, data_off,
  data_len) lives in a parallel 40-byte record per entry in the ready-metadata
  region (allocated for epoll, IOCP and io_uring).
- **Loop handle**: a positive generation-tagged arena `bytes` handle. Bits
  `0..3` and `48..62` hold a nonzero 19-bit generation, bits `4..47` hold the
  16-byte-aligned arena handle, and bit `63` is zero. `valid_loop` decodes the
  arena handle, checks `bytes.is_live`, and compares the stored self handle
  and magic before any dereference, so freed/stale/forged handles are rejected
  without a tombstone allocation.
- **Timer store**: a growable `bytes` table (state field `16`) holds a
  3200-byte header plus 32-byte slot records (`id`, `deadline_ns`, `repeat_ns`,
  and intrusive next/prev/head links): header words capacity/used/free-head/
  live-count/due-head/due-tail, id-hash handle/capacity/shift/used, horizon
  tick/deadline/dirty, last tick/init flag, wheel count/meta-dirty, and
  6 levels x 64 wheel bucket heads (`128 + 384 * 8 = 3200` bytes). Slots start
  at 64, double in place via `bytes.reserve` + `bytes.set_len` up to 524288,
  and are recycled through a free list, so capacity is reused without
  compaction. A second growable `bytes` buffer is an open-addressed
  `id -> slot` hash table (empty `0`, tombstone `UINT64_MAX`, capacity starts
  at 128 and doubles up to 1048576), giving O(1) `timer_stop` lookup/unlink.
  Tickless timing-wheel levels use 1 ms buckets and each level advances every
  `2^(6k)` ms; level 0 covers 1 ms, level 1 64 ms, level 2 4.096 s, level 3
  262.144 s, level 4 4.66 h and level 5 12.4 days (64 level-5 buckets span
  `2^36` ms), with saturating arithmetic keeping overflowing ms-to-ns
  deadlines pending. `timer_start` places a timer by the highest differing tick bit;
  zero-delay timers link straight onto the FIFO due list without a clock read;
  `timer_advance` cascades coarse-to-fine and queues reached slots on the due
  list; `fire_due` emits at most 64 timer-ready entries per poll in
  nondecreasing 1 ms expiry-tick order (equal-tick order unspecified) and
  re-arms repeating timers at `now_ns + repeat_ns`. `timer_stop` looks up and
  unlinks in O(1), updates the due/wheel count and marks the horizon dirty when
  needed. Timer slot/ready hot paths use inline loads/stores.
- **Op table**: one arena region of 96-byte records:
  `0 state`, `8 kind`, `16 token`, `24 op_id`, `32 result`, `40 error`,
  `48 deadline_ns`, `56 reuse link`, `64 aux0`, `72 aux1`, `80 aux2`,
  `88 aux3`. It starts at 64 slots (6144 bytes) and
  doubles capacity up to 16384 slots (allocating a new arena region and
  copying the used records) only when the reuse list is empty and the
  high-water count reached capacity. A completed or cancelled slot is pushed
  onto a LIFO reuse list (stored in record offset 56 and loop field 144);
  `op_begin` pops it in O(1). When the list is empty it takes the next unused
  slot below `op_used`/capacity, growing only if needed. Lookup and deadline
  scans are bounded by `op_used`, the high-water number of slots ever touched,
  not the full capacity; after reuse the table stays at the peak-concurrency
  size instead of growing with operation count. Action-op buffers retained for
  a completed recv are freed when the slot is reused.
- **Completion buffer**: a fixed 163840-byte arena region (4096 x 40 bytes)
  allocated in `loop_new`.
- **`loop_free`**: cancels/drains pending IOCP requests best-effort and closes
  loop-owned backend handles, frees owned action-op `aux1` buffers while
  scanning the op table (closing any still-registered DNS query action
  `aux3 = 5` loop-owned socket during the same scan), frees the timer table
  `bytes` buffer and its id hash table, closes the loop-owned post-queue pipe (write end first so
  racing posters get `EBADF`) and, when a signal watch was ever created,
  unwatches remaining pending signal handlers and closes the signal self-pipe
  read/write fds and frees its drain buffer, then calls
  `std.mem.arena_free` on the loop arena so the state block and all
  arena-backed tables are released together. No state header is retained;
  stale handles are rejected by generation/self-handle validation and
  `bytes.is_live`. Repeated `loop_free` is a no-op.
- **Hot path**: epoll `poll` performs no heap allocation; deadline checks scan
  at most `op_used` records twice (wait computation + expiry selection), both
  scans are skipped when `op_pending_count == 0`, and completion appends write
  into the preallocated buffer. Ready entries are written inline in `poll`'s
  timer/IO collection paths (with IOCP metadata cleared only when the metadata
  buffer exists); when the loop has no timers and no pending operations epoll
  `poll` skips the clock read, wait computation, timer/op scans and ready
  dispatch. IOCP `poll` uses
  preallocated registration/pending tables; only the receive-data buffer may
  grow when recv payloads are appended. Operation-table growth happens only in
  `op_begin` when concurrency exceeds the current slot capacity (capacity
  doubles per growth). Ready I/O entries are dispatched to pending action ops by scanning the
  bounded ready list and looking up each token's pending record; no allocation
  occurs, and an action op is skipped (left pending) when the completion queue
  is full.
- **io_uring tables**: backend tag `3` allocates a 2048-byte ctl block in the
  loop arena (high-level ring handle, request-table handle, fd-registration
  arena offset, loop-timeout list, wake eventfd poll state and counters at
  `0..127`; Phase 2 opt-in feature mask, batch size and counters, raw ring
  state handle, registered-file/buffer/provided-buffer-ring metadata,
  `/dev/zero` host-fd/scratch-mapping addresses and raw CQE output buffer at
  `512..871`, provided-buffer mode `0/1/2` at `872`, multishot per-operation
  fallback count at `880` and last fallback errno at `888`, requested
  busy-poll window at `896`, effective clamped window at `904`, busy-poll
  window/spin/hit/miss counters at `912/920/928`, a one-batch pre-peeked CQE
  snapshot count marker at `944`, regular-file fixed-SQE count at `952`, last
  file submit fallback hint at `960`, fixed-table setup attempted/errno at
  `968/976`, fixed-slot high-water mark at `984`, last fixed fd at `992`,
  cached fixed slot+1 at `1000`, batch enter attempts at `1008`, accepted
  batch SQEs at `1016`, coalesced batch SQEs at `1024`, batch rejections at
  `1032`, diagnostic force-errno consumed count at `1040`, setup-suppress flag
  at `1048` and diagnostic force errno/count snapshots at `1056/1064`), a 64 x
  64-byte fd
  registration table in the arena (shared by
  user `add_fd` registrations plus the loop-owned post-queue pipe read end and
  lazily created signal self-pipe read end, all polled with token `0`), and a
  separate fixed 128 x 192-byte request table `bytes` buffer (kept outside the
  arena so kernel-owned buffer/pointer lifetimes cannot be invalidated by
  arena growth). The loop state block is 384 bytes in all backends; absolute
  offsets `312/320/328` hold the recorded fallback reason, active opt-in
  feature mask and batch size, and `336/344/352` hold the signal self-pipe
  read fd, write fd and drain buffer (read/write fds initialized to all-ones
  when no pipe exists). The request table tracks `state` (`0` free, `1`
  active, `3` deferred delivery, `4` cancelled/dead), kind, bound op id,
  token, runtime `user_data`, fd, buffer handle, length, offset, events,
  ready data offsets, result/error, deferred order, owned buffer flag and the
  Phase 2 raw fields (host staging address/length, file index, buffer index,
  raw flags). `loop_free` destroys the high-level io_uring ring, stops the raw
  opt ring (unregistering `IORING_REGISTER_PBUF_RING` buffers when mode `1`,
  or simply destroying the raw ring for legacy `IORING_OP_PROVIDE_BUFFERS`
  mode `2`; files/buffers tables likewise), frees any
  remaining owned/staging request buffers, closes/unmaps any signal self-pipe
  fds and drain buffer, unmaps the raw ring/scratch/pool host mappings, closes
  the wake eventfd and host fd, frees the request table, rbuf, raw CQE buffer,
  timer table and timer id hash, then releases the arena.
- **Hook table**: the first `loop_hook_register` lazily allocates one
  2080-byte `bytes` buffer (32-byte header: magic, next registration order;
  64 x 32-byte slots: active, kind, ctx, order) stored at state field `240`
  (absolute arena offset `272`). Iteration snapshots the current next-order
  high-water mark and walks active slots of the phase kind in ascending
  registration order, re-validating active state on each step; `loop_free`
  frees the table before releasing the arena.
- **Memory boundedness**: a loop that repeatedly begins/finishes/cancels
  operations reuses slots and keeps its tables at the peak-concurrency size;
  clearing completions resets the queue count without allocation. Repeated
  loop create/free cycles release their arena, timer table/id hash, post pipe and
  signal self-pipe on every `loop_free` with no tombstone retention;
  `tests/anio_op_smoke.py` exercises 1000 begin/cancel/finish cycles under
  AddressSanitizer when available; `tests/anio_mem_smoke.py` (`make mem-test`)
  covers repeated loop/op/timer cycles, forged/stale handle rejection,
  slot/table reuse and a native AddressSanitizer/LeakSanitizer pass;
  `tests/anio_signal_wakeup_smoke.py` (`make signal-wakeup-test`) covers
  cross-thread post/wakeup parity (epoll + io_uring), worker post stress,
  cross-thread timer preservation, stop/cancel races, signal watches and
  `loop_shutdown`/`loop_free` cleanup in interpreter and native modes.

## 8. Async file operations (`anio.file`)

`src/anio_file.anl` (module `anio.file`) implements asynchronous open, read,
write, append and close on this operation model. Blocking file syscalls run on
a bounded `std.thread` worker pool coordinated by `std.sync` mutexes and
atomics with a `bytes`-backed job table (`std.os` supplies only thin syscall
wrappers); worker threads never touch loop state and call `loop_wake(loop)` when
a job finishes.

- **Kinds**: `8193` open, `8194` read, `8195` write, `8196` append, `8197`
  close, `8198` read_file, `8199` write_file, `8200` stat, `8201` read_at,
  `8202` write_at (pure `kind_*` accessors). Ops are plain (`aux3 == 0`); the
  loop does not interpret their aux fields.
- **Submission**: `submit_open`, `submit_read`, `submit_read_at`,
  `submit_write`, `submit_write_at`, `submit_close`, `submit_stat`,
  `submit_read_file`, `submit_write_file`,
  `submit_append_file`/`submit_append` each take `(loop, pool, ..., token,
  deadline_ms)` and return a stable op id from `op_begin`, or `-1` on
  submission refusal (invalid/freed pool, loop mismatch with the pool binding,
  invalid/stopped loop, invalid deadline, shutdown, or bounded queue/job-table
  exhaustion: `queue_cap` 1..1024, `max_workers` 1..16, job table
  `queue_cap + max_workers`, defaults 64 and 2). Validation failures discovered
  before queueing (empty/NUL path `EINVAL`, path > 4096 `ENAMETOOLONG`, invalid
  mode `EINVAL`, data > 64 MiB `EFBIG`, invalid read buffer/range `EINVAL`)
  complete the returned op immediately with `result -1` and that error.
- **Results**: `submit_open` result = fd > 0; `submit_read` result = bytes read
  (0 EOF) into the caller-owned `bytes` buffer (logical length unchanged);
  `submit_write`/`submit_write_at` and path
  `submit_write_file`/`submit_append_file` result = bytes written;
  `submit_close` result = 0; `submit_stat` result = `st_size` with metadata in
  op aux fields (`op_stat_mode`/`op_stat_mtime`/`op_stat_kind`);
  `submit_read_file` result = owned `bytes` handle (> 0, free with
  `bytes.free`; `op_data` copies it). Failures
  use `result -1` and `error` = positive POSIX errno (`ENOENT=2`, `EACCES=13`,
  `EISDIR=21`, `EINVAL=22`, `EFBIG=27`, `EBADF=9`, `ENAMETOOLONG=36`;
  `pool_shutdown` marks queued jobs to finish on harvest with
  `ECANCELED=125`).
- **Harvest / poll integration**: `harvest(loop, pool)` scans finished pool
  jobs on the loop thread and calls `op_finish(loop, op, result, error)` for
  jobs whose op is still pending; `poll(loop, pool, timeout_ms)` runs
  `anio.poll(loop, timeout_ms)` and then `harvest`. Worker completion signals
  the loop's wakeup path so a blocked `anio.poll` returns promptly. If the
  fixed 4096-record completion queue is full, delivery defers to the next
  harvest without losing the result.
- **Cancellation**: `cancel(loop, pool, op)` calls `op_cancel(loop, op)` (no
  completion on success) and removes a queued job (freeing its payload),
  marks a running job to discard/free its result, or frees a finished job's
  result; `false` when the op is not pending. Direct `anio.op_cancel` is also
  honored: harvest sees the op is no longer pending, frees any result handle
  and drops the completion. Cancelling a completed/cancelled/unknown op fails
  deterministically.
- **Deadlines**: `op_begin` stores the deadline on the loop op; `anio.poll`
  expires due file ops with `result 0, error err_timeout()` (`110`) exactly
  like other plain ops. The worker job continues to completion, but harvest
  discards and frees its late result; no duplicate completion is appended.
- **Pool lifecycle and memory**: `pool_new(loop, max_workers, queue_cap)`
  binds a pool to one valid loop. `pool_shutdown` stops submissions, marks queued
  jobs to finish on harvest with `ECANCELED`, waits for running jobs, joins
  workers and is idempotent; `pool_free` shuts down if needed, frees job
  payloads, unharvested read result handles, worker contexts, pool state,
  mutex and atomic handle, rejecting stale handles afterwards. A loop's epoch
  tombstone stays allocated as documented in §7. Whole-file operations are
  capped at 64 MiB and processed in 1 MiB chunks; `submit_read`/`submit_write`
  use zero-copy `std.os.read_into`/`write_from` spans. Positional
  `submit_read_at`/`submit_write_at` always run on the worker pool using
  `std.os.pread`/`pwrite` (job arg3 carries the byte offset; the fd offset is
  never modified), so they work on every backend without a raw io_uring
  offset-SQE route in this slice; validation rejects offsets/`max_len` ranges
  above `INT64_MAX` with `EINVAL` and bad fds with `EBADF`.
- **Threading caveat**: `std.thread.spawn` in the AnLangCode interpreter is
  synchronous at this snapshot, so worker file calls run inline and blocking
  files block interpreter runs; native builds run real worker threads with
  concurrent jobs. Observable op/completion semantics are identical in both.
- **Not covered yet**: rename, unlink, mkdir, directory listing and native
  overlapped file completion on IOCP; no callback layer. `submit_stat` is
  available (io_uring STATX or worker fallback); positional read/write use the
  worker pool on io_uring loops as well (no raw offset-SQE route).

## 9. Non-goals

- No thread-safe or cross-thread operation submission/completion or direct
  loop mutation; loops stay single-threaded. Cross-thread interaction is
  limited to ready-event posts (`loop_post`), cancel/stop requests
  (`loop_post_cancel`/`loop_post_stop`, epoll/io_uring; IOCP ready-post only)
  and `loop_wake`/`loop_stop`. `loop_shutdown` is loop-thread only. `anio.file`
  pools run workers on other threads but only harvest results on the loop
  thread and signal via `loop_wake`.
- No process-wide monotonic id counter (no hidden global mutable state).
- No general UDP or Unix-socket operation model; TCP connect/accept/recv/send
  live in `anio.op_tcp` (see [OP_TCP.md](OP_TCP.md)), and `anio.dns` adds one
  connected-UDP receive action (`aux3 = 5`, kind `4101`) for async DNS query
  replies, including loop-owned fd close on completion/expiry/cancel;
  multi-nameserver fallback/retry and cache helpers compose that same action
  over separate sequential ops; on a TC=1 reply (or the explicit
  `anio.dns.query_tcp` helper) `anio.dns_tcp` runs one connect/send/recv
  exchange over `anio.op_tcp` action ops with per-op deadlines, 2-byte length
  prefix framing, 65535 response cap and connection close, mapping failures
  through `last_errno()` without extending the kind/action tables. `anio.udp` now also exposes raw unconnected
  `sendto`/`recvfrom` (with `recvfrom_peer_ip`/`recvfrom_peer_port` source
  reporting) driven by `add_fd`/`poll` readiness, not by op action ids;
  IPv4 multicast membership/TTL/loopback helpers validate arguments and bound
  state and delegate to AnLangCode `std.os` `setsockopt_ip_mreq`/
  `setsockopt_ip_u8`/`getsockopt_ip_u8`, keeping fds caller-owned, so no
  loop-owned UDP op state is added.
  TLS transport ops use action `aux3 = 6` (kind `4110..4112`) on Linux epoll
  and are stepped by `anio.tls.step()` after `poll()`; one pending op per TLS
  connection, caller-owned fds, 1 MiB write ops, and no `close_notify` output
  primitive in `std.tls` stepwise handles (see [API.md](API.md)).
  Async file open/read/write/append/close and whole-file helpers live in
  `anio.file` (§8). The raw fd registration (`add_fd`/`remove_fd`) and raw
  `anio.tcp`/`anio.udp` helpers remain unchanged and are usable independently.
- IOCP integration binds TCP/fd submission helpers (`submit_recv/send/accept/
  connect`) to op ids, cancellation and deadlines; epoll `add_fd`/fd readiness
  dispatch and member operations in `anio.tcp` are separate surfaces. UDP,
  datagram operations and native overlapped file I/O are not integrated with
  IOCP; `anio.file` uses the portable worker-pool path on both backends.
- No general stored-callback layer or closures: `anio.signal.dispatch`
  invokes `fnref` callbacks for signal ready entries, and loop
  idle/prepare/check hooks invoke the static `(fnref NAME)` + `ctx u64`
  callbacks passed to `run`/`run_once` (§12); function values are never stored
  in engine state (AnLang v1 static function values cannot be stored in
  `bytes` state). Signal watches are one-shot, loop-thread owned and use the
  self-pipe wrapped by `std.process.signal_watch`/`signal_unwatch`; there is
  no `signalfd`, signal mask, repeating signal watch or IOCP/Windows signal
  support, and bytes may be dropped if the self-pipe fills.
- No injectable/fake clock or deterministic time-advance hook; tests use real
  monotonic time.
- IOCP deadline expiry/cancel marks the pending submission stale and calls
  `CancelIoEx`; the late `ECANCELED` completion is drained without appending a
  completion or ready event (single completion guarantee preserved).
- No per-op deadline refresh/extend API, no pop-one completion accessor, no
  growth beyond the fixed completion capacity, and no retention of results for
  arbitrarily old recycled operation slots.
- No unified deadline heap for operations: op deadlines are found by bounded
  scans over `op_used` pending/terminal records rather than a second heap; this
  keeps the hot path allocation-free and the implementation simple for the
  current bounded table sizes.
- No backend beyond Linux epoll and the Windows IOCP slice (IOCP supports one
  in-flight submission per fd, copied send/recv strings and no overlapped file/
  UDP primitives yet; see [IOCP.md](IOCP.md)). `anio.file` covers
  open/read/write/append/close and whole-file read/write/append only; stat,
  rename, unlink and mkdir remain follow-up work.
- **Observed scaling gap (2026-12-22 benchmark matrix):** the op slot table is
  scanned linearly for `op_begin`/lookup/dispatch, and `anio.dns.submit_query`
  allocates a 65,535-byte receive buffer per in-flight query. A 1,000-query
  concurrent DNS burst measured 7,942 resolves/s with 65.1 MiB RSS versus
  libuv 107,012/s (3.5 MiB) and Asio 105,501/s (5.6 MiB); the submit phase alone
  took 35.3 ms versus 4.2/5.3 ms. This is recorded as a Phase 1 gate failure in
  [BENCHMARKS.md](BENCHMARKS.md); no hidden indexing/slab optimization is
  claimed in this surface.

## 10. Verification

`tests/anio_op_smoke.py` and `tests/anio_mem_smoke.py` generate and run AnLang
programs in interpreter and native modes (plus AddressSanitizer passes when
`libasan` is present):

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make op-test
ANLANG_ROOT=/home/zwy/AnLangCode make negative-matrix-test
ANLANG_ROOT=/home/zwy/AnLangCode make mem-test
ANLANG_ROOT=/home/zwy/AnLangCode make uring-test
ANLANG_ROOT=/home/zwy/AnLangCode make uring-stress-test
```

Coverage: begin/finish/result/error/token/kind and token 0; cancel pending
with no completion; duplicate finish; cancel after complete; cancel twice;
unknown/forged/negative/cross-loop/free-loop ids and invalid loop handles;
invalid/overflowing deadlines; 30 ms deadline expiry with `err_timeout()`;
non-blocking and bounded `poll` wait; two deadlines and equal-deadline
ordering; monotonic never-reused ids; timer/`add_fd`/`remove_fd` integration
with the op table active; and 1000 begin/cancel/finish cycles with pending and
completion counts returning to zero. `make negative-matrix-test` additionally
runs the table-driven negative/error-code matrix in interpreter and native
modes with identical output (and ASan/LSan when available), asserting
per-case sentinels, errno/error codes, fd count non-growth and pending/timer/
completion zero invariants and printing `NEG_CASE ok=<api>.<case> errno=<n>`
plus `NEG_MATRIX_OK cases=N`.

Cross-platform op-model evidence (Linux epoll interpreter+native and Windows
10 IOCP interpreter on the VM, including op deadline/cancel checks) is recorded
in [evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md). The 2026-12-22
refresh additionally records local Linux io_uring op-model evidence in
interpreter + native modes (`make uring-test`, `make uring-multishot-test`,
`make uring-link-test`, `make uring-sqpoll-test`, `make uring-busypoll-test`,
`make uring-batch-test`, `make signal-wakeup-test`, `make net-advanced-test`,
`make dns-cache-test`) with the bench-matrix Phase 1 FAIL / Phase 2 NOT_MET
conclusion; attempt 3 records `uring-batch-test` local pass and moves
`dns-cache-test` to local pass after the `2262d84` expiry-vs-harvest fix.
Attempt 4 records local evidence for cancellation semantics
(`make cancel-semantics-test`, `CANCEL_SEMANTICS_OK cases=41`), fire-and-forget
CQE_SKIP_SUCCESS (`make uring-cqe-skip-test`, `URING_CQE_SKIP_OK`), SIMD
scan/copy (`make simd-scan-test`, `SIMD_SCAN_CAPS`) and benchmark workloads
(`make bench-workloads-test`, `anio bench workloads smoke ok`); no merged
slice is stale or failed.
kqueue op coverage remains unverified because that backend does not exist yet,
and the new slices' Windows IOCP paths are unverified.
`tests/anio_evidence_refresh_smoke.py` (wired into `make evidence-test`)
validates the refreshed commands, cited Makefile targets, commit SHAs and
explicit unverified checklist.

Existing coverage remains:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make test        # timer smoke
ANLANG_ROOT=/home/zwy/AnLangCode make perf-timer-test  # timer wheel correctness + A/B microbenchmark
ANLANG_ROOT=/home/zwy/AnLangCode make tcp-test    # TCP smoke
ANLANG_ROOT=/home/zwy/AnLangCode make op-tcp-test # TCP op integration smoke
ANLANG_ROOT=/home/zwy/AnLangCode make dns-test    # DNS wire/cache/async UDP smoke
ANLANG_ROOT=/home/zwy/AnLangCode make dns-tcp-test # DNS TC=1 TCP fallback + EDNS(0) smoke
ANLANG_ROOT=/home/zwy/AnLangCode make dns-cache-test # DNS cache/resolv.conf/fallback smoke
ANLANG_ROOT=/home/zwy/AnLangCode make udp-test    # connected UDP smoke
ANLANG_ROOT=/home/zwy/AnLangCode make udp-unconnected-test # unconnected UDP sendto/recvfrom + multicast smoke
ANLANG_ROOT=/home/zwy/AnLangCode make udp-multicast-test # IPv4 multicast join/leave/TTL/loopback + loopback I/O smoke
ANLANG_ROOT=/home/zwy/AnLangCode make net-advanced-test # workers/cross-thread post/shutdown smoke
ANLANG_ROOT=/home/zwy/AnLangCode make signal-wakeup-test # cross-thread wakeup + POSIX signal smoke
ANLANG_ROOT=/home/zwy/AnLangCode make loop-hooks-test # idle/prepare/check hooks + run/run_once smoke
```

`tests/anio_loop_hooks_smoke.py` (`make loop-hooks-test`) covers the hook
surface in interpreter and native modes on explicit epoll, io_uring and
`ANIO_IO_URING_DISABLE=1` epoll-fallback loops with raw `LOOP_HOOKS_PASS
case=...` markers and `LOOP_HOOKS_OK`: prepare/check order, idle non-blocking
branch and skip with timers/ready events, timeout wait computation,
registration/duplicate/invalid-kind/handle/loop/query/stale/cross-loop cases,
slot reuse with registration-order iteration, hook reentrancy and
register/unregister during a phase, stop from prepare/idle/check and `run`
until stop, wakeup interrupting poll, `/proc/self/fd` leak checks and a native
ASan/LSan pass.

`tests/anio_op_tcp_smoke.py` covers `anio.op_tcp` loopback
connect/accept/recv/send through the completion queue, `op_data`, readiness
observation, deadline timeout (`err_timeout()`), deterministic cancel, stale/
forged/cross-loop/duplicate rejects and completion queue bounds/clear in
interpreter and native modes (with AddressSanitizer when available).
`tests/anio_udp_unconnected_smoke.py` (`make udp-unconnected-test`) covers
`anio.udp` connected regression and the unconnected path without op ids:
unbound/auto-bound `sendto`, `recvfrom` source address/port reporting,
multiple-destination sends, EAGAIN/event readiness, invalid/closed fd `EBADF`,
unbound and out-of-range address `EINVAL`, real multicast join/leave and
loopback delivery, fd leak checks, interpreter/native line-by-line parity and
ASan/LSan.
`tests/anio_udp_multicast_smoke.py` (`make udp-multicast-test`) covers the
IPv4 multicast slice: real join/leave with duplicate join `EADDRINUSE` and
leave non-member `EADDRNOTAVAIL`, local loopback group send/receive,
TTL/loopback set and readback with invalid-argument state preservation,
invalid group/interface/port/unbound/fd negatives, fd leaks,
interpreter/native line-by-line parity and ASan/LSan, with raw
`UDP_MULTICAST_PASS case=join_leave`,
`UDP_MULTICAST_PASS case=loopback_send_recv`,
`UDP_MULTICAST_PASS case=ttl_loop_readback` and `UDP_MULTICAST_OK` markers.
`tests/anio_dns_smoke.py` covers `anio.dns` wire vectors/bad packets,
resolver config, cache TTL/LRU and async connected-UDP queries against a local
mock with deadline timeout, cancellation and owned-fd cleanup in interpreter
and native modes. `tests/anio_dns_tcp_smoke.py` (`make dns-tcp-test`) covers
EDNS(0) OPT requests/responses and extended rcodes, TC=1 DNS-over-TCP retry
with a 2-byte length prefix, full-answer parsing, TCP timeout/connect-failure/
malformed-prefix/truncated-body/peer-close mapping through `last_errno()`,
local size/port rejects and epoll/io_uring/`ANIO_IO_URING_DISABLE=1` fallback
in interpreter and native modes with `DNS_TCP_PASS case=...` markers and the
`DNS_TCP_OK` summary.
`tests/anio_dns_cache_smoke.py` (`make dns-cache-test`)
covers AAAA/CNAME wire and query paths, malformed packet bounds, multi-
nameserver resolv.conf parsing (`attempts`/`timeout`/`rotate`),
multi-nameserver timeout fallback/retry, CNAME chain following with loop
protection, negative cache configuration/entry kinds/purge and
`resolve_with_cache` positive/NXDOMAIN caching in interpreter and native modes
on both epoll and io_uring (with the documented epoll fallback when io_uring
is unavailable). `tests/anio_bench_matrix_smoke.py` (`make bench-matrix-test`) runs the
benchmark drivers in quick interpreter+native mode and the full matrix
(`bench/run.sh --matrix --reps 5`) and validates medians, Phase 1 gate ratios,
Phase 2 target status and unverified workload markers in
`bench/results/<date>-<host>.json`/`.md`; the committed 2026-12-22 result is a
Phase 1 gate FAIL (1k concurrent DNS burst: 0.074x throughput, 16.72x p99) and
Phase 2 NOT_MET; all timer/cancellation/TCP/UDP/RSS cells pass.
`tests/anio_bench_workloads_smoke.py` (`make bench-workloads-test`) adds smoke
coverage for the expanded workload classes (10k repeating timers, 256-deep
pipelined request/response echo, 4 KiB/64 KiB/1 MiB sequential/random
positional file read/write, 4096-connection/64 KiB TCP cells and warm-cache
DNS lookups), positional `anio.file` read/write correctness and
interpreter/native driver parity; full acceptance numbers are published only
after a quiet-host matrix run. `tests/anio_evidence_smoke.py` (`make evidence-test`)
validates the committed cross-platform logs/screenshot/benchmark artifacts and
re-runs the portable op-model/timer/TCP consistency probe locally in both
AnLang modes. `tests/anio_net_advanced_smoke.py` covers multiple listeners
on distinct ephemeral ports with one loop+thread worker per listener, multiple
loopback client workers, cross-thread `loop_post`/`loop_wake`/
`loop_post_cancel`/`loop_post_stop`, `loop_shutdown` graceful cancellation of
action/generic ops and timers, and `anio.worker` helpers in interpreter and
native modes.
`tests/anio_uring_smoke.py` (`make uring-test`) covers both epoll and io_uring
loop/timer/fd/op scenarios, raw setup/enter/register probe,
read/write/accept/connect/poll/close/timeout submissions, completion mapping,
cancellation/dead-letter cleanup, environment provider selection and explicit
`ENOSYS` fallback to epoll in interpreter and native modes.
`tests/anio_uring_opt_smoke.py` (`make uring-opt-test`) covers the Phase 2
opt-in slice in interpreter and native modes with identical output:
capability probing and truthful SKIP lines for unsupported features,
`ANIO_IO_URING_OPT_DISABLE` and explicit epoll fallback with recorded
`loop_fallback_error`/`loop_fallback_reason`, batched NOP submit/flush/harvest
counters, fixed-file and registered-buffer reuse (including caller-buffer
copyback and `ready_data`), SQPOLL, multishot accept/recv with provided buffer
ring and `IORING_OP_ASYNC_CANCEL` cancellation, plus the pure-AnLang
`bench/anl/anio_uring_opt_bench.anl` comparison JSON and PASS/FAIL/SKIP gate
output (lenient smoke gate, strict negative gate and `ANIO_IO_URING_DISABLE=1`
skip/fallback run).
`tests/anio_uring_multishot_smoke.py` (`make uring-multishot-test`) covers
the persistent multishot accept/recv and provided-buffer slice in interpreter
and native modes (cases run as separate processes to stay under the
interpreter evaluation-step budget and compared byte-for-byte): a single armed
accept/recv request delivering repeated `F_MORE` completions without re-arm,
PBUF_RING mode `1` selection and forced legacy `IORING_OP_PROVIDE_BUFFERS`
mode `2` recycling, epoll fallback parity (`ANIO_IO_URING_DISABLE=1`,
`ANIO_IO_URING_OPT_DISABLE=32`), per-operation fallback with recorded
`uring_multishot_fallback_count`/`error`, cancellation and closed-loop
resource reclamation (`pending_requests` returning to zero, dead-letter and
async-cancel counters, `/proc/self/fd` leak check), and negative cases
(duplicate arm `EBUSY`, freed loop `EBADF`, invalid ring size/bgid `EINVAL`,
missing buffer ring `EINVAL`, buffer exhaustion `ENOBUFS`). It also builds and
runs `bench/anl/anio_uring_multishot_bench.anl` for the before/after
throughput JSON.

`tests/anio_uring_cqe_skip_smoke.py` (`make uring-cqe-skip-test`) covers the
opt-in fire-and-forget `IOSQE_CQE_SKIP_SUCCESS` slice in interpreter and
native modes with identical output (positive NOP/write/close, the explicit
`uring_set_cqe_skip` switch, requested/submitted/rejected counters, recorded
rejection errno with normal-submission degradation, epoll /
`ANIO_IO_URING_DISABLE=1` fallback parity, boundary/negative validation,
zero pending op/request-slot leaks, `/proc/self/fd` checks, native ASan/LSan
and `URING_CQE_SKIP_PASS case=...` / `URING_CQE_SKIP_OK` markers).
`tests/anio_uring_link_smoke.py` (`make uring-link-test`) covers the
`IOSQE_IO_LINK` write→shutdown→close chain and `IOSQE_CQE_SKIP_SUCCESS` slice
in interpreter and native modes with identical output, on epoll, io_uring and
explicit `ANIO_IO_URING_DISABLE=1` epoll fallback: positive chain success with
skip-success write/shutdown (only the close completion is reported), chain
failure short-circuit at op 0 (`EBADF`) and op 1 (`ENOTSOCK`) with
`err_chain_cancelled()` (`125`) for follow-up ops and the follow-up close
confirmed not executed, standalone skip-success success (no completion/ready
entry) and failure reporting, chain status/counter invariants, negative/boundary
validation and `anio.uring` facade forwarders, plus a native
AddressSanitizer/LeakSanitizer pass when `libasan` is present.
`tests/anio_uring_sqpoll_smoke.py` (`make uring-sqpoll-test`) covers the
SQPOLL/`SINGLE_ISSUER`/deferred-taskrun loop-option slice in interpreter and
native modes with identical output and raw `SQPOLL_CAP`/`SQPOLL_PASS`
markers: option parsing and invalid-bit rejection, capability detection for
all eight feature bits, `ANIO_IO_URING_SQPOLL_IDLE` and the force-errno test
switches, SQPOLL/`SINGLE_ISSUER`/deferred-taskrun loops plus real kernel
rejection of the SQPOLL+deferred combination and simulated
`EPERM`/`ENOSYS`/`EINVAL` degradation to the standard submit path with
recorded errno/count, epoll/io_uring timer/pipe/op/`submit_nop` completion
correctness, explicit epoll fallback (`ANIO_IO_URING_DISABLE=1`,
`ANIO_IO_URING_OPT_DISABLE`) and per-case `/proc/self/fd` leak checks.
`tests/anio_uring_bench_smoke.py` (`make uring-bench-test`) drives the
pure-AnLang benchmark harness (`bench/run_uring.sh`): timer and op-lifecycle
correctness counts plus loopback TCP and p50/p99/RSS measurements on epoll and
io_uring in interpreter and native modes, valid `bench/results/linux-*.json`
schema checks, a non-zero threshold-gate failure that prints measured values,
and truthful `SKIP`/`fallback=epoll` marking under `ANIO_IO_URING_DISABLE=1`.
The operation-model lifecycle driver (`bench/anl/anio_op_bench.anl`) verifies
`op_begin`/`op_finish` state, result, error, token/kind and completion-queue
clear each batch on both backends; measured io_uring vs epoll op/timer/TCP
results and the Phase 2 outcome are in [BENCHMARKS.md](BENCHMARKS.md).
`tests/anio_uring_stress_smoke.py` (`make uring-stress-test`) is the stress
and robustness slice: both epoll and io_uring loops run high-frequency op
begin/finish/cancel reuse and op-table growth, deadline expiry batches,
cancellation/deadline dead-letter reclaim, one-shot/repeating timer storms,
fd register/unregister cycles with late poll dead-lettering, and loop
create/destroy cycles exceeding the 64-slot `std.os` ring table so slot reuse
is asserted; every case checks pending/dead-letter/CQE/cancel counters and a
`/proc/self/fd` leak invariant. Error paths cover negative/unknown fds,
duplicate finish/cancel, closed-fd `EBADF` completion, raw `std.os` ring
saturation `EAGAIN`, and (full native profile) loop request-table and fd-table
saturation `EAGAIN` followed by recovery; a separate process with
`ANIO_IO_URING_DISABLE=1` asserts explicit `ENOSYS` probe/fallback/skip for
`ANIO_BACKEND=io_uring`, `auto`, `loop_new_with_backend(3)` and
`loop_new_io_uring`. The parity profile runs reduced identical workloads in
interpreter and native with byte-for-byte output comparison (the AnLang
interpreter's fixed 1,000,000-step budget makes full-size counts native-only,
matching the benchmark policy); the native full profile runs thousands of op
cycles per backend plus 2000-timer storms, 1000 fd cycles, 96 loop cycles and
hundreds of dead-letter reclaims, and is repeated under
AddressSanitizer/LeakSanitizer when `libasan` is present.

## 10. io_uring backend operation mapping

The Linux io_uring backend (`loop_backend(loop) == 3`) exposes the same
operation ids, states, completion queue, deadlines and cancellation rules as
epoll/IOCP, adding kernel-completion request slots over the `std.os` io_uring
primitives (`io_uring_init`/`io_uring_prep_*`/`io_uring_submit`/`io_uring_peek`/
`io_uring_result`/`io_uring_user_data`/`io_uring_destroy`). Raw
`io_uring_setup`/`io_uring_enter`/`io_uring_register` are exercised by the
availability probe (`io_uring_probe_raw`; `ANIO_IO_URING_DISABLE=1` forces
`ENOSYS`); mapping/initialization failures are recorded in
`loop_fallback_error` when setup falls back to epoll.

| Kind | API | Submission / completion |
| --- | --- | --- |
| `1` | `submit_recv` (legacy) | `IORING_OP_READ` into a ring-owned `bytes` buffer; completion result = bytes read (0 EOF) or `-1` with errno; successful bytes are copied into the loop receive buffer and exposed by `ready_data` for the completion ready entry. |
| `2` | `submit_send` (legacy) | `IORING_OP_WRITE` from a ring-owned copy of the string; result = bytes written or partial bytes/errno. |
| `3` | `submit_accept` | `IORING_OP_ACCEPT` with `SOCK_NONBLOCK\|SOCK_CLOEXEC`; result = accepted fd or `-1` with errno. |
| `4` | `submit_connect` | `IORING_OP_CONNECT` to dotted-quad IPv4 `ip:port`; result 0 or `-1` with errno. |
| `10` | `submit_read` | `IORING_OP_READ` into a caller-owned `bytes` buffer (zero-copy; caller keeps it live/unmodified until completion); result bytes read or `-1`/errno. |
| `11` | `submit_write` | `IORING_OP_WRITE` from a caller-owned `bytes` buffer; result bytes written or `-1`/errno. |
| `12` | `submit_poll` | `IORING_OP_POLL_ADD` for unified mask `1..7`; result raw kernel `revents`; ready events map to loop read/write/error bits. |
| `13` | `submit_close` | `IORING_OP_CLOSE`; on successful submission fd ownership transfers to the kernel (caller must not close again, including on cancellation). Result 0 or `-1`/errno. |
| `14` | `submit_timeout` | `IORING_OP_TIMEOUT` (`timeout_ms > 0`); on expiry completion result 0, error `err_timeout()` (`110`), ready event timer (`8`). |

Completion mapping and bounds:

- Each CQE snapshot from `io_uring_peek` is matched by `user_data` against the
  request table (and internal wait-timeout trackers/fd poll registrations) and
  maps to: (a) `op_finish` with `result`/`error`, appending one completion
  record, and (b) a ready entry (`ready_token`, `ready_events`,
  `ready_result`, `ready_error`, `ready_op`, and `ready_data` for legacy recv)
  unless the kind is an explicit timeout op or the 128-entry ready buffer is
  full. Negative kernel `res` values become `result = -1`, `error = -res`;
  timeout `-ETIME` maps to the stable `err_timeout()` code.
- `add_fd` arms an `IORING_OP_POLL_ADD` per registration and re-arms after
  delivery; completions map raw `revents` to read (`1`), write (`2`) and
  error/hangup (`4`) bits. `remove_fd` clears the registration immediately;
  a late poll completion for it is discarded as a dead letter.
- Deadlines use the same monotonic op deadline and expiry order as epoll/IOCP.
  `poll` computes the wait from timers, op deadlines and caller timeout and
  queues a tracked internal `IORING_OP_TIMEOUT` SQE when needed (reusing an
  existing tracked timeout that expires no later than the target). Internal
  timeout CQEs are consumed silently; non-timeout completions wake the wait.
- Cancellation and dead-letter cleanup: for legacy high-level ring operations
  the `std.os` surface exposes no kernel async-cancel opcode, so
  `op_cancel`/deadline expiry transition the op to terminal state immediately
  and mark its request slot `4` (dead). The kernel operation may still complete
  later; that CQE is matched to the dead slot and discarded, incrementing
  `io_uring_dead_letters`, without appending a second completion or ready
  event. Phase 2 raw opt-ring operations (kinds `15..21`) additionally queue an
  `IORING_OP_ASYNC_CANCEL` SQE matching `user_data` when cancelled; late or
  terminal `-ECANCELED` CQEs are still discarded as dead letters. Ring-owned
  and staging buffers are freed only when the late CQE is harvested (or when
  `loop_free` destroys the rings), never while a kernel request may still
  reference them. A cancelled request slot retains its slot until its CQE
  arrives or the loop is freed, so table capacity is bounded (128 request
  slots; exhaustion reports `EAGAIN` after rolling back the new op id, and
  `make uring-stress-test` asserts full-table `EAGAIN` recovery after the
  cancelled/dead slots are drained and reclaimed).
- If the 4096-record completion queue is full when a CQE is harvested, the
  request slot enters state `3` (deferred) with result/error/data offsets
  preserved; `poll` uses zero wait while deferred records exist and delivers
  them in harvest order once `clear_completions` frees queue space.
- Provider selection: `ANIO_BACKEND` (`epoll` default, `io_uring`/`uring`,
  `auto`, `iocp`) and `loop_new_with_backend(0..3)`; `io_uring`/`auto` fall
  back to epoll on setup failure while recording `loop_fallback_error(loop)`.
  Diagnostic `ANIO_IO_URING_DISABLE=1` forces the probe to `ENOSYS`.
- Interpreters and native builds share the same `std.os` high-level ring
  primitives, so buffer copyback/translation (`bytes.data_addr` simulated
  memory) and CQE snapshots produce parity behavior; the raw setup/enter/
  register probe also works in both modes, and the Phase 2 raw ring maps and
  accesses ring memory through `std.os` `mmap_shared`/`munmap` plus unsafe raw
  pointers inside `src/anio_uring_core.anl` so both modes exercise the same
  SQEs/CQEs. The standard high-level ring has no kernel async-cancel/multishot/
  provided-buffer/SQPOLL/registered-file path by itself; the opt-in Phase 2
  slice in §11 adds those features. One internal wake-eventfd poll plus up to
  24 tracked wait-timeout SQEs count against the legacy high-level ring request
  budget.


`tests/anio_file_smoke.py` (`make file-test`) covers `anio.file` pool
lifecycle/validation, cross-loop/stale/freed-handle rejection, async
open/read/write/append/close and whole-file helpers, a 1.15 MiB binary
write/read/append round-trip, 12 concurrent jobs, errno mapping
(`ENOENT`/`EACCES` when non-root/`EISDIR`/`EINVAL`/`EBADF`), deadline expiry
with late-result discard, pending/direct cancellation, bounded queue/job
capacity, repeated create/use/free cycles, `/proc/self/fd` snapshot equality
and an AddressSanitizer native pass in interpreter and native modes. A
native-only FIFO program additionally verifies a blocked worker does not block
`anio.file.poll`, deadline expiry while blocked, and deterministic
queued/running cancellation/removal with real threads.

## 11. Phase 2 io_uring optimization slice (pure AnLang)

The opt-in Phase 2 slice is implemented in `src/anio.anl` with low-level raw
ring/mmap primitives in the internal `src/anio_uring_core.anl` module (no C/C++
engine code and no new AnLangCode `std.os` primitive). A standard io_uring loop
(`loop_new`, `loop_new_with_backend(3)`) keeps its existing behaviour; opt-in
features are requested through `loop_new_uring_opts(features, batch_size)` and
probed through `io_uring_opt_capabilities()` /
`io_uring_opt_capability_error(feature)`.

Feature bits: `1` batching (submit/harvest), `2` registered files, `4`
registered buffers, `8` SQPOLL, `16` multishot accept, `32` multishot recv,
`64` `IORING_SETUP_SINGLE_ISSUER` and `128` deferred taskrun
(`IORING_SETUP_DEFER_TASKRUN`, which also sets `SINGLE_ISSUER`)
(`uring_opt_batch/files/buffers/sqpoll/multishot_accept/multishot_recv/
single_issuer/defer_taskrun/all()` return the constants; `all()` is `255`).
`ANIO_IO_URING_OPT_DISABLE` is a decimal bitmask (or `all` = `255`)
diagnostic/test switch that removes features from capability probing and makes
`loop_new_uring_opts` fall back to epoll with reason `10`; invalid feature
bits in the constructor fail with `0` and `EINVAL`.
`ANIO_IO_URING_SQPOLL_IDLE` sets the SQPOLL thread idle timeout in
milliseconds (default `1000`), and the diagnostic
`ANIO_IO_URING_SQPOLL_FORCE_ERRNO`,
`ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO` and
`ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO` variables simulate per-option setup
rejection with the supplied positive errno.

Capability probing opens short-lived raw rings and exercises each primitive:
`io_uring_setup` with `SQPOLL` for bit `8` (using the configured idle value),
`SINGLE_ISSUER` for bit `64`, `SINGLE_ISSUER`+`DEFER_TASKRUN` for bit `128`,
`IORING_REGISTER_FILES`, `IORING_REGISTER_BUFFERS`,
`IORING_REGISTER_PROBE` opcode support for accept (13)/recv (27) and
`IORING_REGISTER_PBUF_RING`. Unsupported features report a positive errno
(`ENOSYS` when io_uring is unavailable, `EOPNOTSUPP` when the kernel rejects
the feature/probe or the env mask disables it, the actual syscall errno
otherwise, or the diagnostic force errno). `loop_new_uring_opts` probes the
requested registered/ring features (`1/2/4/16/32`) before creating the loop and
falls back explicitly to epoll when any of them is unavailable, setting
`loop_fallback_error` to the positive errno and `loop_fallback_reason` to: `0`
none, `1` probe/io_uring unavailable, `2` high-level ring setup failed, `3` raw
opt ring setup/mmap failed, `4` raw opt ring setup failed with SQPOLL
requested, `5` registered files unsupported, `6` registered buffers
unsupported, `7` provided buffer ring unsupported, `8` multishot accept
unsupported, `9` multishot recv unsupported, `10` feature disabled by
`ANIO_IO_URING_OPT_DISABLE`. Requested `SQPOLL`/`SINGLE_ISSUER`/deferred-taskrun
options are not pre-probed into epoll fallback: kernel setup rejection
(`EPERM`/`ENOSYS`/`EINVAL` or any other positive errno) degrades them on the
io_uring loop's standard userspace submit path and records the errno/count in
`loop_opt_fallback_count(loop)`/`loop_opt_fallback_error(loop)` plus the
per-option `loop_sqpoll_fallback_error`/`loop_single_issuer_fallback_error`/
`loop_defer_taskrun_fallback_error` queries, instead of failing loop creation.
The epoll fallback loop is a normal epoll loop with `loop_backend == 1`,
`loop_opt_features == 0`, `loop_batch_size == 0` and
`loop_provider_requested == 3`; it runs the shared loop/timer/fd/op surface
identically and reports `false`/`0` from the option queries.

Opt-in raw ring lifecycle: when any of bits `2/4/8/16/32/64/128` is active,
the loop opens `/dev/zero`, maps a 4 KiB host scratch block, and creates a
64-entry raw ring from the requested option flags: `IORING_SETUP_SQPOLL` for
bit `8` (`sq_thread_cpu = 0`, `sq_thread_idle` from
`ANIO_IO_URING_SQPOLL_IDLE` or 1000), `IORING_SETUP_SINGLE_ISSUER` for bit `64`
or implied by bit `128`, and `IORING_SETUP_DEFER_TASKRUN` for bit `128`. On
setup failure (`EPERM`/`ENOSYS`/`EINVAL`/other positive errno or a diagnostic
force errno) it degrades one option at a time in the order SQPOLL, deferred
taskrun, `SINGLE_ISSUER`, clearing the corresponding bit from the active
feature mask and recording each rejection (count, last errno, per-option
errno) before retrying. A kernel rejecting the incompatible
SQPOLL+deferred-taskrun combination therefore yields an io_uring loop with
`SINGLE_ISSUER`+deferred taskrun active, `loop_sqpoll_active == false` and the
SQPOLL rejection recorded; a kernel rejecting deferred taskrun further
degrades to the remaining accepted flags, and a base ring failure falls back
to epoll. `loop_sqpoll_active`/`uring_sqpoll_active`, `loop_single_issuer` and
`loop_defer_taskrun` query the flags actually recorded on the raw ring. The
loop then arms a raw wake `POLL_ADD` on the loop eventfd and submits it at
creation. A 1536-byte loop-owned CQE output buffer receives
drained CQEs. The raw ring and buffers are accessed through host addresses
mapped via `std.os` `mmap_shared`/`munmap`; registered buffer pool/scatter data
and per-op staging blocks are zero-backed host mappings owned by the loop. All
mappings use a length argument strictly below the page-rounded kernel mapping
size so the interpreter's external-allocation lookup never aliases adjacent
mappings; `loop_free` unmaps every host mapping and closes the `/dev/zero` fd.

Batching (`batch_size` default 32 for opt-in loops, 64 for standard io_uring
loops; clamped `1..64`; `uring_set_batch_size` updates `1..64`, `0` resets to
64): both `io_uring_peek` (high-level ring) and `core_raw_ring_harvest` (raw
ring) drain at most `batch_size` CQEs per call (up to 8 rounds per `poll`),
`poll`/`uring_flush(loop)` flush queued SQEs with one `io_uring_enter` per
ring and coalesce multiple queued SQEs (including `IOSQE_IO_LINK` chain
members queued on the raw ring) into that enter. Submit paths retry bounded
partial submissions (submitting the remaining queued SQEs), `EINTR` and
`EBUSY` without losing queued work; a fatal rejection leaves the SQEs queued
for the next flush. Single-SQE submission flow is unchanged. Counters:
`uring_batch_submits(loop)` counts submit calls that flushed two or more
queued SQEs, `uring_batch_harvests(loop)` counts harvest calls that returned
two or more CQEs, `uring_batch_cqes(loop)` sums CQEs from those batched
harvests, `uring_batch_enters(loop)` counts submission enter attempts
(including retries; high-level and raw opt rings), `uring_batch_submitted(loop)`
counts SQEs accepted by the kernel, `uring_batch_coalesced(loop)` counts
accepted SQEs beyond the first per enter (`sum(max(0, accepted_per_enter -
1))`, i.e. avoided `io_uring_enter` calls), and `uring_batch_rejected(loop)`
counts retryable/partial/fatal submission rejections. Internal wake-arming
submits at loop setup are suppressed from these counters, and on epoll/IOCP
loops (including explicit `ANIO_IO_URING_DISABLE=1`/feature-disabled fallback)
all counters read `0`, `uring_flush` returns `0`, and the fallback
errno/reason recorded at loop creation is never replaced by a fabricated
coalescing claim. Diagnostic env switches `ANIO_IO_URING_BATCH_MAX_SUBMIT`
(caps raw `to_submit` to exercise real partial submission),
`ANIO_IO_URING_BATCH_FORCE_ERRNO`/`_FORCE_COUNT` (force retryable/fatal
`io_uring_enter` rejections for tests) leave normal behavior unchanged when
unset/`0`. `submit_nop(loop, token, deadline_ms)` queues an `IORING_OP_NOP`
on the high-level ring (or raw ring when an opt raw ring exists) and completes
with result `0`/error `0` and ready event mask `2`; it is the
batching/SQPOLL smoke primitive. For SQPOLL, `uring_flush`/poll publish SQEs
and wake the SQPOLL thread with `IORING_ENTER_SQ_WAKEUP` only when
`IORING_SQ_NEED_WAKEUP` is set, so `uring_flush` can truthfully return `0` when
the kernel thread has already consumed the SQEs. The slice is covered by
`make uring-batch-test` (`tests/anio_uring_batch_smoke.py`, interpreter +
native ASan/LSan, raw `URING_BATCH_PASS`/`URING_BATCH_OK` markers, epoll and
`ANIO_IO_URING_DISABLE=1` fallback parity).

Registered files (bit `2`, optional): `loop_new_uring_opts` allocates a
64-entry `int32` host fd table filled with `-1` and registers it with
`IORING_REGISTER_FILES`; `uring_register_file(loop, slot, fd)` updates one slot
via `IORING_REGISTER_FILES_UPDATE` (`fd < 0` clears the slot; `false`/errno on
bad slot, no table or update failure). `submit_read_file_fixed` /
`submit_write_file_fixed` submit `IORING_OP_READ/WRITE` with
`IOSQE_FIXED_FILE` through a loop-owned host staging mapping; read completion
copies bytes back into the caller `bytes` handle (restoring its length) and
write submission copies the caller range to the staging mapping before queue.
Registered buffers (bit `4`, optional): `uring_register_buffers(loop, count,
buf_size)` maps `count` (1..64) zero-backed host buffers of `buf_size`
(1..1 MiB) plus an `iovec` array, registers `IORING_REGISTER_BUFFERS` and
keeps a busy bitmap; `uring_unregister_buffers` fails with `EAGAIN` while any
pool slot is busy, otherwise unregisters/unmaps. `submit_read_fixed` /
`submit_write_fixed` use `IORING_OP_READ_FIXED`/`WRITE_FIXED` with both
`IOSQE_FIXED_FILE` and the registered `buf_index`; write data is copied into
the pool buffer, read bytes are exposed through `ready_data`, and the pool
buffer is released on completion/cancel drain. Counters
`uring_registered_file_ops` / `uring_registered_buf_ops` count successful raw
submissions.

Multishot accept/recv and provided buffers (bits `16`/`32`, optional):
`submit_accept_multi(loop, fd, token, deadline_ms)` submits one
`IORING_OP_ACCEPT` with `IORING_ACCEPT_MULTISHOT`; each accepted fd produces a
ready entry with the same token/op, `ready_result == fd`, `ready_events == 1`
while the op stays pending across `IORING_CQE_F_MORE` completions, so callers
do not re-arm per connection. A second arm of the same kind on an already
active fd is rejected with `-1`/`EBUSY`. `uring_setup_buf_ring(loop, bgid,
entries, buf_size)` validates `entries` power of two `1..64`, `buf_size`
`1..64 KiB` and `bgid <= 65535` (`EINVAL` otherwise; duplicate active ring
`EBUSY`), then selects a provided-buffer mechanism: mode `1` uses
`IORING_REGISTER_PBUF_RING` (the default when the kernel accepts it), and mode
`2` falls back to legacy `IORING_OP_PROVIDE_BUFFERS` when PBUF_RING returns
`ENOSYS`/`EINVAL`/`EOPNOTSUPP` (or when `ANIO_IO_URING_PBUF_LEGACY=1` forces
the legacy test path; one `PROVIDE_BUFFERS` SQE provides `entries` contiguous
buffers starting at bid 0 and each recycle re-provides the consumed bid).
`uring_pbuf_mode(loop)` reports `0` none / `1` PBUF_RING / `2` legacy.
`submit_recv_multi(loop, fd, token, deadline_ms)` requires an active ring
(`EINVAL` if bit 32 is active but no ring was set up), rejects a duplicate arm
on the same fd (`EBUSY`), and submits `IORING_OP_RECV` with
`IOSQE_BUFFER_SELECT`, `IORING_RECV_MULTISHOT` and `buf_group = bgid`. Each
recv CQE carrying `IORING_CQE_F_BUFFER` copies `res` bytes from buffer id
`(flags >> 16)` into the loop receive buffer and only then recycles the buffer
(PBUF ring entry update or a legacy `PROVIDE_BUFFERS` SQE queued with the
reserved `0xfffffffffffffffb` user_data), appending a ready entry with
`ready_data`, `ready_result == res` and token/op; the op stays pending while
`IORING_CQE_F_MORE` is set. A terminal CQE (no `MORE`, EOF `res == 0`,
`-ENOBUFS` on buffer exhaustion, or error) completes the op through
`op_finish`/ready metadata/deferred delivery exactly once. `-ENOBUFS` (`105`)
is surfaced as a ready/completion error when all provided buffers are
consumed. When multishot is unavailable on an io_uring loop (missing active
bit or kernel rejects the multishot SQE with `ENOSYS`/`EINVAL`/`EOPNOTSUPP`),
`submit_accept_multi`/`submit_recv_multi` degrade to per-operation
`submit_accept`/`submit_recv` (one completion per call), increment
`uring_multishot_fallback_count(loop)` and record the positive errno in
`uring_multishot_fallback_error(loop)`; if the kernel rejects a multishot SQE
at CQE time, the same request slot is converted to a single-shot raw SQE with
a raw-flag marker and the fallback is counted. On epoll/IOCP the helpers
return `-1`/`ENOSYS` (or `false`/`ENOSYS`) with zero fallback counters.
Cancelling a raw multishot or single-shot op marks the request dead and queues
`IORING_OP_ASYNC_CANCEL`; late CQEs are discarded as dead letters (provided
buffers still recycled for recv) and the slot is cleared only on the terminal
CQE, so `io_uring_pending_requests` returns to zero; `loop_free`/cleanup
unregisters PBUF_RING buffers in mode `1` or destroys the raw ring for legacy
mode `2`, unmaps host ring/data mappings and releases all loop memory. Counters:
`uring_multishot_accept_cqes`, `uring_multishot_recv_cqes`,
`uring_async_cancels`; `uring_sqpoll_active`/`loop_sqpoll_active`,
`loop_single_issuer` and `loop_defer_taskrun` report the raw-ring
SQPOLL/SINGLE_ISSUER/DEFER_TASKRUN flags. Raw request kinds: `15` fixed-buffer read, `16`
fixed-buffer write, `17` fixed-file staging read, `18` fixed-file staging
write, `19` multishot accept, `20` multishot recv, `21` NOP, `22` raw write
(staged, SQE flags), `23` raw shutdown, `24` raw close. When only raw
requests are active, `poll` waits on the raw ring (internal timeout plus
`IORING_ENTER_GETEVENTS`) rather than idling on the high-level ring, so
multishot completions are delivered immediately.

Measured host selection (Linux `7.3.0-15-generic`, x86_64): capability probe
reports all eight feature bits `0` (batch/files/buffers/SQPOLL/multishot
accept/multishot recv/SINGLE_ISSUER/deferred taskrun) and `io_uring_setup`
accepts SQPOLL alone and `SINGLE_ISSUER`+`DEFER_TASKRUN`, while the combined
`SQPOLL`+`SINGLE_ISSUER`+`DEFER_TASKRUN` request is rejected with `EINVAL`;
`loop_new_uring_opts(255, ...)` consequently records one fallback
(`loop_opt_fallback_count == 1`, `loop_opt_fallback_error == 22`,
`loop_sqpoll_active == false`, `loop_single_issuer == true`,
`loop_defer_taskrun == true`) and completes `submit_nop`/timer/pipe work on the
standard submit path. PBUF_RING registration
succeeds and default `uring_pbuf_mode` is `1`
(`IORING_REGISTER_PBUF_RING`); the legacy `IORING_OP_PROVIDE_BUFFERS` path was
exercised with `ANIO_IO_URING_PBUF_LEGACY=1` (`mode=2`) and passes the same
accept/recv/recycle flows. The archived before/after benchmark in
`bench/results/linux-uring-multishot-2026-12-22-zwy-unbuntu26.json` reports
accept +116.8% and recv +1367.7% throughput (geomean 5.64x) for persistent
multishot versus per-operation submit on that host; see
[BENCHMARKS.md](BENCHMARKS.md) for the table and caveats (two workload classes
only, no full Phase 2 claim).

Link chains and `IOSQE_CQE_SKIP_SUCCESS` (pure AnLang, additive):
`submit_write_shutdown_close(loop, fd, buf, len, offset, how, skip_mask,
token, deadline_ms)` returns a chain id and submits three raw SQEs in order:
`IORING_OP_WRITE` (`23`), `IORING_OP_SHUTDOWN` (`34`, `len = how`) and
`IORING_OP_CLOSE` (`19`). Write and shutdown carry `IOSQE_IO_LINK` (`4`);
`skip_mask` bits `1`/`2` additionally set `IOSQE_CQE_SKIP_SUCCESS` (`64`) on
write/shutdown (bit `4` and higher are rejected with `EINVAL` so the terminal
close always reports). Write payload bytes are copied into a per-request
loop-owned host staging mapping (unmapped on completion/cancel/loop_free) so
interpreter and native modes share one address-translation path. If an op
fails, later linked SQEs are not executed by the kernel and complete with
`result -1, error err_chain_cancelled()` (`125`); the failing op reports its
own positive errno (for example `EBADF` or `ENOTSOCK`). A chain table (128
entries of 96 bytes plus a 256-byte counter header, allocated lazily in loop
state offset 360 and freed by `loop_free`) tracks chain id, state (`1`
pending, `2` completed, `3` failed), first error/failed index, per-member op
ids, done mask and completed/cancelled counts; status queries are
`uring_chain_state/error/failed_index/ops/completed/cancelled/op_id` and
loop counters are `uring_link_chains*`, `uring_link_cancelled_ops`,
`uring_skip_success_submits` and `uring_skip_success_errors`.
`IOSQE_CQE_SKIP_SUCCESS` suppresses successful CQEs: standalone successful
skip ops emit no completion/ready entry and remain armed in op state `1`
(success is unobservable), any failure (including linked cancellation) still
reports its error CQE, and skip-flagged chain members are silently completed
to state `2` when the next linked CQE confirms they succeeded. Extended
single-op submits `submit_write_ex`/`submit_shutdown`/`submit_close_ex` accept
explicit SQE flags (`iosqe_io_link()`, `iosqe_cqe_skip_success()`); on
standard io_uring loops the raw ring is created lazily on first use. On epoll
loops (including explicit io_uring-to-epoll fallback) the same chain is
executed synchronously in sequence with the same completion records,
results/errors and chain status; follow-up ops are skipped on failure without
syscalls, write uses the current descriptor position, and standalone
link-flagged submits return `ENOSYS`. The epoll path does not append ready
entries for synchronous completions (callers consume the completion queue and
status queries). `io_uring_link_probe` validates raw ring
setup, `IORING_REGISTER_PROBE` support for shutdown opcode `34`, and
`IOSQE_CQE_SKIP_SUCCESS` silence via a NOP + 5 ms timeout check;
`io_uring_link_capabilities` and `io_uring_link_capability_error` expose the
result (`ENOSYS` unavailable, `EOPNOTSUPP` unsupported, `EINVAL` bad feature).

Fire-and-forget CQE_SKIP_SUCCESS slice (pure AnLang, additive): an explicit
loop switch `uring_set_cqe_skip(loop, enabled)` (valid `enabled` `0`/`1`,
epoll and io_uring loops; IOCP returns `false`/`ENOSYS`; invalid/freed loops
`false`/`EBADF`) and `uring_cqe_skip_enabled` control whether
`submit_nop_cqe_skip(loop, token, deadline_ms)`,
`submit_write_cqe_skip(loop, fd, buf, len, offset, token, deadline_ms)` and
`submit_close_cqe_skip(loop, fd, token, deadline_ms)` submit with
`IOSQE_CQE_SKIP_SUCCESS` (SQE flag `64`, capability feature bit `2`). These
fire-and-forget submissions allocate **no** op and **no** kernel request slot:
they return a positive submission id (not an op id), emit no completion or
ready entry on success, and leave `op_pending_count`,
`io_uring_pending_requests`, `completion_count` and `ready_count` unchanged.
`uring_cqe_skip_requested` counts valid calls, `uring_cqe_skip_submitted`
counts submissions queued with the flag (`requested == submitted + rejected`
for successful calls), `uring_cqe_skip_rejected` counts flag attempts degraded
to normal non-skip submissions, and `uring_cqe_skip_error` /
`uring_cqe_skip_last_error` report the last positive rejection errno (ctl
fields `1088..1176`). Kernel support is probed lazily per loop via
`io_uring_cqe_skip_probe()` (silent NOP + 5 ms timeout check) and cached;
diagnostic `ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO` and
`ANIO_IO_URING_CQE_SKIP_DISABLE=1` simulate kernel rejection/degradation.
Degraded submissions are queued without the flag using reserved user_data
`0xfffffffffffffffa`, whose late completion is silently reaped without a
completion, ready entry or dead-letter increment; a late async
`EINVAL`/`ENOSYS`/`EOPNOTSUPP` CQE for a flagged request (tracked in a
bounded 64-entry metadata table) is resubmitted unflagged and moves the
counter from `submitted` to `rejected`. Write payloads are copied into
loop-owned host staging mappings retained in a bounded 120-entry table and
unmapped by `loop_free`/`uring_opt_cleanup`; closes transfer fd ownership on
io_uring submission or close synchronously on epoll. On epoll loops
(including `ANIO_IO_URING_DISABLE=1` fallback) the same switch, counters and
sync execution semantics apply, so counters/results/pending invariants match
io_uring. `tests/anio_uring_cqe_skip_smoke.py` (`make uring-cqe-skip-test`)
covers positive NOP/write/close, metadata-table wrap (70 NOPs), rejection
degradation, argument/fd/buffer/deadline/switch boundaries, epoll/fallback
parity, fd leaks, interpreter/native parity and native ASan/LSan.

Adaptive busy-poll window (pure AnLang, additive): `uring_set_busy_poll(loop,
spin_us)` configures a bounded **user-space** busy-poll window in microseconds
for valid io_uring loops (`uring_busy_poll_max_us() == 1000`; larger requests
are clamped and the raw requested value is stored and returned by
`uring_busy_poll_requested(loop)`, while `uring_busy_poll_window(loop)` reports
the effective clamped value; `0` or an unset window disables the feature and
keeps the exact existing poll path). Negative or `> 4294967295` values return
`false`/`EINVAL`; invalid/freed/stale loops return `false`/`EBADF` and all
queries return `0`; valid epoll/IOCP loops return `false`/`ENOSYS` and keep
their existing semantics and zero counters (including explicit epoll fallback
loops created with `ANIO_IO_URING_DISABLE=1`). At `poll_io_uring` entry, once
per poll call and only when the computed wait is nonzero (would block) and the
window is nonzero, `uring_busy_poll_spin` runs for at most the effective
window: on the raw ring it calls non-blocking
`io_uring_enter(GETEVENTS, min_complete=0)` and checks the mapped CQ ring
tail/head (`raw_ring_cq_pending`); on the high-level ring it performs a
non-blocking `io_uring_submit(0, 0)` flush and an `io_uring_peek` snapshot
(the snapshot is consumed by the normal harvest path via ctl `944`). A hit
(any available completion before expiry) increments `uring_busy_poll_hits` and
skips the blocking wait (no internal timeout SQE is queued); a window that
expires with no completion increments `uring_busy_poll_misses` and falls
through to the unchanged blocking wait. `uring_busy_poll_spins` counts windows
attempted (`spins == hits + misses`); all three counters are zero for non-
io_uring/invalid/freed loops. This is a user-space adaptive spin only: it never
enables, requires or claims kernel busy-poll (`SO_BUSY_POLL`) privileges or
`IORING_SETUP_SQPOLL` (bit `8` remains a separate opt-in feature with its own
capability probe and explicit fallback), and it introduces no C/C++ engine
code. Covered by `tests/anio_uring_busypoll_smoke.py`
(`make uring-busypoll-test`): positive hit, timeout miss with blocking-wait
fallback, window 0/unset behavior, clamp + recorded request value, negative
validation, epoll and `ANIO_IO_URING_DISABLE=1` fallback, facade forwarders,
fd leak/pending-zero checks, interpreter/native parity and ASan/LSan when
available.

Bounds and truthful limits: the raw ring has 64 SQ entries; raw operations
share the 128-slot request table with the high-level ring; at most 64 fixed
file slots and 64 registered buffers (<= 1 MiB each) exist per loop; one
provided buffer mechanism (PBUF_RING or legacy PROVIDE_BUFFERS; <= 64 entries,
<= 64 KiB each) may be active at a time;
`loop_free` releases all of them. The raw opt ring/host buffer pool is a
Phase 2 reuse path, not a replacement for the legacy zero-copy `submit_read`/
`submit_write` path on the high-level ring, and it does not implement SQPOLL
CPU affinity, provided-buffer incremental/bundle modes or kernel busy-poll
privileges; `IOSQE_IO_LINK`/`IOSQE_CQE_SKIP_SUCCESS` are implemented by the
link/skip slice above, the bounded user-space adaptive busy-poll window by the
busy-poll slice above, and SQPOLL/`SINGLE_ISSUER`/deferred-taskrun option
support is covered by `tests/anio_uring_sqpoll_smoke.py`
(`make uring-sqpoll-test`) in interpreter and native modes. Kernel support is
host-dependent and always reported through the capability probe; the
benchmark result in [BENCHMARKS.md](BENCHMARKS.md) reports the measured
compute/loop comparison and does not claim the +30–50% Phase 2 target.

Regular-file async operations (`anio.file`) additionally use raw opt-ring
request kinds `25..29` (`IORING_OP_OPENAT`/`READ`/`WRITE`/`CLOSE`/`STATX`)
when the loop backend is io_uring. `io_uring_file_probe()` returns `0` or the
positive probe errno (`ENOSYS` when io_uring is disabled, `EOPNOTSUPP` when a
file opcode is missing or `ANIO_IO_URING_FILE_DISABLE` is set);
`io_uring_file_capabilities()` returns the supported bit mask (`1` open, `2`
read, `4` write, `8` close, `16` stat; `uring_file_feature_*`/`uring_file_all()`
constants) or `0`; `io_uring_file_capability_error(feature)` validates the bit
(`EINVAL` for invalid/zero or multi-bit values) and returns the probe errno.
`uring_file_check(loop)` preflights the SQE route, returning `0` when usable or
a positive errno (`ENOSYS` on non-io_uring backends, `EOPNOTSUPP` when
disabled) and recording fallback accounting. Every fallback increments
`uring_file_fallback_count(loop)`, stores `uring_file_fallback_error(loop)` and
`uring_file_fallback_reason(loop)` (`1` non-io_uring backend, `2` capability
probe failed, `3` raw ring setup failed, `4` `ANIO_IO_URING_FILE_DISABLE`,
`5` raw submission rejected, `6` composed whole-file helper uses the worker
pool, `7` fixed-file registration unsupported/disabled, `8` fixed-file slots
full, `9` fixed-file slot update failed); `uring_file_ops(loop)` reports the
file ops routed through the raw ring.

Registered fixed-file reuse (pure AnLang, default on io_uring loops): the file
route preflight ensures a 64-slot `IORING_REGISTER_FILES` table on the raw opt
ring (reusing the `uring_register_file`/`uring_opt_stop` lifecycle, slot
`0..63` cap and loop teardown unregister; `ANIO_IO_URING_FILE_FIXED_DISABLE=1`
is a diagnostic disable returning `EOPNOTSUPP`/reason `7`).
`io_uring_file_fixed_probe()` probes raw registration support and
`uring_file_fixed_slots()` returns `64`. Read/write submissions bind the
target fd to a free slot (reusing an existing slot for the same fd; a small
last-slot cache and high-water scan avoid full-table scans) and submit
`IORING_OP_READ`/`WRITE` with `IOSQE_FIXED_FILE`, continuing multi-chunk
transfers through the same slot; `uring_file_fixed_ops(loop)` and the existing
`uring_registered_file_ops(loop)` count these submissions, while
`uring_file_fixed_active(loop)`/`uring_file_fixed_slots_used(loop)` expose
table state. Successful close completion clears every slot referencing that fd
(`IORING_REGISTER_FILES_UPDATE` with `-1`) before the completion is delivered,
so the kernel table reference is dropped and the fd is closed exactly as in
the non-fixed path; open/stat stay direct raw SQEs. Slots full (`EMFILE`,
reason `8`) and slot update failures (actual errno, reason `9`) explicitly
fall back that read/write to the worker pool with recorded
`uring_file_fallback_*`/pool fallback counters (reason surfaced via
`uring_file_last_submit_reason(loop)`); a bad target fd (`EBADF`) keeps the
ordinary non-fixed SQE error path so existing negative-case counters remain
zero. Epoll, `ANIO_IO_URING_DISABLE=1` and `ANIO_IO_URING_FILE_DISABLE` keep
their prior reason `1`/`4` semantics. The `uring-file-test` smoke covers epoll,
io_uring, `ANIO_IO_URING_DISABLE=1` and `ANIO_IO_URING_FILE_DISABLE` fallback
paths on interpreter and native with fd-leak checks (raw
`URING_FILE_CAP`/`URING_FILE_PASS` markers); `make uring-file-fixed-test`
(`tests/anio_uring_file_fixed_smoke.py`) covers fixed read/write reuse,
`slots_full_fallback`, `file_disable`, `ring_disable`, `fixed_unsupported`,
fd leaks and interpreter/native parity (raw
`URING_FILE_FIXED_CAP`/`URING_FILE_FIXED_PASS` markers).

## 12. Loop idle/prepare/check hooks and `run`/`run_once`

This pure-AnLang slice fills the roadmap Loop hook gap without adding C/C++
engine code or new AnLangCode primitives. AnLang v1 static function values
(`(fnref NAME)`) cannot be stored in `bytes` state, so following the existing
callback convention (`anio.signal.dispatch` and `std.sched.run_once`), the
loop stores ordered hook slots and `run`/`run_once` accept the static
per-phase callbacks:

```text
(fn (params u64) (ret unit) (effects io alloc abort))
```

Hook kinds are `hook_prepare() = 1`, `hook_idle() = 2` and
`hook_check() = 3`. `loop_hook_register(loop, kind, ctx)` returns a positive
handle encoding the loop tag, 6-bit slot index and 25-bit registration
order; `0` is returned for invalid/freed/stopped loops, invalid kinds,
duplicate active `(kind, ctx)` pairs, a full 64-slot table or allocation
failure. `loop_hook_unregister` removes an active slot and returns `false`
for unknown, stale, removed, forged or cross-loop handles; queries
(`loop_hook_count`, `loop_hook_total`, `loop_hook_handle`,
`loop_hook_ctx`, `loop_hook_kind`, `loop_hook_valid`) validate the same
handle/loop rules and return `0`/`false` on failure. Slots are ordered by
monotonic registration sequence, so slot reuse after unregister never
changes iteration order.

Iteration semantics (`run_once` and each `run` iteration):

1. At iteration start, invoke every active prepare hook in registration
   order with its `ctx` (snapshot of the order high-water mark at phase
   start).
2. If the loop is stopped after prepare, clear ready state and return `0`
   without polling or invoking idle/check hooks.
3. Otherwise compute the poll timeout: when there are no pending timers
   (`timer_count == 0`), no ready events (`ready_count == 0`) and at least
   one idle hook, invoke idle hooks in registration order and call `poll`
   with timeout `0` (non-blocking) instead of waiting; otherwise call `poll`
   with `timeout_ms`, which `poll` bounds by the earliest timer/operation
   deadline. If idle hooks request stop, clear ready state and return `0`
   without polling/checking.
4. After `poll` returns a non-negative ready count, invoke every active
   check hook in registration order with its `ctx`. A stop processed during
   `poll` still runs the check phase before the iteration finishes; a
   `poll` error (`-1`) skips check and is returned.

Modifications made by a callback take effect safely: hooks registered during
a phase have a newer order than the phase snapshot and run from the next
phase/iteration; hooks unregistered before their turn are skipped;
unregistering the currently executing hook is safe. Nested `run`/`run_once`
on the same loop is rejected with `-1` via the per-loop in-progress flag
(state field `248`); distinct loops are independent. Invalid/freed loops
return `-1` from `run`/`run_once` and `0`/`false` from hook queries;
`loop_free` releases the lazy hook table. `run` loops until
`loop_stopped` or error and returns the saturated sum of ready-event counts;
the semantics are identical on epoll, io_uring and io_uring-to-epoll
fallback loops. Covered by `tests/anio_loop_hooks_smoke.py`
(`make loop-hooks-test`) in interpreter and native modes with ASan/LSan when
available.
