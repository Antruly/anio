# anio stable API

Status: **stable, pre-1.0** — API version **0.1** plus the additive,
unreleased operation-model, TCP-operation, Windows IOCP and async-file
surface — baseline snapshot `ecb4328` — 2026-12-22.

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
helpers, the `anio.file` worker-pool module and the Windows IOCP backend slice
are tracked under `Unreleased` in [CHANGELOG.md](../CHANGELOG.md). The snapshot vendored into
AnLangCode is `ecb4328` (`; vendored from Antruly/anio @ ecb4328` in
`anlang/lib/vendor/anio/anio.anl`); the operation-model and `anio.op_tcp`
exports below are additive on top of that snapshot and should be included in
the next vendored snapshot. This document describes the exported surface
currently in `src/anio.anl`, `src/anio_tcp.anl`, `src/anio_op_tcp.anl` and
`src/anio_file.anl`, not planned additions.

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

- `anio` — source `src/anio.anl`; imports `std/os.anl`, `std/errno.anl` and
  `std/time.anl`.
- `anio.tcp` — source `src/anio_tcp.anl`; imports `std/os.anl` and
  `std/errno.anl`.
- `anio.op_tcp` — source `src/anio_op_tcp.anl`; imports `anio.anl`,
  `anio_tcp.anl` and `std/errno.anl`.
- `anio.file` — source `src/anio_file.anl`; imports `anio.anl`,
  `std/os.anl`, `std/errno.anl`, `std/sync.anl`, `std/thread.anl` and
  `std/time.anl` (all AnLang).

Handle and value conventions:

- **Loop handle**: `i64` returned by `loop_new()`. `0` (and any `<= 0`) is
  invalid. The handle is an AnLang `bytes` handle pointing at an internal
  256-byte state header; callers treat it as opaque. The field layout in
  `src/anio.anl` and [ARCHITECTURE.md](ARCHITECTURE.md) is informational and
  not part of this contract. `loop_backend(loop)` returns `1` for epoll
  (Linux), `2` for IOCP (Windows) and `0` for invalid/freed loops.
- **Timer id**: positive `i64`, allocated per loop starting at 1; `0` means
  failure and is never a valid id. Ids are not reused while a timer is pending
  and remain unique until the loop is freed (the counter skips 0 on wraparound).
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
  `anio.file` reserves kinds `8193..8199` (`open`, `read`, `write`, `append`,
  `close`, `read_file`, `write_file`) and uses plain ops (`aux3 == 0`).
- **File pool handle**: positive `i64` returned by `anio.file.pool_new`, backed
  by a `sync.atomic` pointer to a `bytes`-backed pool state (mutex-protected
  job table, queue ring and worker slots; layout internal). `<= 0`, stale and
  forged handles are rejected with failure sentinels. A pool is bound to one
  loop; submitting/harvesting with a different loop is rejected (`-1` / `0`).
  Bounds: `max_workers` 1..16 (default 2), `queue_cap` 1..1024 (default 64),
  job table capacity `queue_cap + max_workers`; whole-file operations are
  capped at `anio.file.max_bytes()` = 64 MiB.
- **File operation results**: successful `submit_open` result is the fd (>0);
  `submit_read` is bytes read (>=0, 0 EOF); `submit_write` and path
  `submit_write_file`/`submit_append_file` are bytes written; `submit_close` is
  `0`; `submit_read_file` is an owned `bytes` handle (>0, read length via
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
  timer. `event_read()`/`event_write()`/`event_error()`/`event_timer()` return
  these constants.
- **Reserved token `0`**: internal wakeup token (eventfd on epoll,
  `PostQueuedCompletionStatus` key 0 on IOCP). It is never returned in a ready
  entry, and `add_fd` rejects it.
- **fd ownership (`anio.tcp`)**: sockets are plain `i64` file descriptors
  returned to the caller with no fd embedded in any loop handle. The caller
  owns each fd, registers it with `add_fd`/`remove_fd`, and closes it with
  `close(fd)`. `loop_free` closes only loop-owned backend handles (epoll fd
  and wakeup eventfd on Linux; IOCP completion port on Windows), never
  caller-owned fds.
- **Effects**: every loop/timer/op/completion/poll/ready/event-registration/
  backend/submission function, every `anio.tcp` function and every
  `anio.op_tcp` submit/data function is declared `(effects io alloc)`, except
  the pure constant accessors `event_read`, `event_write`, `event_error`,
  `event_timer`, `err_timeout` and `kind_connect`/`kind_accept`/`kind_recv`/
  `kind_send`, which are `(effects)`.

## 3. Stable function surface

Exported count in the current source (baseline snapshot `ecb4328` plus the
unreleased op model, TCP-op helpers, IOCP slice and async file module): **46**
functions in module `anio` (plus **60** private helpers), **10** functions in
module `anio.tcp`, **9** functions in module `anio.op_tcp` (plus **6** private
helpers) and **28** functions in module `anio.file` (plus **47** private
helpers). Every row below is `stable`.

### Module `anio` (`src/anio.anl`)

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `loop_new() -> i64` | `io alloc` | Create a loop (epoll fd + wakeup eventfd + timer heap/op/ready buffers on Linux; IOCP completion port with registration/pending/receive buffers on Windows). Selects epoll first and IOCP only when `epoll_create` reports `ENOSYS`. Returns loop handle, or `0` on failure after closing partial resources. | stable |
| `loop_free(loop i64) -> unit` | `io alloc` | Cancel/drain pending IOCP requests where applicable, close backend resources, free heap/ready/op-table/completion (and IOCP) buffers, and write a tombstone into the 256-byte state header (header stays allocated). No-op on `0`, negative or already-freed loops. | stable |
| `loop_wake(loop i64) -> unit` | `io alloc` | Wake a blocked `poll` without stopping: eventfd signal +1 on epoll; `PostQueuedCompletionStatus(port, 0, 0, NULL)` key 0 on IOCP. No-op on invalid/freed loops. | stable (additive) |
| `loop_stop(loop i64) -> unit` | `io alloc` | Set the stop flag and call `loop_wake` so a blocked `poll` returns promptly. No-op on invalid/freed loops. | stable |
| `loop_stopped(loop i64) -> bool` | `io alloc` | True when the stop flag is set; `false` for invalid/freed loops. | stable |
| `loop_backend(loop i64) -> u32` | `io alloc` | Backend id: `1` epoll, `2` IOCP, `0` invalid/freed. | stable (additive) |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | `io alloc` | Schedule a timer due after `delay_ms` monotonic milliseconds; `repeat_ms == 0` is one-shot, `> 0` repeats every `repeat_ms` after each firing. Returns positive timer id, or `0` on invalid/freed loop, stopped loop, or heap growth failure. | stable |
| `timer_stop(loop i64, id i64) -> bool` | `io alloc` | Remove a pending timer from the heap. `true` when removed; `false` for invalid/freed loop, non-positive id, unknown id, or a timer already fired/removed. | stable |
| `timer_count(loop i64) -> i64` | `io alloc` | Number of timers currently pending in the heap; `0` for invalid/freed loops. | stable |
| `poll(loop i64, timeout_ms i64) -> i64` | `io alloc` | Run one loop iteration: wait up to `timeout_ms` (bounded by the earliest timer or pending operation deadline), fire due timers, expire up to 64 due operations in deterministic `(deadline_ns, op_id)` order, collect I/O readiness (epoll readiness or IOCP completions; posted wake packets/token 0 are dropped), drain the wakeup eventfd, then dispatch ready I/O entries to pending event-driven action ops (op token = epoll token) including `anio.op_tcp` connect/accept/recv/send, leaving the ready entries visible. Returns ready-event count (`>= 0`), `-1` on syscall wait error, and `0` on invalid/freed or stopped loops (clearing ready state). | stable |
| `ready_count(loop i64) -> i64` | `io alloc` | Number of ready entries stored by the last `poll`; `0` for invalid/freed loops. | stable |
| `ready_token(loop i64, index u64) -> u64` | `io alloc` | Token for ready entry `index` (timer id for timer events, user token for I/O); `0` for invalid/freed loop or out-of-range index. | stable |
| `ready_events(loop i64, index u64) -> u32` | `io alloc` | Event mask for ready entry `index` (1/2/4/8 bits); `0` for invalid/freed loop or out-of-range index. | stable |
| `ready_result(loop i64, index u64) -> i64` | `io alloc` | Completion result for ready entry `index` (bytes for IOCP send/recv, new fd for accept, 0 otherwise); `0` out of range/invalid. | stable (additive) |
| `ready_error(loop i64, index u64) -> i64` | `io alloc` | Completion error (mapped AnLang errno, 0 success) for ready entry `index`; `0` out of range/invalid. | stable (additive) |
| `ready_op(loop i64, index u64) -> i64` | `io alloc` | Operation id bound to an IOCP completion ready entry; `0` for timer/epoll/out of range/invalid. | stable (additive) |
| `ready_data(loop i64, index u64) -> string` | `io alloc` | Received bytes copy for an IOCP recv ready entry, valid until the next `poll` (or retained while deferred state-3 completions exist); empty for other entries/out of range/invalid. | stable (additive) |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | `io alloc` | Register raw `fd` with mask `events` (use 1 read / 2 write) and nonzero `token`. Epoll installs readiness; IOCP associates the fd with completion key = fd and records token/interest. Rejects invalid/freed loop, `fd < 0`, `token == 0` (reserved wakeup token), `events == 0` and duplicate IOCP registration with `false`; epoll/IOCP associate errors return `false` with errno preserved. | stable |
| `remove_fd(loop i64, fd i64) -> bool` | `io alloc` | Unregister `fd` from the loop. On IOCP, cancels a pending submission on that fd (stale completion drained later; the kernel handle remains associated but inert). `false` on invalid/freed loop, `fd < 0`, unknown IOCP registration or backend error. | stable |
| `submit_recv(loop i64, fd i64, max_len u64, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: begin kind-1 op and submit `WSARecv` (max_len 1..16 MiB) on a read-registered fd with no other live pending submission; returns op id or `-1` (validation/submission failure rolls back pending state, errno preserved). Returns `-1` on epoll. | stable (additive) |
| `submit_send(loop i64, fd i64, data string, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: begin kind-2 op and submit `WSASend` of non-empty data (copied by runtime) on a write-registered fd without another live submission; result is bytes transferred. Returns op id or `-1`; `-1` on epoll. | stable (additive) |
| `submit_accept(loop i64, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: begin kind-3 op and submit `AcceptEx` on a read-registered listening fd; success result is the new AnLang fd (caller registers it with `add_fd` to continue). Returns op id or `-1`; `-1` on epoll. | stable (additive) |
| `submit_connect(loop i64, fd i64, ip string, port u32, token u64, deadline_ms i64) -> i64` | `io alloc` | IOCP: begin kind-4 op and submit `ConnectEx` from a caller-bound write-registered fd to dotted-quad IPv4 `ip:port`; success result 0, failure emits `event_error`. Returns op id or `-1`; `-1` on epoll. | stable (additive) |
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
| `submit_write(loop, pool, fd i64, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit write of copied `data` to `fd`; completion `result = bytes written, error 0` or `result -1, error errno`; data above 64 MiB completes with `EFBIG`. | stable (additive) |
| `submit_close(loop, pool, fd i64, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit close of `fd`; completion `result 0, error 0` or `result -1, error errno` (`EBADF`). | stable (additive) |
| `submit_read_file(loop, pool, path string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit whole-file read (1 MiB chunks, binary-safe, max `max_bytes()`). Completion `result = owned bytes handle (>0), error 0` (read length via `bytes.len`; free the handle with `bytes.free` after inspection) or `result -1, error errno` (`ENOENT`/`EACCES`/`EISDIR`/`EFBIG`/`EINVAL`/`ENAMETOOLONG`). | stable (additive) |
| `submit_write_file(loop, pool, path string, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit create/truncate write of all `data` (max `max_bytes()`); completion `result = bytes written, error 0` or `result -1, error errno`. | stable (additive) |
| `submit_append_file(loop, pool, path string, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Submit create/append write of all `data` (max `max_bytes()`); completion `result = bytes written, error 0` or `result -1, error errno`. | stable (additive) |
| `submit_append(loop, pool, path string, data string, token u64, deadline_ms i64) -> i64` | `io alloc task` | Alias of `submit_append_file`. | stable (additive) |
| `cancel(loop, pool, op i64) -> bool` | `io alloc task` | Cancel pending file op: `op_cancel(loop, op)` (no completion) and remove/free queued job or mark running job to discard its result; `true` if the loop op was pending, `false` otherwise. Direct `anio.op_cancel` is also honored at harvest (late result discarded and freed). | stable (additive) |
| `harvest(loop, pool i64) -> u64` | `io alloc task` | Drain finished worker jobs into the loop completion queue (`op_finish`) and return delivered count. Cancelled/timed-out/stale results are freed and dropped; a full 4096-record completion queue defers delivery to a later harvest. `0` for invalid pool/loop mismatch. | stable (additive) |
| `poll(loop, pool i64, timeout_ms i64) -> i64` | `io alloc task` | Run `anio.poll(loop, timeout_ms)` and then harvest finished file jobs; returns the `anio.poll` ready-event count (`-1` on syscall error). Deadline expiry uses the loop's normal `err_timeout()` completion. | stable (additive) |
| `op_data(loop i64, op i64) -> string` | `io alloc` | Copy of the result bytes for a completed `submit_read_file` op; empty for pending/error/other/unknown ops. Does not free the result handle. | stable (additive) |
| `max_bytes() -> u64` | `(effects)` | Whole-file operation byte cap `67108864` (64 MiB). | stable (additive) |
| `kind_open() -> u32` | `(effects)` | Kind `8193`. | stable (additive) |
| `kind_read() -> u32` | `(effects)` | Kind `8194`. | stable (additive) |
| `kind_write() -> u32` | `(effects)` | Kind `8195`. | stable (additive) |
| `kind_append() -> u32` | `(effects)` | Kind `8196`. | stable (additive) |
| `kind_close() -> u32` | `(effects)` | Kind `8197`. | stable (additive) |
| `kind_read_file() -> u32` | `(effects)` | Kind `8198`. | stable (additive) |
| `kind_write_file() -> u32` | `(effects)` | Kind `8199`. | stable (additive) |

## 4. Error model

- **Return-code sentinels are the primary error channel.** Constructors
  (`loop_new`, `timer_start`, `socket_v4`, `listen_v4`, `local_port`, `accept`)
  return `0` (loop/timer) or `-1` (sockets) on failure. `poll` returns `-1`
  only on a syscall error and `0` on a stopped/invalid loop. Predicates
  (`add_fd`, `remove_fd`, `timer_stop`, `shutdown_write`, `connect_start`)
  return `false` on failure. `recv` returns an empty string on EOF, `EAGAIN`
  or error.
- **Validation failures in the loop module do not report errno.** Invalid,
  negative or tombstoned loop handles, zero token, zero mask, negative fd and
  unknown timer ids are rejected with the sentinel above without a new syscall.
  `add_fd`/`remove_fd` and `poll` pass through the underlying epoll error state;
  callers that need the errno value must query it immediately.
- **Completion error codes are explicit values.** `err_timeout()` returns
  `110` (`ANIO_ERR_TIMEOUT`); `poll` deadline expiry appends a completion with
  `result == 0`, `error == 110`, and marks the op completed with the same
  values. `op_finish` stores arbitrary caller `result`/`err` values unchanged.
  These codes are not platform errno pass-throughs. `anio.op_tcp` uses these
  stable values for deadlines and reports socket failures as `result -1` (send:
  bytes sent so far) with `error == errno`; `error == 0` on success.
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
  deadline order (binary min-heap); timers with equal deadlines have unspecified
  relative order. Timer entries precede I/O entries in the ready list. I/O
  entries are in `epoll_wait` return order, which provides no ordering
  guarantee. Callers must not rely on ordering between I/O events or between
  an I/O event and a timer in the same batch beyond timers-before-I/O.
- **One-shot vs repeating timers.** `timer_start(loop, delay_ms, 0)` schedules
  a single firing and removes the timer. `repeat_ms > 0` reschedules the same
  id at `now + repeat_ms` after each firing (saturating arithmetic on
  conversion to nanoseconds), firing at most once per `poll`; `timer_count`
  stays at 1 while a repeating timer is armed. Timer events carry
  `events == 8` and `token == id`.
- **`timer_stop`.** Cancels a pending timer by removing it from the heap; no
  event is produced. It returns `false` for unknown, non-positive, already
  fired/removed ids and invalid/freed loops. A repeating timer may be stopped
  between polls; stopping after a timer fired returns `false`.
- **`loop_wake` / `loop_stop` wakeup.** `loop_wake` signals the wakeup eventfd
  (epoll) or posts `PostQueuedCompletionStatus(port, 0, 0, NULL)` (IOCP key 0,
  token 0) without stopping the loop; a blocked `poll` wakes and returns `0`
  (after processing due timers/ops) and the wake packet is never reported.
  `loop_stop` sets the stop flag and calls `loop_wake`; a blocked `poll` wakes
  and returns `0`, with ready state cleared. Subsequent
  `poll` calls on a stopped but valid loop also return `0` immediately without
  firing timers, expiring operations or draining I/O events; `timer_start`
  returns `0` and `op_begin` returns `-1` on a stopped loop. `loop_free` remains valid and releases the loop and its pending timers.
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
  retained loop header handle. Ids are strictly monotonic within a loop; a
  32-bit tag collision between distinct loops is theoretically possible but
  negligible. Passing an id from one loop to another (including a freed loop)
  is rejected without touching memory.
- **Deadline expiry.** `poll` expires pending ops whose nonzero deadline is
  `<=` the monotonic time read after `epoll_wait`, up to 64 per poll, in
  `(deadline_ns, op_id)` order. Expiry appends a completion (`result 0`,
  `error err_timeout()`) and decrements the pending count. `poll` computes its
  wait from the earliest timer or pending op deadline; `timeout_ms == 0` stays
  non-blocking while still expiring already-due ops. If the completion queue is
  full, expiry pauses and the op remains pending until completions are cleared
  and `poll` runs again. Operation deadlines do not emit ready events and do
  not change the `poll` return value.
- **TCP operation semantics.** `submit_*` registers the caller-owned fd with
  `add_fd` using the op id as epoll token (user token stays in the op record)
  and attaches action metadata through `op_aux`/`op_set_aux`. One pending op
  per fd. `poll` expires due deadlines before dispatching ready I/O; ready
  entries remain visible in ready list with `ready_token == op_id`. Completion
  or cancel unregisters the fd (never closes it); accept result is an
  unregistered caller-owned fd. Cancel appends no completion; deadline expiry
  reports `result 0, error err_timeout()`. Second finish and cancel after
  terminal state fail deterministically. If the completion queue is full when
  a ready op could complete, poll leaves it pending with its fd registered; an
  inline-completing submit that cannot enqueue cancels the op and returns `-1`.
  Send buffers are copied at submission; partial writes stay pending; recv
  buffers are capped at 16 MiB and freed on timeout/cancel/error/slot
  reuse/`loop_free`.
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
- **Freed/tombstoned loops.** `loop_free` replaces the header's fd/handle
  fields with tombstones (backend and wakeup handles = `UINT64_MAX` or `0`,
  heap/ready/op/completion/IOCP handles = `0`, backend tag = `0`, stopped = `1`,
  counts = `0`) before closing and freeing resources, while keeping the
  256-byte header allocated. Every subsequent
  operation on that handle is rejected with its failure sentinel (`0`, `-1`,
  `false`, empty ready entry, or no-op for `loop_free`/`loop_stop`); no
  use-after-free occurs. The same rules apply to handle `0` and negative
  values.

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
  functions, `std.os` call details and the 256-byte loop header layout are
  implementation details and may change in any release.

## 7. What `std.anio` may rely on

Guarantees the thin adapter may depend on:

- Module ids `anio`, `anio.tcp` and `anio.op_tcp`, and for every exported
  function the exact name, parameter types, return type and effect set in §3.
- TCP operation helpers: `anio.op_tcp` submit/kind/data functions with stable
  op ids, completion result/error conventions, `op_data` snapshot copy,
  cancellation/deadline cleanup of epoll registration and owned buffers, and
  `poll` dispatching ready events to pending action ops without changing the
  ready-event count.
- Stable loop-handle validity rules (`0` and tombstones rejected), positive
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
- `loop_wake` and `loop_stop` wake a blocked `poll` (eventfd on epoll,
  `PostQueuedCompletionStatus` key 0 on IOCP) and cause `poll` to return
  promptly; `loop_backend` reports `1`/`2`.
- No hidden fd leaks in the loop: `loop_new` closes partial fds/buffers on
  failure; `loop_free` closes loop-owned epoll/wakeup fds (or IOCP port),
  cancels/drains pending IOCP requests best-effort, and frees heap, ready,
  op-table, completion and IOCP buffers; `listen_v4` closes its fd on failure;
  `loop_free` never closes caller-owned fds.
- No hidden allocation on the epoll `poll` hot path once timers fit the
  existing heap capacity; allocation happens in `loop_new`, when `timer_start`
  grows the timer heap, and when `op_begin` grows the op table. IOCP `poll`
  only grows the loop receive-data buffer when a completed recv payload is
  appended; deferral/ready buffers are preallocated.
- Single-threaded loop ownership: loop-mutating functions are loop-thread only;
  errno via `last_errno()` is thread-local. `std.anio` must not mutate a loop
  from another thread (`loop_stop`'s wakeup signal is the only intended
  cross-thread wakeup path, and general cross-thread safety is not yet
  guaranteed at this snapshot).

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
- No op-model integration for UDP, pipes, Unix sockets, DNS or TLS hooks, and
  no remaining async filesystem helpers (`stat`/`rename`/`unlink`/`mkdir`);
  async file open/read/write/append/close and whole-file helpers live in
  `anio.file` on a `std.thread` worker pool. Only the Linux epoll and Windows IOCP (socket
  overlapped subset, interpreter-verified) backends exist today; `anio.file`
  uses the portable worker-pool path on both rather than native overlapped file
  I/O.
- IOCP limits in this slice: one in-flight submission per fd, 64
  registrations/64 pending slots, 256 runtime requests, copied string
  recv/send buffers, no overlapped file/UDP wrappers, no per-request cancel,
  no Windows native codegen build; see [IOCP.md](IOCP.md).
- No cross-thread loop mutation or thread-safe submission queue; cross-thread
  wakeup is limited to `loop_wake`/`loop_stop` (eventfd or IOCP post key 0).
- No fd embedded in loop handles or timer ids; TCP fds stay caller-owned.
- No ordering guarantee among I/O events, or between timers with equal
  deadlines.
- No injectable clock or deterministic timer-advance hook for tests yet;
  timers read `std.time.monotonic_ns` directly.
- No guarantee that events beyond the per-poll caps (64 timer firings,
  128 total ready entries, bounded `epoll_wait` batch) are retained across
  polls.

## 8. Conformance and verification

The stable surface is checked by the repository tests:

```sh
cd /home/zwy/dev/anio
ANLANG_ROOT=/home/zwy/AnLangCode make test      # tests/anio_timer_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make tcp-test  # tests/anio_tcp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make op-test       # tests/anio_op_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make op-tcp-test   # tests/anio_op_tcp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make udp-test      # tests/anio_udp_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make pipe-test     # tests/anio_pipe_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make file-test     # tests/anio_file_smoke.py
ANLANG_ROOT=/home/zwy/AnLangCode make iocp-test     # tests/anio_iocp_smoke.py
```

`make test` builds and runs an interpreter and native AnLang program covering
one-shot timers, repeating timers, cancellation, ordering, timeout, stop-before
fire, loop free/tombstone behavior and event constants. `make tcp-test` covers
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
`make iocp-test` exercises the backend/API surface on Linux (epoll compatibility, `loop_wake`,
ready metadata, submit-helper fallbacks) in interpreter and native modes; the
same generated program is run on the Windows 10 VM through
`tests/anio_iocp_smoke.py --vm`, covering IOCP completion-port setup,
`loop_wake`/`loop_stop` wakeup, timers, `add_fd`/`remove_fd`, `submit_*`
validation/rollback, overlapped accept/connect/send/recv, `ready_data`,
deadline expiry, cancellation and completion records. Raw guest output is
recorded in [evidence/iocp_win10.txt](evidence/iocp_win10.txt). All targets
default `ANLANG_ROOT` to `$(HOME)/AnLangCode`.

The Windows IOCP slice uses the `std.os` builtins `iocp_post` / `iocp_cancel`
exported by AnLangCode main (`9f9e3f0`); on non-Windows these compile to
ENOSYS stubs and are covered by AnLangCode's `tests/iocp_stub_smoke.py`.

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
5. `make test`, `make tcp-test`, `make op-test`, `make op-tcp-test` and
   `make file-test` green here, and the AnLangCode adapter conformance test
   green after vendoring; both changelogs updated.

## 9. References

- [API.md](API.md) — concise function tables for `anio`, `anio.tcp` and
  `anio.file`.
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
  timer heap and ready buffer layout.
- [ANLANG.md](ANLANG.md) — AnLang-first implementation boundary and polling
  API overview.
- [CHANGELOG.md](../CHANGELOG.md) — release history and public changes.
