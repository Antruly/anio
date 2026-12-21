# Architecture

## Boundary

`anio` is implemented in AnLang in this repository. C is limited to the
syscall-thin `std.os` wrappers in AnLangCode:

- Linux: `epoll_create1` / `epoll_ctl` / `epoll_wait`, ready-event accessors,
  `eventfd`, `close`, `fcntl(O_NONBLOCK)`, `errno`.
- Windows: `CreateIoCompletionPort` / `GetQueuedCompletionStatusEx` /
  `PostQueuedCompletionStatus` / `CancelIoEx` and Winsock overlapped
  `WSARecv` / `WSASend` / `AcceptEx` / `ConnectEx` wrappers exposed as
  `iocp_*` in `std.os` (see [IOCP.md](IOCP.md)).
- io_uring and kqueue wrappers will be added to `std.os` as their AnLang
  backends land; loop, timer and handle logic always stays in `.anl`.

The engine owns no C heap object for its state except the byte buffers managed
by AnLang's `bytes` builtin; all loop fields are little-endian `u64` slots in a
256-byte state buffer:

| Offset | Field |
| --- | --- |
| 0 | backend handle (epoll fd, or IOCP port handle) |
| 8 | wakeup eventfd (epoll) or 0 (IOCP) |
| 16 | heap bytes handle |
| 24 | heap count |
| 32 | next timer id |
| 40 | stopped flag |
| 48 | ready count |
| 56 | timer-ready count |
| 64 | ready buffer handle |
| 72 | heap capacity (records) |
| 80 | op table handle |
| 88 | op table slot capacity (64 initial, doubles up to 16384) |
| 96 | next op sequence number |
| 104 | pending op count |
| 112 | completion buffer handle |
| 120 | completion count |
| 128 | 32-bit loop tag (mixed state-handle fingerprint) |
| 136 | op table high-water used slot count |
| 144 | completed/cancelled slot reuse-list head (slot + 1 encoded) |
| 152 | backend tag (`1` epoll, `2` IOCP; `0`/tombstone invalid) |
| 160 | IOCP registration table handle (64 x 32-byte records) |
| 168 | IOCP pending-submission table handle (64 x 96-byte records) |
| 176 | IOCP receive-data bytes buffer handle |
| 184 | IOCP pending delivery order counter |
| 192 | IOCP ready-entry metadata buffer handle (128 x 40-byte records) |
| 200..248 | reserved (zero) |

Timer heap records are 24 bytes: `id`, `deadline_ns`, `repeat_ns`. The heap
starts with 64 records (1536 bytes) and doubles capacity via `bytes.reserve` +
`bytes.set_len` when full. Zero-delay timers are stored with an immediate
deadline (`0`) instead of reading the clock per `timer_start`.
The ready buffer holds up to 128 entries of 16 bytes: `token`, `events`, and is
written inline by `fire_due`/`collect_io` (no helper call or allocation per
event). IOCP completion metadata is stored in a parallel 40-byte record per
ready entry (`result`, `error`, `op_id`, `data_off`, `data_len`), cleared only
when the metadata buffer exists; timers/epoll leave the metadata zero. IOCP
registration records store `fd`, `token`, `events`, `active`;
pending-submission records store `fd`, `op_id`, kind, token, state, result,
error, data offset/length and delivery order. IOCP pending states are `1`
in-flight, `2` stale/cancelled awaiting kernel drain and `3` harvested awaiting
completion-queue space.
Op records are 96 bytes: `state`, `kind`, `token`, `op_id`, `result`, `error`,
`deadline_ns`, reuse link and `aux0..aux3` extension fields, in a `bytes` table
scanned only up to its high-water used count; terminal slots are recycled
through a LIFO reuse list. The op table starts at 64 slots (6144 bytes) and
doubles capacity up to 16384 slots. The completion buffer is a fixed 4096 x
40-byte queue (`op_id`, `token`, `kind`, `result`, `error`).

## Loop model

- Single-threaded loop; timer APIs are loop-thread only. `loop_wake` signals the
  eventfd (epoll) or posts key 0 via `PostQueuedCompletionStatus` (IOCP);
  `loop_stop` sets the stop flag and calls `loop_wake` so a blocked `poll`
  returns promptly.
- `poll(loop, timeout_ms)` computes the wait from the earliest timer/op
  deadline and the caller timeout, runs one `epoll_wait` (Linux) or
  `GetQueuedCompletionStatusEx` batch (`iocp_wait`, Windows), then fires due
  timers (max 64 per poll), expires due ops, and collects I/O events into the
  ready buffer (skipping the reserved wakeup token 0). On IOCP, completions are
  matched to pending submissions by completion key = fd plus the runtime
  request token, finished through `op_finish` and exposed with ready metadata;
  posted wake packets have token 0 and are dropped. A repeating timer fires at
  most once per poll and is rescheduled at `now + repeat`.
- Timer ids start at 1; timer events carry `events=8` and `token=id`. I/O tokens
  are user tokens (nonzero).
- `timer_stop` removes a pending timer from the heap; already-fired or unknown
  ids return false.
- Operation ids are `(seq << 32) | loop_tag`; `poll` waits for the earliest
  timer or pending op deadline and expires up to 64 due ops in
  `(deadline_ns, op_id)` order, appending completions with
  `error = err_timeout() = 110`. Op table slots are reused after completion,
  cancellation or free; completion records stay in the bounded FIFO queue until
  `clear_completions`. On IOCP, `submit_*` binds a pending submission to an op;
  completion queues append in harvest order, deferred state-3 records preserve
  order if the queue is full, and cancel/expiry/remove_fd mark the kernel
  request stale (cancel via `CancelIoEx`) so late completions are ignored. See
  [OP_MODEL.md](OP_MODEL.md) and [IOCP.md](IOCP.md).
- `poll` also dispatches collected epoll I/O ready entries to pending
  event-driven action ops (`aux3 != 0`): the epoll token equals the op id, and
  the loop performs connect/accept/recv/send actions for `anio.op_tcp`,
  removing the fd registration and freeing owned buffers on terminal
  transitions. See [OP_TCP.md](OP_TCP.md).

## Memory and hot path

The loop preallocates heap slots (64 x 24-byte records, doubling on growth),
the 128-entry ready buffer and its IOCP metadata side buffer, the 64-slot op
table (96-byte records, doubling on growth) and the 4096-record completion
queue; IOCP loops also preallocate 64 registration slots, 64 pending-submission
slots and a 4 KiB receive-data buffer. Epoll `poll` does no heap allocation; it
performs byte-buffer loads and stores plus one syscall, and skips the clock
read, wait computation, timer/op scans and ready dispatch when the loop has no
timers and no pending operations. IOCP `poll` performs no heap allocation except
growing the receive-data `bytes` buffer when a completed recv payload is
appended. Free/terminal op slots are reused so repeated operations stay
bounded; the table grows only in `op_begin` when there is no reusable slot. A
freed loop marks its state header as a tombstone (`backend_tag = 0`, backend
handles cleared) so stale handles are rejected without a use-after-free (the
256-byte header stays allocated; noted in `src/anio.anl`).

## Platform notes

The Linux epoll backend and the Windows IOCP backend implement the same polling
API behind the internal `backend_tag` dispatch in `src/anio.anl`; on non-target
platforms the `std.os` primitives are ENOSYS stubs so `loop_new` falls back only
when `epoll_create` reports `ENOSYS`. `loop_new` chooses epoll first and IOCP
only on that ENOSYS signal. kqueue and io_uring backends are still future work.
IOCP limitations (completion-based `submit_*`, one in-flight per fd, copied
send/recv strings, no overlapped file/UDP primitives yet) are documented in
[IOCP.md](IOCP.md).
