# TCP operations on the anio operation model

Status: implemented in `src/anio_op_tcp.anl` (module `anio.op_tcp`), pure
AnLang on top of `anio` (`src/anio.anl`) and `anio.tcp` (`src/anio_tcp.anl`).
Normative operation-model rules come from [OP_MODEL.md](OP_MODEL.md); this
document specifies the TCP submission helpers and their limits.

## 1. Public API

All functions are in module `anio.op_tcp` (`src/anio_op_tcp.anl`) and have
effects `io alloc`, except the four constant kind accessors which are pure
`(effects)`.

| Function | Semantics |
| --- | --- |
| `kind_connect() -> u32` | Operation kind `4097`. |
| `kind_accept() -> u32` | Operation kind `4098`. |
| `kind_recv() -> u32` | Operation kind `4099`. |
| `kind_send() -> u32` | Operation kind `4100`. |
| `submit_connect(loop i64, fd i64, ip string, port u32, token u64, deadline_ms i64) -> i64` | Begin a non-blocking IPv4 connect on caller-owned `fd` via `anio.tcp.connect_start`, register `fd` for write readiness and return a stable pending op id. Completion: `result == 0`, `error == 0` on success; `result == -1`, `error == errno` on connect failure. |
| `submit_accept(loop i64, listener_fd i64, token u64, deadline_ms i64) -> i64` | Submit an accept operation on a listening socket. Completion: `result == accepted_fd (> 0)`, `error == 0`, or `result == -1`, `error == errno`. |
| `submit_recv(loop i64, fd i64, max_len u64, token u64, deadline_ms i64) -> i64` | Submit a single receive of up to `min(max_len, 16 MiB)` bytes. Completion: `result == bytes received` and `error == 0`; `result == 0, error == 0` at EOF; `result == -1, error == errno` on socket error. Received bytes are fetched with `op_data(loop, op)`. `max_len == 0` completes immediately with result `0`. |
| `submit_send(loop i64, fd i64, data string, token u64, deadline_ms i64) -> i64` | Copy `data` into an owned buffer and submit a send operation. Completion: `result == str.len(data)`, `error == 0` when all bytes were sent; partial writes advance internal progress and keep the op pending until all bytes are sent; on hard error `result == bytes sent so far`, `error == errno`. Empty `data` completes immediately with result `0`. |
| `op_data(loop i64, op i64) -> string` | Return an owned copy of the received bytes of a completed receive operation. Returns `""` when the op is unknown/stale/recycled, still pending, cancelled, timed out, or finished with an error. |

`deadline_ms` has the operation-model meaning: `0` disables the deadline, `< 0`
or overflowing values are rejected by `op_begin`. Invalid/freed/stopped loops,
invalid deadlines, id exhaustion or op-table exhaustion make every `submit_*`
return `-1` without creating an operation.

If a submit helper completes inline (empty send, `max_len == 0` receive, or
immediate setup failure) and the completion queue is full, the partially
created operation is cancelled and the helper returns `-1` instead of leaving
an uncompletable pending slot.

## 2. Fd, token and readiness integration

- **Ownership**: the caller owns every socket fd and must keep it open while an
  operation is pending. `submit_*` registers the fd with `anio.add_fd` using the
  **operation id** as the epoll token (nonzero positive). The caller's `token`
  argument is stored in the op record by `op_begin` and is returned unchanged by
  `op_token`/`completion_token`; it is independent of the epoll token.
- **One op per fd**: while an operation is pending on an fd, no other
  `submit_*` or manual `add_fd`/`remove_fd` should use that fd. A second
  submission fails at `add_fd` (`EEXIST`) and completes immediately with
  `result -1`, `error == errno`.
- **`poll` dispatch**: `anio.poll` collects I/O readiness as before and then
  dispatches ready entries to pending event-driven ops. For an op-managed fd the
  ready entry remains visible in the ready list, with `ready_token` equal to the
  op id and the normal read/write/error bits (`1`/`2`/`4`). Poll returns the
  same ready-event count as without ops.
- **Cleanup**: completion, cancellation or deadline expiry unregisters the fd
  from epoll (`epoll_del`) and frees owned send/receive buffers. It never closes
  the caller's fd. An accepted fd returned as `result` is owned by the caller
  and is **not** registered in the loop; register it with a subsequent
  `submit_recv`/`submit_send` or `add_fd`.
- **Ordering with expiry**: `poll` expires due deadlines before collecting and
  dispatching I/O. If an op's deadline has passed in the same iteration where
  its fd is ready, expiry wins: the completion is `result 0`,
  `error == err_timeout()` (`110`) and the I/O action is not executed.
- **Full completion queue**: if the completion queue already holds 4096 records
  when a ready fd would complete, `poll` leaves the op pending with its fd still
  registered; clear completions and poll again to finish it. For a partial send,
  no bytes are sent while the queue is full.

## 3. Actions, errors and cancellation

`submit_*` attaches metadata through the generic op extension fields:
`aux0 = fd`, `aux1 = owned send/recv bytes buffer handle (or 0)`,
`aux2 = recv max_len or current send offset`, `aux3 = action code`
(1 connect, 2 accept, 3 recv, 4 send). `poll` performs the corresponding
non-blocking syscall on readiness:

| Action | On readiness | Pending when | Terminal |
| --- | --- | --- | --- |
| connect | `socket_error(fd)` | not applicable | success `(0, 0)`; failure `(-1, soerr)` or `(-1, errno)`. On Linux `EPOLLOUT`/`EPOLLERR` both trigger completion. |
| accept | `accept(fd)` | `EAGAIN`/`EWOULDBLOCK`/`EINTR` | `(new_fd, 0)` or `(-1, errno)` |
| recv | `recv_into(fd, buffer, 0, max_len)` | `EAGAIN`/`EWOULDBLOCK`/`EINTR` | data `(n, 0)` with buffer length `n`; EOF `(0, 0)`; error `(-1, errno)` |
| send | `send_from(fd, buffer, offset, remaining)` | `EAGAIN`/`EWOULDBLOCK`/`EINTR`, or partial `n > 0` with `offset + n < total` | all sent `(total, 0)`; error `(offset, errno)` |

`result` and `error` conventions:

- Success uses `error == 0`; socket failures use `result == -1` (or bytes sent
  so far for send) and `error == errno` as returned by `anio.tcp.last_errno()`
  / `std.os`. Socket errors are platform errno values, not translated.
- Deadline expiry always produces `result == 0`, `error == err_timeout()`
  (`110`), both in the completion record and the op record. An expired
  operation can no longer be finished or cancelled.
- `op_cancel(loop, op)` deterministically cancels a pending TCP op: the fd is
  unregistered, owned buffers are freed, the state becomes cancelled (`3`), and
  no completion is appended. A later `poll` cannot complete the cancelled op.
- Second `op_finish`, `op_cancel` after completion/cancellation/expiry,
  `op_finish` after cancellation, unknown/forged/cross-loop ids and negative ids
  are rejected with `false`/`0`/`""` without modifying state or appending a
  completion. Ids are monotonic per loop and never reused; once a slot is
  recycled, the old id resolves to unknown/stale (`op_state == 0`,
  `op_data == ""`).

## 4. Partial writes and backpressure

`submit_send` copies the full payload into a `bytes` buffer at submission
(so the caller's string need not stay alive). Each writable readiness sends as
much as the kernel accepts with `send_from`; on a partial write the offset in
`aux2` advances, the op stays pending, and level-triggered write readiness
retries on subsequent `poll` calls. A `send` completion means all bytes were
accepted by the kernel; it does not wait for peer receipt. On a hard error after
partial progress, `result` reports the bytes sent so far and `error` the errno.
There is no internal queueing of multiple concurrent sends on one fd; issue a
new `submit_send` after the previous op completes.

## 5. Deadlines and bounds

Deadlines use the same monotonic clock and `poll` expiry machinery as
[OP_MODEL.md](OP_MODEL.md) §4: `poll` shortens its wait to the earliest pending
op deadline, expires up to 64 due ops per poll in `(deadline_ns, op_id)` order,
and expiry with a full completion queue pauses. The test suite uses bounded poll
attempts and short (10-30 ms) real deadlines; there is no fake clock.

Receive buffers are capped at 16 MiB (`min(max_len, 16777216)` bytes), matching
`std.os.recv`. A receive op allocates one buffer of that size at submission and
shrinks it to the bytes received on success; the buffer is freed on timeout,
cancel, error, slot reuse (after a completed recv for which `op_data` was not
needed) or `loop_free`. Completed receive buffers stay readable through
`op_data` until the op slot is recycled, so retained memory is bounded by peak
concurrent op slots plus the fixed completion queue.

## 6. Limits and non-goals

- Linux epoll backend and single-threaded loop ownership only; no cross-thread
  submission or completion.
- No multiple in-flight operations on the same fd, no operation queue per fd,
  no scatter/gather or streaming send handles, and no automatic retry of
  multiple recv calls (one readiness handles one `recv_into`).
- No connect-with-timeout socket option, no `getsockname`/`getpeername` op,
  no shutdown/close operations on the op model, no UDP integration yet.
- No callback layer; callers drive `anio.poll` and inspect completions.
- Socket error values are raw errno values and are not anio-stable codes; only
  `err_timeout() == 110` is anio-stable. Deadline expiry always reports `110`
  regardless of errno names on the platform.

## 7. Verification

```sh
ANLANG_ROOT=/home/zwy/AnLangCode make op-tcp-test
```

`tests/anio_op_tcp_smoke.py` generates and runs an AnLang program in
interpreter and native modes (plus AddressSanitizer when `libasan` is
available), all with bounded poll attempts. Coverage: loopback listener with
`submit_accept`/`submit_connect` and readiness/ready_events observation;
`submit_send`/`submit_recv` payload, token, kind, result/error, ordering and
`op_data`; empty send/receive immediate completion; deadline timeout with
`err_timeout()` and duplicate finish/cancel rejection; deterministic cancel of a
pending receive with fd reuse afterwards; stale/slot-recycled, forged, negative
and cross-loop id rejection; completion queue index bounds and clear; and a
bounded total runtime per case.
