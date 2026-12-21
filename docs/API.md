# API overview

Normative stable surface and versioning rules: [STABLE_API.md](STABLE_API.md).
Operation-model design (states, ids, deadlines, completions, bounds):
[OP_MODEL.md](OP_MODEL.md). TCP operation helpers on the op model:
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
used by `anio`'s event-driven op dispatch for `anio.op_tcp`.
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

## Performance notes (Phase 2 engine slice)

Public functions, signatures and semantics are unchanged. Internally the engine
uses a binary min-heap of 24-byte timer records grown geometrically with
`bytes.reserve`/`bytes.set_len`, with an immediate-deadline fast path for
zero-delay timers; preallocated ready entries written inline in `poll` (IOCP
metadata cleared only when present); 96-byte op records with geometric op-table
growth; and an idle `poll` fast path that skips clock reads, wait computation
and op scans when no timers or pending operations exist. Loop validity is
checked through the `backend_tag` word. Same-machine before/after measurements
and reproducibility commands are in [BENCHMARKS.md](BENCHMARKS.md); `make
perf-test` runs the optimized-path regression smoke.

## Planned Phase 1 surface

- TCP shutdown/close and higher-level handles on top of the `anio.op_tcp`
  helpers (connect/accept/recv/send with op ids and deadlines are implemented).
- UDP unconnected `sendto`/`recvfrom` with source addresses (connected UDP is
  in `anio.udp`), Unix sockets, async filesystem operations, DNS.
- Higher-level callback API once AnLang has first-class function values; the
  standard library coroutine scheduler wraps the polling API in the meantime.
