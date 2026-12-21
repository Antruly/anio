# Architecture

## Boundary

`anio` is implemented in AnLang in this repository. C is limited to the
syscall-thin `std.os` wrappers in AnLangCode:

- Linux: `epoll_create1` / `epoll_ctl` / `epoll_wait`, ready-event accessors,
  `eventfd`, `close`, `fcntl(O_NONBLOCK)`, `errno`.
- io_uring, kqueue and IOCP wrappers will be added to `std.os` as their
  AnLang backends land; loop, timer and handle logic always stays in `.anl`.

The engine owns no C heap object for its state except the byte buffers managed
by AnLang's `bytes` builtin; all loop fields are little-endian `u64` slots in a
160-byte state buffer:

| Offset | Field |
| --- | --- |
| 0 | epoll fd |
| 8 | wakeup eventfd |
| 16 | heap bytes handle |
| 24 | heap count |
| 32 | next timer id |
| 40 | stopped flag |
| 48 | ready count |
| 56 | timer-ready count |
| 64 | ready buffer handle |
| 72 | heap capacity (records) |
| 80 | op table handle |
| 88 | op table slot capacity (64 initial, grows by 64 up to 16384) |
| 96 | next op sequence number |
| 104 | pending op count |
| 112 | completion buffer handle |
| 120 | completion count |
| 128 | 32-bit loop tag (mixed state-handle fingerprint) |
| 136 | op table high-water used slot count |
| 144 | completed/cancelled slot reuse-list head (slot + 1 encoded) |
| 152 | reserved |

Timer heap records are 32 bytes: `id`, `deadline_ns`, `repeat_ns`, reserved.
The ready buffer holds up to 128 entries of 16 bytes: `token`, `events`.
Op records are 128 bytes: `state`, `kind`, `token`, `op_id`, `result`, `error`,
`deadline_ns`, reuse link, `aux0..aux3` extension fields and two reserved
words, in a `bytes` table scanned only up to its high-water used count;
terminal slots are recycled through a LIFO reuse list. The completion buffer is a fixed 4096 x 40-byte queue (`op_id`,
`token`, `kind`, `result`, `error`).

## Loop model

- Single-threaded loop; timer APIs are loop-thread only. `loop_stop` sets the
  stop flag and signals the wakeup eventfd so a blocked `poll` returns promptly.
- `poll(loop, timeout_ms)` computes the wait from the earliest timer and the
  caller timeout, runs one `os.epoll_wait`, then fires due timers (max 64 per
  poll) and copies up to 64 I/O events into the ready buffer (skipping the
  reserved wakeup token 0). A repeating timer fires at most once per poll and
  is rescheduled at `now + repeat`.
- Timer ids start at 1; timer events carry `events=8` and `token=id`. I/O tokens
  are user tokens (nonzero).
- `timer_stop` removes a pending timer from the heap; already-fired or unknown
  ids return false.
- Operation ids are `(seq << 32) | loop_tag`; `poll` waits for the earliest
  timer or pending op deadline and expires up to 64 due ops in
  `(deadline_ns, op_id)` order, appending completions with
  `error = err_timeout() = 110`. Op table slots are reused after completion,
  cancellation or free; completion records stay in the bounded FIFO queue until
  `clear_completions`. See [OP_MODEL.md](OP_MODEL.md).
- `poll` also dispatches collected I/O ready entries to pending event-driven
  action ops (`aux3 != 0`): the epoll token equals the op id, and the loop
  performs connect/accept/recv/send actions for `anio.op_tcp`, removing the fd
  registration and freeing owned buffers on terminal transitions. See
  [OP_TCP.md](OP_TCP.md).

## Memory and hot path

The loop preallocates heap slots (64 records, growing by 32), the 128-entry
ready buffer, the 64-slot op table (128-byte records) and the 4096-record completion queue. `poll`
does no heap allocation; it performs byte-buffer loads and stores plus one
syscall. The op table grows only in `op_begin` when there is no reusable slot
and free/terminal slots are reused so repeated operations stay bounded. A freed
loop marks its state header as a tombstone so stale handles are rejected
without a use-after-free (the 160-byte header stays allocated; noted in
`src/anio.anl`).

## Platform notes

The first backend is Linux epoll. `std.os` returns errors on other platforms so
the module still compiles. kqueue, IOCP and io_uring backends will implement the
same polling API behind internal AnLang dispatch.
