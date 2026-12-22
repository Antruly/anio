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
  `eventfd_create/signal/drain`, `fd_close`, `fd_set_nonblock`, `errno`, and
  `pipe`/`pipe_write`/`read_into`/`write_from` for the loop's cross-thread post
  queue.
- Windows: `iocp_create/associate/wait/event_*/close`, `iocp_post`
  (`PostQueuedCompletionStatus`), `iocp_cancel` (`CancelIoEx`) and
  `iocp_overlapped_recv/send/accept/connect` with `iocp_event_fd`/
  `iocp_recv_data`; loop/timer/op state, pending tables, cancellation and
  fairness policy remain here in AnLang.
- Future platform work adds `io_uring` and kqueue wrappers to `std.os`; the
  loop, timing wheel, handle table, dispatch, cancellation and fairness policy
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
| `loop_free(loop i64) -> unit` | Close backend handles and release loop-owned buffers and the loop arena. |
| `loop_wake(loop i64) -> unit` | Wake a blocked `poll` without stopping (eventfd / `PostQueuedCompletionStatus` key 0). |
| `loop_stop(loop i64) -> unit` | Mark stopped and wake a blocked `poll` via `loop_wake`. |
| `loop_stopped(loop i64) -> bool` | Query stop flag. |
| `loop_shutdown(loop i64) -> u64` | Loop-thread graceful shutdown: cancel pending ops (no completions), clear pending timers, set stop flag and wake; returns cancelled op count. |
| `loop_post(loop i64, token u64, events u32) -> bool` | Thread-safe ready-event post (nonzero token/events) waking a blocked `poll`; false on invalid/freed/stopped loop or full queue. |
| `loop_post_cancel(loop i64, op i64) -> bool` | Thread-safe request to cancel pending `op` on the loop thread (processed by next `poll` via `op_cancel`); epoll/io_uring. |
| `loop_post_stop(loop i64) -> bool` | Thread-safe request to stop the loop (processed by next `poll`); epoll/io_uring. |
| `loop_backend(loop i64) -> u32` | Backend id: 1 epoll, 2 IOCP, 0 invalid/freed. |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | Schedule a timer. Returns positive timer id, 0 on failure. `repeat_ms == 0` is one-shot. |
| `timer_stop(loop i64, id i64) -> bool` | Cancel a pending timer (O(1) id lookup); false if unknown/already fired. |
| `timer_count(loop i64) -> i64` | Pending timer count. |
| `poll(loop i64, timeout_ms i64) -> i64` | Run one iteration. `timeout_ms` < 0 waits for I/O or wakeup, 0 is non-blocking, >0 waits at most that long. Returns ready event count (>=0) or negative error. |
| `hook_prepare/idle/check() -> u32` | Hook-kind constants `1`/`2`/`3`; `loop_hook_register/unregister/count/total/handle/ctx/kind/valid` manage ordered hook slots with user `ctx` (duplicate `(kind, ctx)`, stale/forged/cross-loop handles rejected). |
| `run_once(loop, timeout_ms, prepare_cb, idle_cb, check_cb) -> i64` | One hooked iteration: prepare hooks in registration order, idle hooks + non-blocking poll when no pending timers and no ready events exist, otherwise timeout-bounded poll, then check hooks in registration order; static `(fnref NAME)` + `ctx u64` callbacks. |
| `run(loop, timeout_ms, prepare_cb, idle_cb, check_cb) -> i64` | Repeat hooked iterations until stopped or error; returns summed ready-event count. |
| `ready_count(loop i64) -> i64` | Number of events available from the last `poll`. |
| `ready_token(loop i64, index u64) -> u64` | Event token: timer id for timer events, user token for I/O. |
| `ready_events(loop i64, index u64) -> u32` | Bitmask: 1 read, 2 write, 4 error/hangup, 8 timer, 16 signal. |
| `ready_result/ready_error/ready_op/ready_data(loop, index)` | IOCP completion metadata: result, mapped error, op id and received bytes (0/empty for timers/epoll). |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | Register a raw fd with mask 1 read / 2 write and a nonzero token (epoll readiness or IOCP association with completion key = fd). |
| `remove_fd(loop i64, fd i64) -> bool` | Unregister a raw fd from the loop (on IOCP also cancels a pending submission on it). |
| `submit_recv/send/accept/connect(...) -> i64` | IOCP overlapped submission helpers returning an op id (`recv/send/accept/connect` kinds 1..4); return -1 on epoll and roll back pending state on failure. |
| `event_read/write/error/timer/signal() -> u32` | Constants 1/2/4/8/16. |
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
| `event_signal() -> u32` | Signal ready-event bit 16. |
| `signal_kind() -> u32` | Reserved signal-watch op kind 4120. |
| `signal_start(loop, sig i64, token u64, ctx u64) -> i64` | One-shot POSIX signal watch via loop-owned self-pipe; returns op id or 0. |
| `signal_stop(loop i64, watch i64) -> bool` | Cancel a pending signal watch without completion. |
| `signal_count(loop i64) -> u64` | Pending signal-watch count. |

Reserved token `0` is internal to the wakeup eventfd, the epoll/io_uring
post-pipe and the loop-owned signal self-pipe, and is never reported; `add_fd`
rejects it (the op layer allows token 0). Loops are single-threaded owners;
cross-thread interaction is limited to `loop_post`, `loop_post_cancel`,
`loop_post_stop`, `loop_wake` and `loop_stop` while the loop remains valid.
Signal handler callbacks only write the signal number to the loop-owned pipe;
all watch completion/callback work happens on the loop thread. Operation states, transitions, id/deadline rules,
bounds and error codes are specified in [OP_MODEL.md](OP_MODEL.md).

Module `anio.tcp` (source `src/anio_tcp.anl`): raw non-blocking IPv4 TCP
helpers returning plain `i64` fds (`socket_v4`, `listen_v4`, `local_port`,
`accept`, `connect_start`, `send`, `recv`, `shutdown_write`, `close`,
`last_errno`). The caller owns the fds and registers them with `add_fd`
/`remove_fd`; no fd is embedded in a loop handle. See `docs/API.md` for the
full table.

Module `anio.udp` (source `src/anio_udp.anl`): raw non-blocking IPv4 UDP
helpers for connected sockets (`socket_v4`, `bind_v4`, `connect_peer`, `send`,
`recv`) and unconnected datagrams (`sendto`, `recvfrom` with
`recvfrom_peer_ip`/`recvfrom_peer_port` source reporting) driven by
`add_fd`/`poll`, plus IPv4 multicast helpers (`set_membership_v4`,
`join_membership_v4`, `leave_membership_v4`, `set_multicast_ttl`,
`set_multicast_loop`, `get_multicast_ttl`, `get_multicast_loop`). Multicast
helpers validate fd, IPv4 `224.0.0.0/4` group, interface IPv4 and bound state,
then delegate to AnLangCode `std.os` `setsockopt_ip_mreq`/`setsockopt_ip_u8`/
`getsockopt_ip_u8`, preserving kernel errno and leaving state unchanged on
failure (`make udp-multicast-test` exercises real loopback group send/receive).
See `docs/API.md` for the full table.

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

Module `anio.file` (source `src/anio_file.anl`): asynchronous file open, read,
write, append and close plus whole-file read/write/append helpers on the op
model (`pool_new`/`pool_shutdown`/`pool_free`, `submit_open`/`submit_read`/
`submit_write`/`submit_close`, `submit_read_file`/`submit_write_file`/
`submit_append_file`/`submit_append`, `cancel`, `harvest`, `poll`, `op_data`,
`kind_*`, `max_bytes`). A bounded `std.thread`/`std.sync` worker pool bound to
one loop runs blocking `std.os` file calls off the loop thread and wakes the
loop on completion; `harvest`/`poll` finish the stable op ids with
result/error, deadlines and cancellation, and whole-file operations are capped
at 64 MiB. See [OP_MODEL.md](OP_MODEL.md) §8 and `docs/API.md`.

Module `anio.worker` (source `src/anio_worker.anl`): helpers for one loop per
`std.thread` worker (`run_until_stopped`, `poll_bounded`, `shutdown`). Worker
entry points are static `(fnref NAME)` + `u64` context pairs passed to
`std.thread.spawn_io_alloc`. Multiple listeners use distinct ports (including
ephemeral `port 0`); same-port `SO_REUSEPORT` binding is a documented gap
because AnLangCode `std.os` does not expose the socket option. POSIX signal
integration lives in `anio.signal` (source `src/anio_signal.anl`, `kind`,
`event_signal`, `sig_int`/`sig_term`/`sig_usr1`, `start`, `stop`/`cancel`,
`count`, `dispatch`) over AnLangCode `std.process.signal_watch`/
`signal_unwatch` self-pipe handlers; `signalfd` is still not exposed and IOCP
has no signal self-pipe. See [API.md](API.md).

Module `anio.dns` (source `src/anio_dns.anl`): DNS wire query building and
response parsing (A/AAAA/CNAME, compressed names, TTL, truncation and error
rcodes, EDNS(0) OPT request records with default UDP payload 1232 and
configurable payload, response OPT/extended-rcode/DO parsing, malformed packets
rejected), resolver config (explicit address or optional resolv.conf
text/file loading plus EDNS payload/TCP-fallback toggles), a bounded TTL cache
and async queries over a loop-owned connected UDP socket using op kind `4101`,
action `aux3 = 5`, per-op deadlines and deterministic cancellation. Truncated
(TC=1) replies are retried to the same IPv4 nameserver over DNS-over-TCP via
module `anio.dns_tcp` (source `src/anio_dns_tcp.anl`: 2-byte length prefix,
`anio.op_tcp` connect/send/recv actions with deadlines, 65535 response cap,
connection close and mapped `last_errno()` codes) on epoll, io_uring and
`ANIO_IO_URING_DISABLE=1` fallback. See [API.md](API.md) and
[STABLE_API.md](STABLE_API.md).

Module `anio.tls` (source `src/anio_tls.anl`): asynchronous TLS transport over
a caller-owned non-blocking TCP fd using AnLangCode `std.tls` stepwise
memory-BIO handles, op kinds `4110..4112` and action `aux3 = 6`. Covers client
and server handshake, ALPN/SNI/certificate queries, session ticket
save/resume, non-blocking plaintext read/write with partial ciphertext writes
and `EAGAIN` fallback, bounded `max_len` read buffering, op deadlines
(`err_timeout()`), deterministic cancellation and idempotent close (never
closing the caller fd). `step(loop, conn)` drives the pending op after `poll()`;
the loop's action-6 cleanup unregisters the fd and frees the op output buffer
on finish/cancel/expiry. Linux epoll only; provider failures return `0` from
constructors with `provider_last_error()` (`std.tls` codes). The stepwise
`std.tls` API has no `close_notify`/`shutdown_step` primitive, so local close
is a teardown (peer `close_notify` is still recognized on read). See
[API.md](API.md) and [STABLE_API.md](STABLE_API.md).

Module `anio.simd` (source `src/anio_simd.anl`): stateless pure-AnLang
scan/copy helpers for buffer classification (`classify_mask`,
`byte_in_class`, `find_class`), framing/newline and header-boundary scans
(`find_byte`, `find_any`, `count_byte`, `find_newline`, `find_header_end`),
strict UTF-8 validation (`utf8_valid`, `utf8_invalid_index`), small-buffer
`copy_bytes`/`fill_bytes`, and batched `fnv1a64`/`adler32` checksums. Every
accelerated path has a public `scalar_*` reference and a runtime feature check
(`features()`, `available()`, `vector_width()`, `path()`; `ANIO_SIMD_DISABLE=1`
forces scalar reference paths); accelerated paths use Core `simd.*` `u8x32`
primitives through normal AnLang lowering (`--cpu` selects the target). The
module adds no loop state, op kinds, fds or `std.os` primitives;
`make simd-scan-test` covers scalar/SIMD parity in interpreter and native
modes, and `make simd-bench-test` (`bench/anl/anio_simd_bench.anl`,
`bench/simd_runner.py`, `tests/anio_simd_bench_smoke.py`) covers the
scalar-vs-SIMD benchmark parity and gate. The 2026-12-22 artifact
(`bench/results/2026-12-22-simd-zwy-unbuntu26.json`) records measured Linux
x86_64 speedups on the scan/copy/fill/UTF-8 helpers (native `--cpu native`
up to 70.7x on `utf8_valid`), ~1.0x on `fnv1a64`/`adler32`, a 1.21-1.29x
`classify_mask` gain and 3.48-3.65x `find_header_end` after the SIMD newline
scan was inlined to avoid per-line public-dispatch env checks. The default
no-regression gate (`min_throughput_ratio=0.97` per cell, JSON fields
`throughput_ratio`, `throughput_pass`, `status`, `min_throughput_ratio`,
`failed_cells`) PASSes all 24 cells; no Phase 2 acceptance or non-Linux claim
is made. See [API.md](API.md) and [STABLE_API.md](STABLE_API.md).

Timers are stored in a tickless hierarchical timing wheel (6 levels x 64
buckets, 1 ms tick) backed by a growable AnLang `bytes` table: a 3200-byte
header plus 32-byte slot records (`id`, `deadline_ns`, `repeat_ns`, intrusive
links), starting at 64 slots, doubling capacity with `bytes.reserve` +
`bytes.set_len` up to 524288, and recycling slots through a free list; an
open-addressed id-hash `bytes` table (128 entries doubling up to 1048576)
gives O(1) `timer_stop` lookup/unlink, a FIFO due list feeds `fire_due` (at most
64 timer entries per poll in nondecreasing 1 ms expiry-tick order), and
zero-delay timers use an immediate deadline fast path. Far deadlines use
saturating ms-to-ns arithmetic and remain pending in the coarse level. Loop
state, the ready-event buffer, the 96-byte op-record table
(starting at 64 slots, doubling up to 16384 slots with free/terminal slot
reuse), the fixed 4096-record completion queue and the IOCP/io_uring tables
live in a per-loop `std.mem` arena; `loop_free` releases the arena plus the
timer table/id hash and receive buffers. Loop handles are generation-tagged with a stored self
handle and magic, so freed/stale/forged handles are rejected without retaining
tombstones. Ready entries are written inline in the timer/IO collection paths.
One `poll` call fires at most 64 due timers, collects I/O readiness and
completions before expiring at most 64 still-pending operations in
deterministic order, and copies at most 64 I/O events (excluding the wakeup
event), so a single `poll` never needs to allocate; when there are no timers
or pending operations epoll `poll` skips the monotonic clock read, wait
computation and op deadline/readiness scans.

## Verification path

1. `anio` pure-AnLang epoll/timer module in this repository; Python smoke tests
   compile the tests with `anlangc` (interpreter and native) and check
   one-shot, repeating self-cancel, stop-before-fire, ordering, timeout, and
   the TCP loopback path through `add_fd`/`remove_fd`, connect/accept, and
   send/recv on raw `anio.tcp` fds, the non-blocking pipe loopback path on
   `anio.pipe` handles, the operation-submitting TCP path in `anio.op_tcp`,
   DNS wire/cache/resolver plus async UDP/TCP query paths in `anio.dns`/
   `anio.dns_tcp`, and the
   async file path in `anio.file`
   (`make test`, `make tcp-test`, `make op-test`, `make op-tcp-test`,
   `make pipe-test`, `make dns-test`, `make dns-tcp-test`, `make mem-test`,
   `make net-advanced-test`, `make loop-hooks-test`, `make tls-transport-test`, `make uring-test`,
   `make uring-opt-test`, `make uring-multishot-test`,
   `make uring-sqpoll-test`, `make uring-stress-test`, `make simd-scan-test`,
   `make simd-bench-test`, `make file-test`).
   The io_uring slice is covered by `tests/anio_uring_smoke.py` on real Linux
   epoll+io_uring dual backends and explicit unavailable fallback, by
   `tests/anio_uring_stress_smoke.py` (dual-backend stress, counter/fd-leak
   invariants, EAGAIN recovery and `ANIO_IO_URING_DISABLE=1` fallback/skip),
   by `tests/anio_uring_opt_smoke.py` (Phase 2 opt-in batch, registered
   files/buffers, SQPOLL, multishot accept/recv with provided buffer ring and
   explicit fallback gates), by `tests/anio_uring_multishot_smoke.py`
   (persistent multishot/provided-buffer paths), and by
   `tests/anio_uring_sqpoll_smoke.py` (SQPOLL/`SINGLE_ISSUER`/deferred-taskrun
   option bits, capability detection and recorded standard-submit-path
   degradation on restricted kernels); the IOCP slice is
   covered by `make iocp-test` on Linux (epoll compatibility + helper
   fallbacks) and by `tests/anio_iocp_smoke.py --vm` on the Windows 10 guest;
   see [IOCP.md](IOCP.md). Cross-platform evidence (raw logs, VM screenshot,
   capability matrix and benchmark reruns) is in
   [evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md) and validated by
   `make evidence-test` / `tests/anio_evidence_smoke.py`. kqueue remains unverified
   because its backend is not implemented yet; io_uring is implemented and
   covered by `make uring-test`.
2. Standard library integration: provider/conformance tests replacing the
   current `std.async` runtime path; keep the existing fallback semantics green.
3. Ports: add `std.os` wrappers for io_uring, kqueue and IOCP and implement the
   corresponding backends in `.anl`, keeping the same public module API.
   The Windows IOCP slice is now implemented in `src/anio.anl` (completion
   port lifecycle, overlapped submit helpers, `PostQueuedCompletionStatus`
   wakeup and op-model integration), and Linux io_uring is implemented in pure
   AnLang in `src/anio.anl` + `src/anio_uring.anl` (provider selection,
   setup/enter/register probe, read/write/accept/connect/poll/close/timeout,
   completion mapping, cancellation/dead-letter cleanup and epoll fallback);
   the opt-in Phase 2 io_uring slice in the same pure-AnLang modules adds
   capability probing, batched submit/harvest, registered files/buffers,
   SQPOLL (configurable idle), `SINGLE_ISSUER`, deferred taskrun, multishot
   accept/recv with a provided buffer ring, `IORING_OP_ASYNC_CANCEL` for raw
   ops and recorded degradation to the standard submit path or explicit epoll
   fallback, covered by `make uring-opt-test` and `make uring-sqpoll-test`;
   kqueue remains future work. Windows native codegen is still unported, so the
   IOCP evidence is interpreter-only on the VM.
4. Benchmarks against libuv/Asio using the same matrix as `docs/BENCHMARKS.md`.

## Performance notes for the AnLang implementation

The hot path avoids allocation after loop creation: timers live in a
geometrically grown `bytes` heap, ready events in a fixed buffer written
inline, and `poll` only calls the syscall layer once. The Phase 2 engine
hot-path slice (compact 24-byte timer and 96-byte op records, reserve/set_len
heap growth, inline ready writes, idle-poll early-outs) is measured in
[BENCHMARKS.md](BENCHMARKS.md). Phase 2 io_uring optimization (batching,
registered files/buffers, SQPOLL with idle configuration and recorded
standard-submit-path degradation, `SINGLE_ISSUER`, deferred taskrun, multishot
accept/recv and provided buffers)
is implemented in AnLang modules on top of the existing syscall surface (raw
`io_uring_setup`/`enter`/`register` plus `mmap_shared`); the pure-AnLang
`anio.simd` slice adds scalar-referenced SIMD scan/copy/classification/UTF-8/
checksum helpers (functional parity covered by `make simd-scan-test`; the
scalar-vs-SIMD benchmark artifact
`bench/results/2026-12-22-simd-zwy-unbuntu26.json` via `make simd-bench` /
`make simd-bench-test` reports parity PASS and default 0.97-gate PASS with
large gains on scans/copy/fill/UTF-8, 3.48-3.65x on `find_header_end`
(after removing per-line public-dispatch env checks), and ~1.0x on
`fnv1a64`/`adler32`; no Phase 2 +30-50% claim yet); remaining Phase 2 items
(IOCP batching and full benchmark-class targets) remain follow-up work.
