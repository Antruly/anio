# API overview

Normative stable surface and versioning rules: [STABLE_API.md](STABLE_API.md).
Operation-model design (states, ids, deadlines, completions, bounds):
[OP_MODEL.md](OP_MODEL.md); async file operations on that model are described in
its file-operation section and implemented in `src/anio_file.anl`
(module `anio.file`). TCP operation helpers on the op model:
[OP_TCP.md](OP_TCP.md).

Authoritative AnLang module: `src/anio.anl` (module `anio`). It imports the
syscall wrappers from `std.os` (AnLangCode). API is polling/event-iteration
based until AnLang gains first-class closures.

## Types and conventions

- Loop handle: `i64` returned by `loop_new()` (0 invalid). `loop_backend(loop)`
  reports `1` for Linux epoll, `2` for Windows IOCP and `0` for invalid/freed
  loops.
- Timer id: positive `i64`.
- Operation id (`op_id`): positive `i64` from `op_begin`, monotonic per loop
  and never reused for the loop lifetime. Operation states: 0 free/unknown,
  1 pending, 2 completed, 3 cancelled. Tokens are any `u64` at the op layer
  (including 0); kinds are any `u32`.
- Completion index: `u64` in `[0, completion_count(loop))`; out-of-range
  indexes return 0.
- Deadline timeout error code: `err_timeout()` = `110`.
- Event mask: `u32` bits — 1 read, 2 write, 4 error/hangup, 8 timer.
- Reserved token 0 is used internally by the wakeup path (eventfd on epoll,
  `PostQueuedCompletionStatus` key 0 on IOCP) and is never returned in ready
  events; `add_fd` rejects it. The op layer allows token 0.
- Ready entry metadata: `ready_result`/`ready_error`/`ready_op`/`ready_data`
  expose completion result, mapped error, bound op id and received bytes for
  IOCP completions; they are `0`/empty for timers and epoll readiness entries.

## Functions

| Function | Description |
| --- | --- |
| `loop_new() -> i64` | Create a loop (epoll + wakeup eventfd on Linux, IOCP completion port on Windows; heap/op/ready buffers). 0 on failure. |
| `loop_free(loop i64) -> unit` | Release backend resources and loop-owned buffers. Safe on 0/freed loop (marks state as tombstone). |
| `loop_wake(loop i64) -> unit` | Wake a blocked `poll` without stopping the loop (eventfd signal / IOCP `PostQueuedCompletionStatus` key 0). |
| `loop_stop(loop i64) -> unit` | Set stop flag and wake a blocked `poll` via `loop_wake`. |
| `loop_stopped(loop i64) -> bool` | Query stop flag. |
| `loop_backend(loop i64) -> u32` | Backend id: 1 epoll (Linux), 2 IOCP (Windows), 0 invalid/freed. |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | Schedule timer; `repeat_ms == 0` is one-shot. Returns id, 0 on failure/stopped. |
| `timer_stop(loop i64, id i64) -> bool` | Cancel a pending timer. |
| `timer_count(loop i64) -> i64` | Pending timer count. |
| `poll(loop i64, timeout_ms i64) -> i64` | One loop iteration. `timeout_ms` < 0 waits for I/O/wakeup, 0 non-blocking, > 0 max wait; the wait is shortened to the earliest timer or pending operation deadline. Fires due timers, expires due operations (up to 64 per poll, deterministic order), collects I/O readiness, and dispatches ready entries to pending event-driven ops (kind `anio.op_tcp` helpers) before returning. Returns ready-event count or -1 on syscall error. |
| `ready_count(loop i64) -> i64` | Events stored by the last poll. |
| `ready_token(loop i64, index u64) -> u64` | Event token (timer id for timers, user token for I/O); 0 out of range. |
| `ready_events(loop i64, index u64) -> u32` | Event mask; 0 out of range. |
| `ready_result(loop i64, index u64) -> i64` | Completion result (bytes for send/recv, new fd for accept, 0 otherwise); 0 out of range. |
| `ready_error(loop i64, index u64) -> i64` | Completion error (mapped AnLang errno, 0 success); 0 out of range. |
| `ready_op(loop i64, index u64) -> i64` | Operation id bound to an IOCP completion ready entry; 0 for timers/epoll/out of range. |
| `ready_data(loop i64, index u64) -> string` | Received bytes for an IOCP recv ready entry (copy valid until next poll); empty otherwise. |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | Register `fd` with mask `events` (1 read, 2 write) and nonzero `token`. Epoll registers readiness; IOCP associates the fd with completion key = fd and stores the token/interest. Rejects invalid loops, negative fds, zero token, zero mask and duplicate IOCP registration. |
| `event_read() -> u32` | 1 |
| `event_write() -> u32` | 2 |
| `event_error() -> u32` | 4 |
| `event_timer() -> u32` | 8 |
| `remove_fd(loop i64, fd i64) -> bool` | Unregister `fd` from the loop. On IOCP, also cancels a pending submission on that fd (leaving the kernel handle associated but inert). False on invalid loop/fd, unknown registration or backend error. |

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
`close`. All functions have effects `io alloc`.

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
| `submit_write(loop, pool, fd i64, data string, token u64, deadline_ms) -> i64` | Async write of all copied `data` to `fd`. Completion result = bytes written (data length) or `-1`, error `0` or errno (`EBADF` for bad fd, `EFBIG` above 64 MiB). |
| `submit_close(loop, pool, fd i64, token u64, deadline_ms) -> i64` | Async close of `fd`. Completion result = `0` or `-1`, error `0` or errno (`EBADF`). |
| `submit_read_file(loop, pool, path string, token u64, deadline_ms) -> i64` | Async whole-file read (chunked 1 MiB, binary-safe, at most `max_bytes()` = 64 MiB). Completion result = owned `bytes` handle (`>0`; read length via `bytes.len`, free with `bytes.free` after inspection) or `-1`, error `0` or errno (`ENOENT`/`EACCES`/`EISDIR`/`EFBIG`/...). |
| `submit_write_file(loop, pool, path string, data string, token u64, deadline_ms) -> i64` | Async create/truncate write of all `data` to `path` (at most 64 MiB). Completion result = bytes written or `-1`, error `0` or errno. |
| `submit_append_file(loop, pool, path string, data string, token u64, deadline_ms) -> i64` | Async create/append write of all `data` to `path` (at most 64 MiB). Completion result = bytes written or `-1`, error `0` or errno. |
| `submit_append(...)` | Alias of `submit_append_file`. |
| `cancel(loop, pool, op i64) -> bool` | Cancel a pending file op: `op_cancel(loop, op)` (no completion appended) and remove/discard the pool job (queued payload freed, running job result discarded on finish, finished job result freed). `true` if the op was pending; `false` otherwise. Direct `anio.op_cancel` is also honored: harvest discards and frees the late worker result. |
| `harvest(loop, pool) -> u64` | Move finished worker jobs into the loop completion queue (`op_finish`) and return the number delivered. Cancelled/timed-out results are freed and dropped; a full 4096-record completion queue defers delivery to the next harvest. |
| `poll(loop, pool, timeout_ms i64) -> i64` | Run `anio.poll(loop, timeout_ms)` then harvest finished file jobs; returns the `anio.poll` ready-event count (`-1` on syscall error). Deadline expiry and op ids/tokens are handled by the underlying loop poll. |
| `op_data(loop, op i64) -> string` | Copy of the result bytes of a completed `submit_read_file` op (owned string); empty for other/pending/error/cancelled/unknown ops. Does not free the result handle; free the `op_result` handle with `bytes.free` once. |
| `max_bytes() -> u64` | Maximum bytes for one whole-file read/write/append operation (`67108864`, 64 MiB). |
| `kind_open/kind_read/kind_write/kind_append/kind_close/kind_read_file/kind_write_file() -> u32` | Operation kind constants `8193..8199`. |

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
threads. The module does not implement stat/rename/unlink/mkdir yet.

## Module `anio.udp` (source `src/anio_udp.anl`)

Raw non-blocking IPv4 UDP datagram helpers for connected sockets. Sockets are
plain `i64` file descriptors returned to the caller; no fds are embedded in
handles. The caller owns each fd, registers it with the loop via `add_fd`, and
closes it with `close`. All functions have effects `io alloc`.

| Function | Description |
| --- | --- |
| `socket_v4() -> i64` | Create a non-blocking IPv4 UDP datagram socket. Returns fd or -1. |
| `bind_v4(fd i64, ip string, port u32) -> bool` | Bind UDP socket `fd` to the IPv4 address and port. True on success. |
| `local_port(fd i64) -> i64` | Local IPv4 port in host byte order, or -1 on error. |
| `connect_peer(fd i64, ip string, port u32) -> bool` | Connect UDP socket `fd` to a peer IPv4 address and port. True when `connect` returns 0. |
| `send(fd i64, data string) -> i64` | Send all bytes on a connected datagram socket with `MSG_NOSIGNAL`. Returns bytes sent or -1. |
| `recv(fd i64, max_len u64) -> string` | Single datagram receive up to `max_len` bytes. Returns empty string on `EAGAIN`, error, or a zero-length datagram (errno preserved; check `last_errno()`). |
| `last_errno() -> i64` | Current thread errno value after a socket helper call. |
| `set_reuseaddr(fd i64) -> bool` | Set `SO_REUSEADDR` on the socket fd. |
| `close(fd i64) -> unit` | Close the socket fd. |
| `listen_new_v4(ip string, port u32) -> i64` | Create and bind an IPv4 UDP socket. Returns fd, or -1 after closing on failure. `port 0` picks an ephemeral port. |

Limitation: this module currently covers connected datagram sockets only
(bind local, `connect_peer`, then non-blocking `send`/`recv` driven by the
loop). Unconnected `sendto`/`recvfrom` with per-datagram destination and source
address reporting remains a Phase 1 follow-up and requires new `std.os`
primitives.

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

## `std.os` primitives used (AnLangCode)

`epoll_create`, `epoll_add`, `epoll_mod`, `epoll_del`, `epoll_wait`,
`epoll_event_token`, `epoll_event_events`, `eventfd_create`, `eventfd_signal`,
`eventfd_drain`, `fd_close`, `fd_set_nonblock`, `errno`, plus constants
`read_event`/`write_event`/`error_event`. TCP helpers also use
`socket_stream`, `set_reuseaddr`, `bind_v4`, `listen`, `accept`,
`local_port`, `connect_v4`, `socket_error`, `send`, `recv`, `send_from`,
`recv_into`, `shutdown`. `recv_into`/`send_from`/`accept`/`socket_error` are
used by `anio`'s event-driven op dispatch for `anio.op_tcp`. `anio.file` uses
`file_open_read`, `file_open_write`, `file_open_append`, `read_into`,
`write_from`, `fd_close`, `errno`, plus AnLangCode `std.thread`
(`spawn_io_alloc`/`join`), `std.sync` (`mutex_*`, `atomic_*`) and
`std.time.sleep_ms`.
UDP helpers use `socket_dgram`, `set_reuseaddr`, `bind_v4`, `local_port`,
`connect_v4`, `send`, `recv`, `errno`, and `fd_close`. Pipe helpers use
`pipe`, `pipe_write`, `read`, `write`, `errno`, `fd_close`,
`fd_set_nonblock`, and `fd_set_cloexec` (the last two wrap `fcntl`).
Windows IOCP uses `iocp_create`, `iocp_associate`, `iocp_wait`,
`iocp_event_key/bytes/status/token`, `iocp_post`, `iocp_cancel`, `iocp_close`,
`iocp_overlapped_recv/send/accept/connect`, `iocp_event_fd` and
`iocp_recv_data` (the post/cancel builtins are exported by AnLangCode main).
They validate fds/handles and preserve errno; epoll ready events are
thread-local in the runtime. See [IOCP.md](IOCP.md).

## Planned Phase 1 surface

- TCP shutdown/close and higher-level handles on top of the `anio.op_tcp`
  helpers (connect/accept/recv/send with op ids and deadlines are implemented).
- UDP unconnected `sendto`/`recvfrom` with source addresses (connected UDP is
  in `anio.udp`), Unix sockets, remaining async filesystem operations
  (`stat`/`rename`/`unlink`/`mkdir`; async open/read/write/append/close and
  whole-file helpers are in `anio.file`), DNS.
- Higher-level callback API once AnLang has first-class function values; the
  standard library coroutine scheduler wraps the polling API in the meantime.
