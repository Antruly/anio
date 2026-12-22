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
- Linux io_uring wrappers (`io_uring_init`/`prep_*`/`submit`/`peek`/`destroy`
  and raw `io_uring_setup`/`enter`/`register`) live in `std.os`; the io_uring
  loop/provider logic lives in `src/anio.anl`, `src/anio_uring.anl` and
  `src/anio_uring_core.anl` (see [API.md](API.md) and [OP_MODEL.md](OP_MODEL.md)).
  kqueue wrappers/backend remain future work; loop, timer and handle logic
  always stays in `.anl`.

The engine owns no C heap object for its state except the byte buffers managed
by AnLang's `bytes` builtin and one `std.mem` arena per loop. The 384-byte state
block is the first `std.mem.arena_alloc` region in that arena and contains
little-endian `u64` fields (the source accesses them at absolute arena offsets
`32 + field`; fields are listed at their logical offsets):

| Offset | Field |
| --- | --- |
| 0 | backend handle (epoll fd, IOCP port handle, or io_uring ring handle) |
| 8 | wakeup eventfd (epoll/io_uring) or 0 (IOCP) |
| 16 | timer table `bytes` handle |
| 24 | live timer count |
| 32 | next timer id |
| 40 | stopped flag |
| 48 | ready count |
| 56 | timer-ready count |
| 64 | ready table arena offset |
| 72 | timer slot capacity (records, doubles in place up to 524288) |
| 80 | op table arena offset |
| 88 | op table slot capacity (64 initial, doubles up to 16384) |
| 96 | next op sequence number |
| 104 | pending op count |
| 112 | completion table arena offset |
| 120 | completion count |
| 128 | 32-bit loop tag (mixed tagged-handle fingerprint) |
| 136 | op table high-water used slot count |
| 144 | completed/cancelled slot reuse-list head (slot + 1 encoded) |
| 152 | backend tag (`1` epoll, `2` IOCP, `3` io_uring; `0` invalid) |
| 160 | IOCP/io_uring registration table arena offset |
| 168 | IOCP pending-submission table arena offset |
| 176 | IOCP receive-data `bytes` handle |
| 184 | IOCP pending delivery order counter |
| 192 | ready-entry metadata arena offset (128 x 40-byte records; all backends) |
| 200 | full tagged loop handle (self handle) |
| 208 | loop magic (`4705779265580257104`) |
| 216 | post-queue pipe read fd (epoll/io_uring; 0 on IOCP) |
| 224 | post-queue pipe write fd (epoll/io_uring; 0 on IOCP) |
| 232 | 4 KiB post-queue drain `bytes` handle |
| 240..248 | reserved (zero) |
| 256 | io_uring ctl arena offset (backend 3) |
| 264 | recorded provider fallback errno |
| 272 | requested provider id |
| 280 | signal self-pipe read fd (`UINT64_MAX` uninitialized; 0 on IOCP) |
| 288 | signal self-pipe write fd (`UINT64_MAX` uninitialized; 0 on IOCP) |
| 296 | 1 KiB signal drain buffer `bytes` handle |
| 304..376 | reserved (zero) |

The ready, ready-metadata, op, completion and backend
registration/pending tables are allocated from the loop's `std.mem` arena, so
`loop_free` releases the state block and all of those tables together with one
`arena_free`. The timer table and its id-hash table are separate growable
`bytes` buffers whose slot capacity and hash storage are reused across timer
cycles (doubling via `bytes.reserve`/`bytes.set_len`); the IOCP receive-data
buffer is also a separate `bytes` handle.

A public loop handle is a generation-tagged `bytes` handle of the loop arena:
bits `0..3` and `48..62` carry a nonzero 19-bit generation, bits `4..47` carry
the 16-byte-aligned arena handle, and bit `63` is zero. The full tagged handle
is stored in state field 200; `valid_loop` checks `bytes.is_live` on the
decoded arena handle and compares the stored self handle and magic before any
field access. Freed or stale handles therefore fail validation without
retaining a tombstone state header, and a reused arena address receives a new
generation. `loop_new` rejects arena handles that are not 16-byte aligned or
do not fit in 48 bits (satisfied by the supported 64-bit targets).
Timer table records are 32 bytes (`id`, `deadline_ns`, `repeat_ns`, intrusive
wheel/due links) in a 3200-byte-header table of 6 x 64 timing-wheel buckets;
slots start at 64 and double capacity via `bytes.reserve` + `bytes.set_len` (up
to 524288) with a free list. A separate open-addressed id-hash `bytes` table
(128 entries doubling up to 1048576) maps id to slot for O(1) `timer_stop`; a
FIFO due list feeds due timers in nondecreasing 1 ms expiry-tick order.
Zero-delay timers are linked directly to the due list without reading the
clock per `timer_start`.
The ready buffer holds up to 128 entries of 16 bytes: `token`, `events`, and is
written inline by `fire_due`/`collect_io` (no helper call or allocation per
event). IOCP completion metadata is stored in a parallel 40-byte record per
ready entry (`result`, `error`, `op_id`, `data_off`, `data_len`), cleared only
when the metadata buffer exists; timers/epoll leave the metadata zero; signal ready entries populate
`result`/`op_id`. IOCP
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

- Single-threaded loop ownership; timer APIs and loop mutation are loop-thread
  only. `loop_wake` signals the eventfd (epoll) or posts key 0 via
  `PostQueuedCompletionStatus` (IOCP); `loop_stop` sets the stop flag and calls
  `loop_wake` so a blocked `poll` returns promptly.
- Cross-thread ready posts and control requests: on epoll each loop owns a
  nonblocking pipe registered in epoll with internal token 0 plus a 4 KiB
  drain buffer. `loop_post`, `loop_post_cancel` and `loop_post_stop` may be
  called from other threads and atomically write one 32-byte record
  (`kind`, `a`, `b`, reserved) to the pipe, waking `poll`; `collect_io`
  recognizes token 0, drains the eventfd and the post pipe on the loop thread,
  appends posted `(token, events)` entries to the ready list (up to the
  128-entry cap), calls `op_cancel` for cancel records and sets the stop flag
  for stop records. On IOCP, `loop_post` uses `iocp_post` (key=token,
  bytes=events) for ready events while cancel/stop requests return `false` in
  this slice. Multiple loops run independently on `std.thread` worker threads;
  `anio.worker` (`run_until_stopped`, `poll_bounded`, `shutdown`) drives one
  loop per worker.
- Graceful shutdown: `loop_shutdown` on the loop thread cancels all pending
  ops via `op_cancel` (unregistering action fds and freeing owned buffers),
  clears the timer table (freeing its id hash), sets the stop flag, resets ready counters and
  wakes a blocked `poll`; it returns the cancelled op count. Caller-owned
  listener/socket fds are not closed.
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
- `timer_stop` removes a pending timer from the timing wheel or due list via
  O(1) id-hash lookup; already-fired or unknown ids return false.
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

`loop_new` allocates one `std.mem` arena (initial capacity 262144 bytes,
growing on demand up to the `std.mem` 16 MiB payload cap) holding the state
block, the 128-entry ready buffer and its IOCP metadata table, the 64-slot op
table (96-byte records, doubling up to 16384 slots), the 4096-record
completion queue and, for IOCP, the 64 registration, 64 pending-submission and
metadata tables. The timer table starts at 64 32-byte slots plus a 3200-byte
header and a 128-entry id hash in separate `bytes` buffers; slot/hash growth
allocates no separate loop state. IOCP loops also allocate a 4 KiB receive-data
buffer and the shared completion port.

Epoll `poll` does no heap allocation; it performs byte-buffer loads/stores
plus one syscall. Ready entries are written inline in the timer/IO collection
paths (IOCP metadata cleared only when its buffer exists), and when the loop
has no timers and no pending operations epoll `poll` skips the monotonic clock
read, wait computation, timer/op scans and ready dispatch. IOCP `poll` performs no allocation except growing the
receive-data `bytes` buffer when a completed recv payload is appended. The
op table grows only in `op_begin` after validation when there is no reusable
slot, and free/terminal slots are reused so repeated operations stay bounded.
Timer slot capacity is reused through the free list across start/stop/fire
cycles and `timer_stop` unlinks in O(1) through the id hash. After
`valid_loop` succeeds, internal table loads/stores use
the unchecked `bytes.*_unchecked` primitives on bounds-checked indices; all
external entry points validate handles, counts and indexes first.

`loop_free` scans the op table for owned action-op buffers, closes loop-owned
backend handles (and cancels/drains pending IOCP requests best-effort), closes
the epoll post-pipe fds, frees the timer table and id hash, post-drain buffer
and receive-data buffer, and calls `arena_free` on the loop arena, releasing the
state block and all arena-backed tables. No per-loop tombstone header remains
allocated; stale handles are rejected through the tagged handle self-check and
`bytes.is_live`. `loop_post*` allocates a transient 32-byte `bytes` record per
call; `poll` draining uses the preallocated 4 KiB buffer with no allocation.

## Platform notes

The Linux epoll backend and the Windows IOCP backend implement the same polling
API behind the internal `backend_tag` dispatch in `src/anio.anl`; on non-target
platforms the `std.os` primitives are ENOSYS stubs so `loop_new` falls back only
when `epoll_create` reports `ENOSYS`. `loop_new` chooses epoll first and IOCP
only on that ENOSYS signal. Linux io_uring is selected explicitly via
`ANIO_BACKEND=io_uring`/`auto` or `loop_new_with_backend(3)` with recorded
epoll fallback on setup failure; kqueue remains future work.
IOCP limitations (completion-based `submit_*`, one in-flight per fd, copied
send/recv strings, no overlapped file/UDP primitives yet,
`loop_post_cancel`/`loop_post_stop` unsupported) are documented in
[IOCP.md](IOCP.md). Multiple listeners bind distinct ports (including
ephemeral `port 0`); `SO_REUSEPORT` is not available because `std.os` does not
expose the socket option.