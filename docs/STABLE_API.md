# anio stable API

Status: **stable, pre-1.0** — API version **0.1** plus the additive,
unreleased operation-model surface — baseline snapshot `ecb4328` —
2026-12-21.

This document is the normative statement of the public surface `std.anio` and
other AnLang callers may depend on. "Stable" means the module ids, exported
function names, parameter and return types, effect sets, sentinel return
values, event/error conventions and the semantic guarantees below do not change
without a version bump and a note here. New functions and modules may be added
in minor releases; internal helpers, buffer layouts and unexported state are not
part of this contract.

The current latest released changelog entry is `0.1.0` (2026-12-20, initial
repository scaffold); the AnLang engine rewrite, the polling API and the
operation model (ids, completions, cancellation, deadlines) are tracked under
`Unreleased` in [CHANGELOG.md](../CHANGELOG.md). The snapshot vendored into
AnLangCode is `ecb4328` (`; vendored from Antruly/anio @ ecb4328` in
`anlang/lib/vendor/anio/anio.anl`); the operation-model exports below are
additive on top of that snapshot and should be included in the next vendored
snapshot. This document describes the exported surface currently in
`src/anio.anl` and `src/anio_tcp.anl`, not planned additions.

## 1. Scope and boundary

`anio` owns the asynchronous transport and event engine: loop lifecycle,
timers, the operation model (stable ids/tokens, states, completion queue,
cancellation and deadlines), ready-event polling, fd registration and raw
non-blocking IPv4 TCP stream helpers. Coroutine scheduling, synchronous I/O (`std.net`, `std.fs`,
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

- `anio` — source `src/anio.anl`; imports `std/os.anl` and `std/time.anl`.
- `anio.tcp` — source `src/anio_tcp.anl`; imports `std/os.anl` and
  `std/errno.anl`.

Handle and value conventions:

- **Loop handle**: `i64` returned by `loop_new()`. `0` (and any `<= 0`) is
  invalid. The handle is an AnLang `bytes` handle pointing at an internal
  160-byte state header; callers treat it as opaque. The field layout in
  `src/anio.anl` and [ARCHITECTURE.md](ARCHITECTURE.md) is informational and
  not part of this contract.
- **Timer id**: positive `i64`, allocated per loop starting at 1; `0` means
  failure and is never a valid id. Ids are not reused while a timer is pending
  and remain unique until the loop is freed (the counter skips 0 on wraparound).
- **Operation id (`op_id`)**: positive `i64` returned by `op_begin`. Encoded as
  `(seq << 32) | loop_tag`, strictly increasing per loop, never reused for the
  lifetime of the loop; `-1` is the failure sentinel. Loop tags isolate ids
  between loops; there is no process-wide monotonic counter in pure AnLang.
  Operation states are `0` free/unknown, `1` pending, `2` completed,
  `3` cancelled. Operation `token` is any `u64` (including `0`) and `kind` is
  any `u32`.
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
- **Reserved token `0`**: internal wakeup eventfd token. It is never returned
  in a ready entry, and `add_fd` rejects it.
- **fd ownership (`anio.tcp`)**: sockets are plain `i64` file descriptors
  returned to the caller with no fd embedded in any loop handle. The caller
  owns each fd, registers it with `add_fd`/`remove_fd`, and closes it with
  `close(fd)`. `loop_free` closes only the loop's own epoll fd and wakeup fd.
- **Effects**: every loop/timer/op/completion/poll/ready/event-registration
  function and every `anio.tcp` function is declared `(effects io alloc)`,
  except the five pure constant accessors `event_read`, `event_write`,
  `event_error`, `event_timer` and `err_timeout`, which are `(effects)`.

## 3. Stable function surface

Exported count in the current source (baseline snapshot `ecb4328` plus the
unreleased op model): **34** functions in module `anio` (plus **26** private
helpers) and **10** functions in module `anio.tcp`. Every row below is
`stable`.

### Module `anio` (`src/anio.anl`)

| Signature | Effects | Semantics and failure rules | Stability |
| --- | --- | --- | --- |
| `loop_new() -> i64` | `io alloc` | Create a loop (epoll fd, non-blocking wakeup eventfd registered with token 0, timer heap and ready buffers). Returns loop handle, or `0` on any failure after closing partial fds and freeing partial buffers. | stable |
| `loop_free(loop i64) -> unit` | `io alloc` | Close epoll/wakeup fds, free heap, ready, op-table and completion buffers, and write a tombstone into the 160-byte state header (header stays allocated). No-op on `0`, negative or already-freed loops. | stable |
| `loop_stop(loop i64) -> unit` | `io alloc` | Set the stop flag and signal the wakeup eventfd (counter +1) so a blocked `poll` returns promptly. No-op on invalid/freed loops. | stable |
| `loop_stopped(loop i64) -> bool` | `io alloc` | True when the stop flag is set; `false` for invalid/freed loops. | stable |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | `io alloc` | Schedule a timer due after `delay_ms` monotonic milliseconds; `repeat_ms == 0` is one-shot, `> 0` repeats every `repeat_ms` after each firing. Returns positive timer id, or `0` on invalid/freed loop, stopped loop, or heap growth failure. | stable |
| `timer_stop(loop i64, id i64) -> bool` | `io alloc` | Remove a pending timer from the heap. `true` when removed; `false` for invalid/freed loop, non-positive id, unknown id, or a timer already fired/removed. | stable |
| `timer_count(loop i64) -> i64` | `io alloc` | Number of timers currently pending in the heap; `0` for invalid/freed loops. | stable |
| `poll(loop i64, timeout_ms i64) -> i64` | `io alloc` | Run one loop iteration: wait up to `timeout_ms` (bounded by the earliest timer or pending operation deadline), fire due timers, expire up to 64 due operations in deterministic `(deadline_ns, op_id)` order, collect I/O readiness, drain the wakeup eventfd. Returns ready-event count (`>= 0`), `-1` on `epoll_wait` error, and `0` on invalid/freed or stopped loops (clearing ready state). | stable |
| `ready_count(loop i64) -> i64` | `io alloc` | Number of ready entries stored by the last `poll`; `0` for invalid/freed loops. | stable |
| `ready_token(loop i64, index u64) -> u64` | `io alloc` | Token for ready entry `index` (timer id for timer events, user token for I/O); `0` for invalid/freed loop or out-of-range index. | stable |
| `ready_events(loop i64, index u64) -> u32` | `io alloc` | Event mask for ready entry `index` (1/2/4/8 bits); `0` for invalid/freed loop or out-of-range index. | stable |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | `io alloc` | Register raw `fd` in epoll with mask `events` (use 1 read / 2 write) and nonzero `token`. Rejects invalid/freed loop, `fd < 0`, `token == 0` (reserved wakeup token) and `events == 0` with `false`; returns epoll registration result. | stable |
| `remove_fd(loop i64, fd i64) -> bool` | `io alloc` | Unregister `fd` from epoll. `false` on invalid/freed loop, `fd < 0` or epoll error. | stable |
| `op_begin(loop i64, kind u32, token u64, deadline_ms i64) -> i64` | `io alloc` | Begin a pending operation. `deadline_ms == 0` means no deadline; `> 0` stores `now + deadline_ms * 1_000_000` ns on the monotonic clock; `< 0` or overflow is rejected. Returns positive monotonic per-loop id, or `-1` on invalid/freed/stopped loop, bad deadline, id exhaustion (`2^31 - 1` ops) or table exhaustion (16384 slots). | stable |
| `op_finish(loop i64, op i64, result i64, err i64) -> bool` | `io alloc` | Transition pending -> completed, store `result`/`err`, and append one completion record. `false` if not pending/known or the 4096-record completion queue is full (state stays pending). | stable |
| `op_cancel(loop i64, op i64) -> bool` | `io alloc` | Transition pending -> cancelled without appending a completion. `false` if not pending/known (including completed/cancelled/cross-loop/forged/freed-loop ids). | stable |
| `op_state(loop i64, op i64) -> u32` | `io alloc` | State `0` free/unknown, `1` pending, `2` completed, `3` cancelled. | stable |
| `op_token(loop i64, op i64) -> u64` | `io alloc` | Stored operation token, or `0` when unknown/invalid. Token `0` is valid at the op layer. | stable |
| `op_kind(loop i64, op i64) -> u32` | `io alloc` | Stored operation kind, or `0` when unknown/invalid. | stable |
| `op_result(loop i64, op i64) -> i64` | `io alloc` | Stored result, or `0` when unknown/invalid. | stable |
| `op_error(loop i64, op i64) -> i64` | `io alloc` | Stored error, or `0` when unknown/invalid. | stable |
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
  These codes are not platform errno pass-throughs.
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
- **`loop_stop` wakeup.** Sets the stop flag and signals the wakeup eventfd.
  A blocked `poll` wakes and returns `0`, with ready state cleared. Subsequent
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
- **Bounded completion queue.** Completions are stored in a fixed 4096-record
  FIFO buffer allocated in `loop_new`; `poll` and `op_finish` never grow it.
  Retrieval is index-bounded by `completion_count`; out-of-range indexes return
  `0` without out-of-bounds access. `clear_completions` atomically resets the
  queue count to `0` and returns the prior count. There is no individual pop
  accessor yet. Loop memory for operations is bounded by peak concurrent
  pending ops (slots are reused after finish/cancel) plus the fixed completion
  queue.
- **Freed/tombstoned loops.** `loop_free` replaces the header's fd/handle
  fields with tombstones (epoll and wakeup fd = `UINT64_MAX`, heap/ready/op/
  completion handles = `0`, stopped = `1`, counts = `0`) before closing and
  freeing resources, while keeping the 160-byte header allocated. Every subsequent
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
  functions, `std.os` call details and the 160-byte loop header layout are
  implementation details and may change in any release.

## 7. What `std.anio` may rely on

Guarantees the thin adapter may depend on:

- Module ids `anio` and `anio.tcp`, and for every exported function the exact
  name, parameter types, return type and effect set in §3.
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
- `loop_stop` wakes a blocked `poll` via the wakeup eventfd and causes `poll`
  to return `0` promptly.
- No hidden fd leaks in the loop: `loop_new` closes partial fds/buffers on
  failure; `loop_free` closes the loop's epoll and wakeup fds and frees its
  heap, ready, op-table and completion buffers; `listen_v4` closes its fd on
  failure; `loop_free` never closes caller-owned fds.
- No hidden allocation on the `poll` hot path once timers fit the existing
  heap capacity; allocation happens in `loop_new`, when `timer_start` grows the
  timer heap, and when `op_begin` grows the op table (never in `poll`).
- Single-threaded loop ownership: loop-mutating functions are loop-thread only;
  errno via `last_errno()` is thread-local. `std.anio` must not mutate a loop
  from another thread (`loop_stop`'s wakeup signal is the only intended
  cross-thread wakeup path, and general cross-thread safety is not yet
  guaranteed at this snapshot).

Explicitly **not** guaranteed at the current surface (baseline snapshot
`ecb4328` plus the unreleased operation model):

- No closure-based callback API and no `(fnref ...)` completion callbacks yet;
  only the polling/ready-event model exists.
- No operation ids or cancellation for in-flight TCP read/write/connect/accept
  yet; raw TCP helpers remain non-blocking only and are not mapped onto
  `op_begin`/`op_finish`. Op cancellation covers explicit operations, not fds.
- No process-wide monotonic op-id counter across loops (ids are monotonic per
  loop and isolated by loop tag); no per-op deadline refresh/extend; no
  individual completion pop; no completion queue growth beyond 4096 records and
  no retention of arbitrarily old recycled op slots.
- No thread-safe op submission or cross-thread completion; loop mutation stays
  single-threaded.
- No UDP, pipes, Unix sockets, async filesystem, DNS, TLS hooks or platform
  backends beyond Linux epoll yet.
- No cross-thread loop mutation, thread-safe submission queue or atomic
  wakeup/post beyond `loop_stop`'s eventfd signal.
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
ANLANG_ROOT=/home/zwy/AnLangCode make op-test   # tests/anio_op_smoke.py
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
available. All targets default `ANLANG_ROOT` to `$(HOME)/AnLangCode`.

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
5. `make test`, `make tcp-test` and `make op-test` green here, and the
   AnLangCode adapter conformance test green after vendoring; both changelogs
   updated.

## 9. References

- [API.md](API.md) — concise function tables for `anio` and `anio.tcp`.
- [OP_MODEL.md](OP_MODEL.md) — operation states/transitions, id/token
  lifetime rules, deadline semantics, completion queue bounds, error codes and
  memory strategy.
- [STDLIB_CONTRACT.md](STDLIB_CONTRACT.md) — normative anio ↔ AnLang standard
  library boundary contract (§3 adapters/vendoring, §4 vendor flow, §7
  stability/versioning).
- [ROADMAP.md](ROADMAP.md) — phases and AnLang integration plan (step 5
  requires this document before vendoring).
- [ARCHITECTURE.md](ARCHITECTURE.md) — internal loop model, state header,
  timer heap and ready buffer layout.
- [ANLANG.md](ANLANG.md) — AnLang-first implementation boundary and polling
  API overview.
- [CHANGELOG.md](../CHANGELOG.md) — release history and public changes.
