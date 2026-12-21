# Operation model: ids, completions, cancellation and deadlines

Status: implemented in `src/anio.anl` (module `anio`), pure AnLang with a
per-loop `std.mem` arena for the state and table storage and a reusable
`bytes` timer heap; Linux epoll, Windows IOCP and Linux io_uring backends share
the same op model, with io_uring integration in `src/anio.anl` and the provider
facade `src/anio_uring.anl` (`anio.uring`). Normative requirements come from
[STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) §2 and RFC Antruly/anio#6.

This document describes the low-level polling/op model exported by the loop:
stable operation ids, per-operation states, deterministic cancellation,
per-operation deadlines, a bounded completion queue and event-driven fd
actions. TCP stream helpers built on this model are specified in
[OP_TCP.md](OP_TCP.md); DNS wire/async query helpers live in `anio.dns`
(`src/anio_dns.anl`, kind `4101`, action `aux3 = 5`), and asynchronous TLS
transport over AnLangCode `std.tls` stepwise handles lives in `anio.tls`
(`src/anio_tls.anl`, kinds `4110..4112`, action `aux3 = 6`), documented in
[API.md](API.md) and [STABLE_API.md](STABLE_API.md). Async file helpers on this
model are implemented in `src/anio_file.anl` (module `anio.file`, kinds
`8193..8199`) and described in §8. Existing loop, timer, ready-event,
fd-registration and `anio.tcp` APIs are unchanged. The network-advanced slice
adds graceful bulk cancellation (`loop_shutdown`), cross-thread ready-event
posts (`loop_post`) and cross-thread cancel/stop requests
(`loop_post_cancel`/`loop_post_stop`) processed by the loop thread on its next
`poll`, plus `anio.worker` helpers for one loop per `std.thread` worker;
operations themselves remain loop-thread owned.

## 1. Public API

All functions below are in module `anio` (`src/anio.anl`) and have effects
`io alloc`, except `err_timeout()` which is pure `(effects)`. The separate
`anio.file` module completes plain ops through the same records/completion
queue; its functions are listed in §8 and [STABLE_API.md](STABLE_API.md).

| Function | Semantics |
| --- | --- |
| `op_begin(loop i64, kind u32, token u64, deadline_ms i64) -> i64` | Begin a pending operation and return its positive stable id, or `-1` on invalid/freed/stopped loop, negative or overflowing deadline, id exhaustion, or table full at the maximum capacity. |
| `op_finish(loop i64, op i64, result i64, err i64) -> bool` | Transition a pending operation to completed, store `result`/`err`, append one completion record. `false` if not pending, unknown, forged, cross-loop, or the completion queue is full. |
| `op_cancel(loop i64, op i64) -> bool` | Transition a pending operation to cancelled without appending a completion. `false` if not pending/known. |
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
| `err_timeout() -> i64` | Stable deadline-expiry completion error code `110` (`ANIO_ERR_TIMEOUT`). |

Cross-thread control APIs interacting with this model (module `anio`):
`loop_post_cancel(loop, op)` queues a cancellation request from another thread;
the loop thread processes it during the next `poll` by calling `op_cancel`
(same pending -> cancelled transition, no completion, action fd/buffer
cleanup). `loop_shutdown(loop)` runs on the loop thread, calls `op_cancel` for
every pending op, clears pending timers, sets the stop flag and wakes a blocked
`poll`, returning the number of cancelled ops. `loop_post`/`loop_post_stop`
carry ready-event and stop requests over the same cross-thread queue; no
operation is created or completed off the loop thread.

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
(`anio.dns.submit_query`), and `anio.tls` reserves kinds `4110..4112` for TLS
handshake/read/write (`src/anio_tls.anl`). `aux3` values `1..4` are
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

## 2. Operation states and transitions

Per-operation state values:

| Value | Name | Meaning |
| --- | --- | --- |
| `0` | free/unknown | Empty record, unknown id, evicted/recycled id, or invalid/freed loop. |
| `1` | pending | Operation is active and may be finished, cancelled, or expired by its deadline. |
| `2` | completed | Finished by `op_finish` or deadline expiry; one completion was appended. |
| `3` | cancelled | Cancelled by `op_cancel`; no completion was appended. |

Legal transitions:

| From | Trigger | To | Completion appended | Return |
| --- | --- | --- | --- | --- |
| — | `op_begin` (allocates/initializes slot) | pending | no | id > 0 |
| pending | `op_finish(loop, op, result, err)` | completed | yes (`result`, `err`) | `true` |
| pending | deadline passes and `poll` expires it | completed | yes (result `0`, error `err_timeout()`) | — |
| pending | `op_cancel(loop, op)` | cancelled | no | `true` |
| completed | `op_finish` | unchanged | no | `false` |
| completed | `op_cancel` | unchanged | no | `false` |
| cancelled | `op_finish` | unchanged | no | `false` |
| cancelled | `op_cancel` | unchanged | no | `false` |
| unknown/free/forged/cross-loop | any op operation | unchanged | no | `false` / `0` / `-1` |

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
- **`poll(loop, timeout_ms)` expiry**: after `epoll_wait` returns, `poll` reads
  the current monotonic time and expires pending operations whose stored
  deadline is nonzero and `<= now`. Existing loop timers fire in the same
  iteration; operation expiry does not emit ready events and does not change
  the `poll` return value (the ready-event count).
- **Deterministic order**: expired operations are emitted in
  `(deadline_ns ascending, op_id ascending)` order. Up to 64 operations are
  expired per `poll`; if more are due, the remaining operations stay pending
  and are expired on subsequent polls (whose wait is computed as `0` because
  the earliest deadline is already due).
- **Wait computation**: `compute_wait` considers the earliest pending timer
  deadline and the earliest pending operation deadline, and shortens the
  `epoll_wait` timeout to the earliest of those and the caller `timeout_ms`.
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
`anio.file` reports positive POSIX errno values in the completion/op `error`
field (`ENOENT`/`EACCES`/`EISDIR`/`EINVAL`/`EFBIG`/`EBADF`/`ENAMETOOLONG`, plus
`ECANCELED` for queued jobs cancelled by `pool_shutdown`), with `result -1`;
see §8.

## 7. Loop lifecycle and memory strategy

- **Loop state and arena**: `loop_new` allocates one `std.mem` arena (initial
  payload 262144 bytes, growing up to the `std.mem` 16 MiB cap) containing the
  288-byte state block at arena offset 32, followed by the ready table, op
  table, completion queue and IOCP registration/pending/metadata tables. The
  state block fields are: `0` backend handle, `8` wakeup handle, `16` timer
  heap `bytes` handle, `24` heap count, `32` next timer id, `40` stopped, `48`
  ready count, `56` timer-ready count, `64` ready arena offset, `72` heap
  capacity, `80` op-table arena offset, `88` op-slot capacity, `96` next op
  sequence, `104` pending count, `112` completion arena offset, `120`
  completion count, `128` loop tag, `136` op-slot high-water count, `144`
  reuse-list head (slot + 1 encoded, `0` empty), `152` backend tag (`1` epoll,
  `2` IOCP, `3` io_uring), `160` IOCP/io_uring registration-table arena offset,
  `168` IOCP pending-submission table arena offset, `176` IOCP receive-data
  `bytes` handle, `184` IOCP delivery-order counter, `192` ready-metadata
  arena offset, `200` full tagged loop handle, `208` loop magic, `216` post-pipe
  read fd (epoll; `0` on IOCP/io_uring), `224` post-pipe write fd, `232` 4 KiB
  post drain buffer `bytes` handle, `240..248` reserved, `256` io_uring ctl
  arena offset, `264` recorded provider fallback errno, `272` requested
  provider id. The state block is 288 bytes. Ready entries remain 16 bytes
  (token, events); IOCP/io_uring completion metadata (result, error, op_id,
  data_off, data_len) lives in a parallel 40-byte record per entry in the
  ready-metadata region.
- **Loop handle**: a positive generation-tagged arena `bytes` handle. Bits
  `0..3` and `48..62` hold a nonzero 19-bit generation, bits `4..47` hold the
  16-byte-aligned arena handle, and bit `63` is zero. `valid_loop` decodes the
  arena handle, checks `bytes.is_live`, and compares the stored self handle
  and magic before any dereference, so freed/stale/forged handles are rejected
  without a tombstone allocation.
- **Timer heap**: a growable `bytes` buffer of 24-byte records (`id`,
  `deadline_ns`, `repeat_ns`) starting at 64 records. Growth doubles
  capacity in place via `bytes.reserve` + `bytes.set_len` (up to 524288
  records) and `timer_stop` compacts the heap, so capacity is reused across
  cycles. Zero-delay timers use an immediate deadline fast path without a
  clock read, and heap/ready hot paths use inline 24-byte record loads/stores.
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
  `aux3 = 5` loop-owned socket during the same scan), frees the timer heap
  `bytes` buffer and IOCP receive-data buffer, and calls `std.mem.arena_free`
  on the loop arena so the state block and all arena-backed tables are
  released together. No state header is retained; stale handles are rejected
  by generation/self-handle validation and `bytes.is_live`. Repeated
  `loop_free` is a no-op.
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
- **io_uring tables**: backend tag `3` allocates a 512-byte ctl block in the
  loop arena (ring handle, request-table handle, fd-registration arena offset,
  loop-timeout list, wake eventfd poll state and counters), a 64 x 64-byte fd
  registration table in the arena, and a separate fixed 128 x 192-byte request
  table `bytes` buffer (kept outside the arena so kernel-owned buffer/pointer
  lifetimes cannot be invalidated by arena growth). The request table tracks
  `state` (`0` free, `1` active, `3` deferred delivery, `4` cancelled/dead),
  kind, bound op id, token, runtime `user_data`, fd, buffer handle, length,
  offset, events, ready data offsets, result/error, deferred order and owned
  buffer flag. `loop_free` destroys the io_uring ring (closing/unmapping and
  cancelling pending kernel requests), frees any remaining owned request
  buffers, closes the wake eventfd, frees the request table, rbuf and timer
  heap, then releases the arena.
- **Memory boundedness**: a loop that repeatedly begins/finishes/cancels
  operations reuses slots and keeps its tables at the peak-concurrency size;
  clearing completions resets the queue count without allocation. Repeated
  loop create/free cycles release their arena and timer heap on every
  `loop_free` with no tombstone retention. `tests/anio_op_smoke.py` exercises
  1000 begin/cancel/finish cycles under AddressSanitizer when available;
  `tests/anio_mem_smoke.py` (`make mem-test`) covers repeated loop/op/timer
  cycles, forged/stale handle rejection, slot/heap reuse and a native
  AddressSanitizer/LeakSanitizer pass.

## 8. Async file operations (`anio.file`)

`src/anio_file.anl` (module `anio.file`) implements asynchronous open, read,
write, append and close on this operation model. Blocking file syscalls run on
a bounded `std.thread` worker pool coordinated by `std.sync` mutexes and
atomics with a `bytes`-backed job table (`std.os` supplies only thin syscall
wrappers); worker threads never touch loop state and call `loop_wake(loop)` when
a job finishes.

- **Kinds**: `8193` open, `8194` read, `8195` write, `8196` append, `8197`
  close, `8198` read_file, `8199` write_file (pure `kind_*` accessors). Ops are
  plain (`aux3 == 0`); the loop does not interpret their aux fields.
- **Submission**: `submit_open`, `submit_read`, `submit_write`,
  `submit_close`, `submit_read_file`, `submit_write_file`,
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
  `submit_write` and path `submit_write_file`/`submit_append_file` result =
  bytes written; `submit_close` result = 0; `submit_read_file` result = owned
  `bytes` handle (> 0, free with `bytes.free`; `op_data` copies it). Failures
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
  use zero-copy `std.os.read_into`/`write_from` spans.
- **Threading caveat**: `std.thread.spawn` in the AnLangCode interpreter is
  synchronous at this snapshot, so worker file calls run inline and blocking
  files block interpreter runs; native builds run real worker threads with
  concurrent jobs. Observable op/completion semantics are identical in both.
- **Not covered yet**: stat, rename, unlink, mkdir, directory listing and
  native overlapped file completion on IOCP; no callback layer.

## 9. Non-goals

- No thread-safe or cross-thread operation submission/completion or direct
  loop mutation; loops stay single-threaded. Cross-thread interaction is
  limited to ready-event posts (`loop_post`), cancel/stop requests
  (`loop_post_cancel`/`loop_post_stop`, epoll only in this slice) and
  `loop_wake`/`loop_stop`. `loop_shutdown` is loop-thread only. `anio.file`
  pools run workers on other threads but only harvest results on the loop
  thread and signal via `loop_wake`.
- No process-wide monotonic id counter (no hidden global mutable state).
- No general UDP or Unix-socket operation model; TCP connect/accept/recv/send
  live in `anio.op_tcp` (see [OP_TCP.md](OP_TCP.md)), and `anio.dns` adds one
  connected-UDP receive action (`aux3 = 5`, kind `4101`) for async DNS query
  replies, including loop-owned fd close on completion/expiry/cancel.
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
- No callback layer built on the op model in this change (AnLang function
  values/`fnref` callbacks are a follow-up).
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
completion counts returning to zero.

Cross-platform op-model evidence (Linux epoll interpreter+native and Windows
10 IOCP interpreter on the VM, including op deadline/cancel checks) is recorded
in [evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md); io_uring/kqueue op
coverage is unverified because those backends do not exist yet.

Existing coverage remains:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make test        # timer smoke
ANLANG_ROOT=/home/zwy/AnLangCode make tcp-test    # TCP smoke
ANLANG_ROOT=/home/zwy/AnLangCode make op-tcp-test # TCP op integration smoke
ANLANG_ROOT=/home/zwy/AnLangCode make dns-test    # DNS wire/cache/async UDP smoke
ANLANG_ROOT=/home/zwy/AnLangCode make net-advanced-test # workers/cross-thread post/shutdown smoke
```

`tests/anio_op_tcp_smoke.py` covers `anio.op_tcp` loopback
connect/accept/recv/send through the completion queue, `op_data`, readiness
observation, deadline timeout (`err_timeout()`), deterministic cancel, stale/
forged/cross-loop/duplicate rejects and completion queue bounds/clear in
interpreter and native modes (with AddressSanitizer when available).
`tests/anio_dns_smoke.py` covers `anio.dns` wire vectors/bad packets,
resolver config, cache TTL/LRU and async connected-UDP queries against a local
mock with deadline timeout, cancellation and owned-fd cleanup in interpreter
and native modes. `tests/anio_bench_matrix_smoke.py` (`make bench-matrix-test`) runs the
benchmark drivers in quick interpreter+native mode and the full matrix
(`bench/run.sh --matrix --reps 5`) and validates medians, Phase 1 gate ratios,
Phase 2 target status and unverified workload markers in
`bench/results/<date>-<host>.json`/`.md`; the committed 2026-12-22 result is a
Phase 1 gate FAIL (1k concurrent DNS burst: 0.074x throughput, 16.72x p99) and
Phase 2 NOT_MET; all timer/cancellation/TCP/UDP/RSS cells pass. `tests/anio_evidence_smoke.py` (`make evidence-test`)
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
- Cancellation and dead-letter cleanup: because the current `std.os` io_uring
  surface does not expose `IORING_OP_ASYNC_CANCEL`, `op_cancel`/deadline
  expiry transition the op to terminal state immediately and mark its request
  slot `4` (dead). The kernel operation may still complete later; that CQE is
  matched to the dead slot and discarded, incrementing
  `io_uring_dead_letters`, without appending a second completion or ready
  event. Ring-owned buffers are freed only when the late CQE is harvested (or
  when `loop_free` destroys the ring), never while a kernel request may still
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
  register probe also works in both modes. Known Phase 2 gaps: no kernel
  async-cancel/multishot/provided-buffer/SQPOLL/registered-file path yet, and
  one internal wake-eventfd poll plus up to 24 tracked wait-timeout SQEs count
  against the bounded ring request budget.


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
