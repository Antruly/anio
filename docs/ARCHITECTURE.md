# Architecture

## Boundary

`anio` is implemented in AnLang in this repository. C is limited to the
syscall-thin `std.os` wrappers in AnLangCode:

- Linux: `epoll_create1` / `epoll_ctl` / `epoll_wait`, ready-event accessors,
  `eventfd`, `close`, `fcntl(O_NONBLOCK)`, `errno`.
- io_uring, kqueue and IOCP wrappers will be added to `std.os` as their
  AnLang backends land; loop, timer and handle logic always stays in `.anl`.

The engine owns no C heap object for its state except the byte buffers managed
by AnLang's `bytes` builtin; all loop fields are little-endian `u64` slots in an
80-byte state buffer:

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

Timer heap records are 32 bytes: `id`, `deadline_ns`, `repeat_ns`, reserved.
The ready buffer holds up to 128 entries of 16 bytes: `token`, `events`.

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

## Memory and hot path

The loop preallocates heap slots (64 records, growing by 32) and the 128-entry
ready buffer. `poll` does no heap allocation; it performs byte-buffer loads and
stores plus one syscall. A freed loop marks its state header as a tombstone so
stale handles are rejected without a use-after-free (the 80-byte header stays
allocated; noted in `src/anio.anl`).

## Platform notes

The first backend is Linux epoll. `std.os` returns errors on other platforms so
the module still compiles. kqueue, IOCP and io_uring backends will implement the
same polling API behind internal AnLang dispatch.
