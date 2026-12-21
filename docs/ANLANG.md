# AnLang-first implementation

`anio` is an AnLang project. The engine, event loop, timer wheel, handle table,
cancellation and scheduling live in `.anl` modules in this repository. The
standard library consumes those modules directly; C is not the implementation
language of `anio`.

The earlier C++20 prototype is archived at the `cpp-prototype` tag/branch. It
is kept only as a behavioral reference for the test suite and benchmark
matrix, and is not part of the main line.

## Boundary with the standard library

AnLang currently exposes low-level platform wrappers through `std.os` in
AnLangCode (`runtime/anl_os_runtime.c` plus the compiler op lowering). Those
wrappers are syscall-thin only:

- Linux: `epoll_create/add/mod/del/wait`, ready token/events accessors,
  `eventfd_create/signal/drain`, `fd_close`, `fd_set_nonblock`, `errno`.
- Windows: `iocp_create/associate/wait/event_*/close`, `iocp_post`
  (`PostQueuedCompletionStatus`), `iocp_cancel` (`CancelIoEx`) and
  `iocp_overlapped_recv/send/accept/connect` with `iocp_event_fd`/
  `iocp_recv_data`; loop/timer/op state, pending tables, cancellation and
  fairness policy remain here in AnLang.
- Future platform work adds `io_uring` and kqueue wrappers to `std.os`; the
  loop, timer heap, handle table, dispatch, cancellation and fairness policy
  remain here in AnLang.

The intent is to move even these wrappers behind AnLang's C FFI bindings as the
language's pointer/struct/ABI support develops, shrinking the runtime to a pure
syscall ABI layer. No loop logic is allowed in C.

## Module layout and API (Phase 1, polling style)

Because AnLang does not yet have first-class closures/function values, the
initial `anio` API is event-iteration based rather than callback based. Callers
drive the loop and consume ready events; the standard library coroutine
scheduler and higher-level wrappers build callbacks on top.

Module `anio` (source `src/anio.anl`):

| Function | Meaning |
| --- | --- |
| `loop_new() -> i64` | Create a loop (epoll + wakeup eventfd on Linux; IOCP completion port on Windows; heap/op/ready buffers). Returns 0 on failure. |
| `loop_free(loop i64) -> unit` | Close backend handles and release loop-owned buffers. |
| `loop_wake(loop i64) -> unit` | Wake a blocked `poll` without stopping (eventfd / `PostQueuedCompletionStatus` key 0). |
| `loop_stop(loop i64) -> unit` | Mark stopped and wake a blocked `poll` via `loop_wake`. |
| `loop_stopped(loop i64) -> bool` | Query stop flag. |
| `loop_backend(loop i64) -> u32` | Backend id: 1 epoll, 2 IOCP, 0 invalid/freed. |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | Schedule a timer. Returns positive timer id, 0 on failure. `repeat_ms == 0` is one-shot. |
| `timer_stop(loop i64, id i64) -> bool` | Cancel a pending timer; false if unknown/already fired. |
| `timer_count(loop i64) -> i64` | Pending timer count. |
| `poll(loop i64, timeout_ms i64) -> i64` | Run one iteration. `timeout_ms` < 0 waits for I/O or wakeup, 0 is non-blocking, >0 waits at most that long. Returns ready event count (>=0) or negative error. |
| `ready_count(loop i64) -> i64` | Number of events available from the last `poll`. |
| `ready_token(loop i64, index u64) -> u64` | Event token: timer id for timer events, user token for I/O. |
| `ready_events(loop i64, index u64) -> u32` | Bitmask: 1 read, 2 write, 4 error/hangup, 8 timer. |
| `ready_result/ready_error/ready_op/ready_data(loop, index)` | IOCP completion metadata: result, mapped error, op id and received bytes (0/empty for timers/epoll). |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | Register a raw fd with mask 1 read / 2 write and a nonzero token (epoll readiness or IOCP association with completion key = fd). |
| `remove_fd(loop i64, fd i64) -> bool` | Unregister a raw fd from the loop (on IOCP also cancels a pending submission on it). |
| `submit_recv/send/accept/connect(...) -> i64` | IOCP overlapped submission helpers returning an op id (`recv/send/accept/connect` kinds 1..4); return -1 on epoll and roll back pending state on failure. |
| `event_read/write/error/timer() -> u32` | Constants 1/2/4/8. |
| `op_begin(loop, kind u32, token u64, deadline_ms i64) -> i64` | Begin a pending operation with a stable monotonic id (per loop, never reused); `deadline_ms == 0` is no deadline. |
| `op_finish(loop, op, result i64, err i64) -> bool` | pending -> completed, append one completion record. |
| `op_cancel(loop, op) -> bool` | pending -> cancelled, no completion. |
| `op_state(loop, op) -> u32` | 0 free/unknown, 1 pending, 2 completed, 3 cancelled. |
| `op_token/op_kind/op_result/op_error(loop, op)` | Per-op accessors (`u64`/`u32`/`i64`/`i64`), 0 when unknown. |
| `op_set_aux(loop, op, a0..a3 u64) -> bool` | Store four generic extension fields on a pending op. |
| `op_aux(loop, op, idx u64) -> u64` | Read extension field `idx` (0..3). |
| `op_pending_count(loop) -> u64` | Pending operation count. |
| `completion_count(loop) -> u64` | Queued completion count (bounded queue, capacity 4096). |
| `completion_op/token/kind/result/error(loop, idx u64)` | Completion record accessors; 0 when `idx` is out of range. |
| `clear_completions(loop) -> u64` | Drop queued completions and return the cleared count. |
| `err_timeout() -> i64` | Stable deadline-expiry error code `110`. |

Reserved token `0` is internal to the wakeup eventfd and is never reported;
`add_fd` rejects it (the op layer allows token 0). Operation states,
transitions, id/deadline rules, bounds and error codes are specified in
[OP_MODEL.md](OP_MODEL.md).

Module `anio.tcp` (source `src/anio_tcp.anl`): raw non-blocking IPv4 TCP
helpers returning plain `i64` fds (`socket_v4`, `listen_v4`, `local_port`,
`accept`, `connect_start`, `send`, `recv`, `shutdown_write`, `close`,
`last_errno`). The caller owns the fds and registers them with `add_fd`
/`remove_fd`; no fd is embedded in a loop handle. See `docs/API.md` for the
full table.

Module `anio.pipe` (source `src/anio_pipe.anl`): non-blocking pipe helpers
driven by the loop (`create`, `read_fd`, `write_fd`, `read`, `write`,
`set_nonblock`, `close`, `close_pair`, `last_errno`). `create()` returns an
encoded positive pair handle and sets close-on-exec plus `O_NONBLOCK` on both
ends. See `docs/API.md` for the full table and backpressure rules.

Module `anio.op_tcp` (source `src/anio_op_tcp.anl`): operation-submitting TCP
helpers (`submit_connect`, `submit_accept`, `submit_recv`, `submit_send`,
`op_data`, `kind_*`) that register caller fds with the op model and complete
through the loop completion queue; `poll` dispatches ready I/O entries to
pending action ops. See [OP_TCP.md](OP_TCP.md).

Timers are stored in a binary min-heap of 24-byte records (`id`, `deadline_ns`,
`repeat_ns`) in an AnLang `bytes` buffer that starts at 64 records and doubles
capacity with `bytes.reserve` + `bytes.set_len`; zero-delay timers use an
immediate deadline fast path. The loop state, ready-event buffer, 96-byte
op-record table (starting at 64 slots, doubling up to 16384 slots with
free/terminal slot reuse) and fixed 4096-record completion queue are also
AnLang `bytes` buffers. Ready entries are written inline in the timer/IO
collection paths. One `poll` call fires at most 64 due timers, expires at most
64 due operations in deterministic order, and copies at most 64 I/O events
(excluding the wakeup event), so a single `poll` never needs to allocate; when
there are no timers or pending operations it skips the monotonic clock read,
wait computation and op deadline/readiness scans.

## Verification path

1. `anio` pure-AnLang epoll/timer module in this repository; Python smoke tests
   compile the tests with `anlangc` (interpreter and native) and check
   one-shot, repeating self-cancel, stop-before-fire, ordering, timeout, and
   the TCP loopback path through `add_fd`/`remove_fd`, connect/accept, and
   send/recv on raw `anio.tcp` fds, the non-blocking pipe loopback path on
   `anio.pipe` handles, and the operation-submitting TCP path in `anio.op_tcp`
   (`make test`, `make tcp-test`, `make op-test`, `make op-tcp-test`,
   `make pipe-test`). The IOCP slice is covered by `make iocp-test` on Linux
   (epoll compatibility + helper fallbacks) and by `tests/anio_iocp_smoke.py
   --vm` on the Windows 10 guest; see [IOCP.md](IOCP.md).
2. Standard library integration: provider/conformance tests replacing the
   current `std.async` runtime path; keep the existing fallback semantics green.
3. Ports: add `std.os` wrappers for io_uring, kqueue and IOCP and implement the
   corresponding backends in `.anl`, keeping the same public module API.
   The Windows IOCP slice is now implemented in `src/anio.anl` (completion
   port lifecycle, overlapped submit helpers, `PostQueuedCompletionStatus`
   wakeup and op-model integration); io_uring/kqueue backends remain future
   work. Windows native codegen is still unported, so the IOCP evidence is
   interpreter-only on the VM.
4. Benchmarks against libuv/Asio using the same matrix as `docs/BENCHMARKS.md`.

## Performance notes for the AnLang implementation

The hot path avoids allocation after loop creation: timers live in a
geometrically grown `bytes` heap, ready events in a fixed buffer written
inline, and `poll` only calls the syscall layer once. The Phase 2 engine
hot-path slice (compact 24-byte timer and 96-byte op records, reserve/set_len
heap growth, inline ready writes, idle-poll early-outs) is measured in
[BENCHMARKS.md](BENCHMARKS.md). Remaining Phase 2 work (io_uring multishot and
provided buffers, IOCP batching, SIMD scans) will be implemented in AnLang
modules with the syscall surface extended only where the kernel interface
requires it.
