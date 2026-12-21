# Operation model: ids, completions, cancellation and deadlines

Status: implemented in `src/anio.anl` (module `anio`), pure AnLang with
`bytes`-backed tables. Normative requirements come from
[STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) §2 and RFC Antruly/anio#6.

This document describes the low-level polling/op model exported by the loop:
stable operation ids, per-operation states, deterministic cancellation,
per-operation deadlines, a bounded completion queue and event-driven fd
actions. TCP stream helpers built on this model are specified in
[OP_TCP.md](OP_TCP.md). Async file helpers on this model are implemented in
`src/anio_file.anl` (module `anio.file`, kinds `8193..8199`) and described in
§8. Existing loop, timer, ready-event, fd-registration and `anio.tcp` APIs are
unchanged.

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

Tokens may be any `u64` at the op layer, including `0`; only `add_fd` reserves
token `0` for the loop's wakeup eventfd. Kinds may be any `u32`; `anio.op_tcp`
reserves kinds `4097..4100` for connect/accept/recv/send and uses `aux3`
values `1..4` as built-in action codes. A plain op has `aux3 == 0` and its
aux fields are opaque caller data (never freed or interpreted by the loop).
For action ops (`aux3 != 0`), `aux0` is the fd, `aux1` an owned `bytes` buffer
handle, `aux2` a recv max length / send progress offset; the loop unregisters
the fd and frees `aux1` on cancel/expiry/error/send completion/slot reuse as
documented in [OP_TCP.md](OP_TCP.md).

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
- **Loop tag**: the tag is a 32-bit mixed fingerprint of the loop's retained
  state-header handle (`bytes` handle). Freed loop headers remain allocated as
  tombstones and are never reused, so distinct loops receive distinct handles;
  a collision of the 32-bit fingerprint is theoretically possible but not
  observable in normal use. A cross-loop id is rejected before scanning the
  target loop's table because its low 32 bits do not match the target loop's
  tag, and a matching record must also carry the exact id.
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
  pushed on the reuse list.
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
| `110` | `err_timeout()` | Operation deadline expired. Completion `result` is `0`, `error` is `110`; op record state becomes completed with the same result/error. |

`ANIO_ERR_TIMEOUT` is an anio-stable code (numeric `110`, also Linux
`ETIMEDOUT` by coincidence; it is not a platform errno pass-through). Results
and errors supplied to `op_finish` are caller-defined `i64` values and are
returned unchanged. Validation failures use the documented sentinels (`-1`,
`false`, `0`) rather than errno; loop-module operations do not set or read
errno. `anio.tcp` error reporting through `last_errno()` is unchanged.
`anio.file` reports positive POSIX errno values in the completion/op `error`
field (`ENOENT`/`EACCES`/`EISDIR`/`EINVAL`/`EFBIG`/`EBADF`/`ENAMETOOLONG`, plus
`ECANCELED` for queued jobs cancelled by `pool_shutdown`), with `result -1`;
see §8.

## 7. Loop lifecycle and memory strategy

- **Loop header**: the retained state header is a 256-byte `bytes` buffer:
  offsets `0..72` keep the backend handle/wakeup and timer/ready fields; `80`
  op-table handle, `88` op-slot capacity, `96` next op sequence, `104` pending
  count, `112` completion-buffer handle, `120` completion count, `128` loop
  tag, `136` op-slot high-water count (`op_used`), `144` reuse-list head
  (slot + 1 encoded, `0` empty), `152` backend tag (`1` epoll, `2` IOCP),
  `160` IOCP registration-table handle, `168` IOCP pending-submission table
  handle, `176` IOCP receive-data buffer handle, `184` IOCP delivery-order
  counter, `192` IOCP ready-metadata buffer handle, `200..248` reserved.
  Ready entries remain 16 bytes (token, events); IOCP completion metadata
  (result, error, op_id, data_off, data_len) lives in a parallel 40-byte
  record per entry in the ready-metadata buffer.
- **Op table**: one `bytes` buffer of 128-byte records:
  `0 state`, `8 kind`, `16 token`, `24 op_id`, `32 result`, `40 error`,
  `48 deadline_ns`, `56 reuse link`, `64 aux0`, `72 aux1`, `80 aux2`,
  `88 aux3`, `96..127` reserved. It starts at 64 slots (8192 bytes),
  allocated in `loop_new`, and grows by 64 slots (8192 bytes via
  `bytes.reserve` + `bytes.set_len`) up to 16384 slots only when the reuse list
  is empty and the high-water count reached capacity. A completed or cancelled
  slot is pushed onto a LIFO reuse list (stored in recorded offset 56 and loop
  offset 144); `op_begin` pops it in O(1). When the list is empty it takes the
  next unused slot below `op_used`/capacity, growing only if needed. Lookup and
  deadline scans are bounded by `op_used`, the high-water number of slots ever
  touched, not the full capacity; after reuse the table stays at the peak
  concurrency size instead of growing with operation count. Action-op buffers
  retained for a completed recv are freed when the slot is reused.
- **Completion buffer**: one fixed 163840-byte `bytes` buffer (4096 x 40 bytes)
  allocated in `loop_new`.
- **`loop_free`**: writes the tombstone into all header fields (backend/wakeup
  handles `UINT64_MAX` or `0`, handles/counts `0`, backend tag `0`, stopped
  `1`), cancels/drains pending IOCP requests best-effort and closes loop-owned
  backend handles, frees the timer heap, ready buffer, op table, completion
  buffer and any IOCP buffers. The 256-byte header remains allocated so stale
  handles are rejected without use-after-free. Owned action-op `aux1`
  buffers are freed while scanning the op table before it is freed.
- **Hot path**: epoll `poll` performs no heap allocation; deadline checks scan
  at most `op_used` records twice (wait computation + expiry selection) and
  completion appends write into the preallocated buffer. IOCP `poll` uses
  preallocated registration/pending tables; only the receive-data buffer may
  grow when recv payloads are appended. Operation-table growth happens only in
  `op_begin` when concurrency exceeds the current slot capacity.
  Ready I/O entries are dispatched to pending action ops by scanning the
  bounded ready list and looking up each token's pending record; no allocation
  occurs, and an action op is skipped (left pending) when the completion queue
  is full.
- **Memory boundedness**: a loop that repeatedly begins/finishes/cancels
  operations reuses slots and keeps its buffers at the peak-concurrency size;
  clearing completions resets the queue count without allocation. The test
  suite exercises 1000 begin/cancel/finish cycles, clears completions, checks
  pending/count are zero, and runs the native binary under AddressSanitizer
  when available.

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

- No thread-safe or cross-thread operation submission/completion; loops stay
  single-threaded and cross-thread wakeup is limited to
  `loop_wake`/`loop_stop`. `anio.file` pools run workers on other threads but
  only harvest results on the loop thread and signal via `loop_wake`.
- No process-wide monotonic id counter (no hidden global mutable state).
- No integration of UDP or Unix-socket operations with op ids; TCP
  connect/accept/recv/send live in `anio.op_tcp` (see [OP_TCP.md](OP_TCP.md))
  and async file open/read/write/append/close live in `anio.file` (§8). The
  raw fd registration (`add_fd`/`remove_fd`) and raw `anio.tcp` helpers remain
  unchanged and are usable independently.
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

## 10. Verification

`tests/anio_op_smoke.py` generates and runs an AnLang program in interpreter
and native modes (plus an AddressSanitizer pass when `libasan` is present):

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make op-test
```

Coverage: begin/finish/result/error/token/kind and token 0; cancel pending
with no completion; duplicate finish; cancel after complete; cancel twice;
unknown/forged/negative/cross-loop/free-loop ids and invalid loop handles;
invalid/overflowing deadlines; 30 ms deadline expiry with `err_timeout()`;
non-blocking and bounded `poll` wait; two deadlines and equal-deadline
ordering; monotonic never-reused ids; timer/`add_fd`/`remove_fd` integration
with the op table active; and 1000 begin/cancel/finish cycles with pending and
completion counts returning to zero.

Existing coverage remains:

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make test        # timer smoke
ANLANG_ROOT=/home/zwy/AnLangCode make tcp-test    # TCP smoke
ANLANG_ROOT=/home/zwy/AnLangCode make op-tcp-test # TCP op integration smoke
```

`tests/anio_op_tcp_smoke.py` covers `anio.op_tcp` loopback
connect/accept/recv/send through the completion queue, `op_data`, readiness
observation, deadline timeout (`err_timeout()`), deterministic cancel, stale/
forged/cross-loop/duplicate rejects and completion queue bounds/clear in
interpreter and native modes (with AddressSanitizer when available).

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
