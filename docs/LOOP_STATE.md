# Loop state-block layout specification

Status: design specification (no engine behaviour change in this slice).
This document defines the target layout, handle model, timer expiry,
operation/completion lifecycle and migration gates for the `anio` loop state
block. It is normative for future engine slices; the current implementation in
[`src/anio.anl`](../src/anio.anl) remains the reference until each migration
phase lands. Related documents: [ARCHITECTURE.md](ARCHITECTURE.md),
[OP_MODEL.md](OP_MODEL.md), [IOCP.md](IOCP.md), [API.md](API.md),
[STABLE_API.md](STABLE_API.md) and [ROADMAP.md](ROADMAP.md).

## 现状与根因分析

All loop state currently lives in a single per-loop `std.mem` arena allocated
by `loop_new_with_backend` (`src/anio.anl:1667`) and dispatched from
`loop_new` (`src/anio.anl:1695`). The layout is documented in the header
comment at `src/anio.anl:71-120`:

- **Loop state block**: 384 bytes at arena bytes `[32..416)`
  (`src/anio.anl:71-86`). The header records field offsets relative to the
  state-block start; `load_field` (`src/anio.anl:176`) and `store_field`
  (`src/anio.anl:181`) add the 32-byte arena header, so their `off` arguments
  are absolute arena offsets (for example field 40, `stopped`, is accessed as
  absolute offset 72 in `poll` at `src/anio.anl:4433` and `loop_free` at
  `src/anio.anl:1754`). All fields are little-endian `u64` slots.
- **Loop handle / handle table**: there is no process-wide loop handle table.
  Each loop is its own arena; `loop_encode` (`src/anio.anl:166`) packs a
  19-bit nonzero generation into bits `0..3` and `48..62` around the
  16-byte-aligned arena handle bits `4..47`; `loop_arena`
  (`src/anio.anl:138`) masks it back out. `valid_loop` (`src/anio.anl:187`)
  checks `bytes.is_live`, compares the stored self handle at absolute offset
  232 (field 200) and the magic at absolute offset 240 (field 208,
  `4705779265580257104`). The generation seed comes from `loop_gen_now`
  (`src/anio.anl:143`) and the encode precondition from `loop_can_tag`
  (`src/anio.anl:151`). There is therefore no explicit capacity cap, no
  table-level lookup and no uniform handle encoding independent of arena
  addresses.
- **State-array and auxiliary tables**: the state block stores arena offsets
  for the ready table (field 64), the op table (field 80; starts at 64 slots,
  doubles to 16384), the completion queue (field 112; fixed 4096 x 40 bytes),
  ready metadata (field 192; 128 x 40 bytes), IOCP registrations (field 160)
  and IOCP pending submissions (field 168). The timer heap is a separate
  growable `bytes` handle (field 16) of 24-byte records (`id`, `deadline_ns`,
  `repeat_ns`); `timer_start` is at `src/anio.anl:2259`, `timer_stop` at
  `src/anio.anl:2287`, `timer_count` at `src/anio.anl:2336`, and due timers
  fire in `fire_due` (`src/anio.anl:3069`).
- **io_uring slots**: `loop_new_uring_impl` (`src/anio.anl:1352`) attaches a
  512-byte ctl block in the loop arena (state field 248, absolute 280), a
  128-slot x 192-byte request table (`uring_req_alloc` at
  `src/anio.anl:1023`, layout comment at `src/anio.anl:948-963`), a 64-slot
  x 64-byte fd-registration table in the arena, up to 24 tracked internal
  wait timeouts (`uring_timeout_add` at `src/anio.anl:3766`), and the
  Phase 2 attributes in the ctl block extension (`src/anio.anl:5415-5430`:
  registered files, provided buffers, multishot, SQPOLL/SINGLE_ISSUER flags).
  The Phase 2 regular-file SQE slice adds fields documented at
  `src/anio.anl:7494-7498` (raw file ops, fallback counters, probe cache) and
  the linked-chain state handle at absolute offset 360 (`src/anio.anl:9285`).
- **Completion and dispatch**: `op_begin` (`src/anio.anl:2651`) allocates op
  records, `op_finish_slot` (`src/anio.anl:2493`) and `op_finish`
  (`src/anio.anl:2717`) enqueue completions, `op_cancel` is at
  `src/anio.anl:2729`, and `op_set_aux` at `src/anio.anl:2882`. `poll`
  (`src/anio.anl:4427`) dispatches to `poll_iocp` (`src/anio.anl:3662`) or
  `poll_io_uring` (`src/anio.anl:4239`) and then collects epoll events in
  `collect_io` (`src/anio.anl:3178`). Ready writes go through `ready_set`
  (`src/anio.anl:603`), `ready_set_tbl` (`src/anio.anl:614`) and
  `ready_set_full` (`src/anio.anl:632`).

Root causes that motivate this redesign:

1. **Offset drift and duplicated layout documents.** The header comment
   declares a 384-byte state block (`src/anio.anl:71-86`) while later comments
   still describe a 320-byte block with different absolute numbers
   (`src/anio.anl:5415`, `src/anio.anl:7494-7498`). Fields were appended
   ad hoc; `load_field`/`store_field` accept raw offsets with no bounds or
   generation check beyond `valid_loop`, so a stale offset constant silently
   reads or writes another field.
2. **Arena-address handles have no process-level capacity contract.** The
   handle carries a raw aligned arena address, so the maximum number of live
   loops, the failure errno at capacity, and cross-loop handle validation are
   implicit rather than specified.
3. **Timer maintenance is split between a min-heap and backend timeout
   tables.** `fire_due` scans the binary heap while io_uring additionally
   tracks `24` libc-free internal timeouts in ctl slots; both paths must agree
   on one-shot/repeat semantics and on what "due" means at the poll boundary.
4. **Backend slot tables are interleaved with backend-agnostic state.** epoll,
   IOCP and io_uring fields share one flat block, making lifetime rules for
   pending ops and completions hard to audit across backends.

## loop 状态块字段布局与不透明句柄设计

The target layout is a **version-2 loop state block** of 512 bytes in the
loop arena. To avoid the absolute/relative offset confusion above, the
state block starts at arena offset 64 (arena bytes `[0..64)` are a fixed
arena header: magic, layout version, state size, opaque self handle and
reserved zero words). Every table access goes through the typed helpers
(`state_get_u64`/`state_set_u64` and `state_get_u32`/`state_set_u32`) with a
compile-time offset constant and a bounds assertion against `state_size`.
All fields are little-endian; `u64` fields are 8-byte aligned, and `u32`
pairs are packed into a single 8-byte aligned word.

| 绝对偏移 (arena) | 逻辑偏移 | 名称 | 宽度 | 语义 | 对齐 |
| --- | --- | --- | --- | --- | --- |
| 64 | 0 | `state_magic` | 8 | Fixed magic `4705779265580257104`, validated before any field access | 8 |
| 72 | 8 | `state_version` | 4 | Layout version (`2`) | 4 |
| 76 | 12 | `backend_tag` | 4 | `1` epoll, `2` IOCP, `3` io_uring, `0` invalid | 4 |
| 80 | 16 | `self_handle` | 8 | Full opaque loop handle, compared on validation | 8 |
| 88 | 24 | `backend_handle` | 8 | epoll fd, IOCP port handle or io_uring ring handle | 8 |
| 96 | 32 | `wake_handle` | 8 | eventfd (epoll/io_uring) or `0` (IOCP) | 8 |
| 104 | 40 | `stop_flag` | 4 | `1` after `loop_stop`/`loop_shutdown` | 4 |
| 108 | 44 | `lifecycle` | 4 | `0` running, `1` draining, `2` freed | 4 |
| 112 | 48 | `next_timer_id` | 8 | Monotonic timer id, starts at `1` | 8 |
| 120 | 56 | `next_op_seq` | 8 | Monotonic op sequence/id source, never `0` | 8 |
| 128 | 64 | `timer_table_handle` | 8 | `bytes` handle of the timer/wheel table (replaces heap handle) | 8 |
| 136 | 72 | `timer_count` | 4 | Live pending timers | 4 |
| 140 | 76 | `timer_capacity` | 4 | Timer slots allocated | 4 |
| 144 | 80 | `ready_offset` | 8 | Arena offset of the 16-byte ready entries | 8 |
| 152 | 88 | `ready_count` | 4 | Ready entries in current poll | 4 |
| 156 | 92 | `ready_capacity` | 4 | `128` | 4 |
| 160 | 96 | `ready_meta_offset` | 8 | Arena offset of 40-byte ready metadata records | 8 |
| 168 | 104 | `op_offset` | 8 | Arena offset of 96-byte op records | 8 |
| 176 | 112 | `op_capacity` | 4 | `64` initial, doubles to `16384` | 4 |
| 180 | 116 | `op_pending` | 4 | Ops in state `1` (pending) | 4 |
| 184 | 120 | `op_used` | 4 | High-water used op slot count | 4 |
| 188 | 124 | `reuse_head` | 4 | LIFO reuse list head, `slot + 1` encoded, `0` empty | 4 |
| 192 | 128 | `comp_offset` | 8 | Arena offset of the 40-byte completion queue | 8 |
| 200 | 136 | `comp_count` | 4 | Queued completion records | 4 |
| 204 | 140 | `comp_capacity` | 4 | `4096` | 4 |
| 208 | 144 | `reg_offset` | 8 | Arena offset of backend registration records | 8 |
| 216 | 152 | `pending_offset` | 8 | Arena offset of IOCP pending submissions | 8 |
| 224 | 160 | `recv_handle` | 8 | IOCP receive-data `bytes` handle | 8 |
| 232 | 168 | `pending_order` | 8 | IOCP delivery-order counter | 8 |
| 240 | 176 | `provider_requested` | 4 | `0` auto, `1` epoll, `2` IOCP, `3` io_uring | 4 |
| 244 | 180 | `provider_active` | 4 | Active provider id, same encoding | 4 |
| 248 | 184 | `fallback_errno` | 4 | Positive errno when requested backend fell back | 4 |
| 252 | 188 | `state_flags` | 4 | Bit 0 wake armed, bit 1 signal enabled, bit 2 chain table live | 4 |
| 256 | 192 | `ctl_offset` | 8 | Arena offset of the io_uring ctl block (`0` for other backends) | 8 |
| 264 | 200 | `uring_req_handle` | 8 | `bytes` handle of the 128 x 192-byte request table | 8 |
| 272 | 208 | `uring_req_capacity` | 4 | `128` | 4 |
| 276 | 212 | `uring_timeout_count` | 4 | Tracked internal timeouts, cap `24` | 4 |
| 280 | 216 | `uring_flags` | 8 | Ring option/active feature bits | 8 |
| 288 | 224 | `uring_opt_mask` | 8 | Requested/active Phase 2 feature mask | 8 |
| 296 | 232 | `uring_batch_size` | 4 | Batched submit/harvest size | 4 |
| 300 | 236 | `uring_fallback_reason` | 4 | Last setup/submit fallback reason | 4 |
| 304 | 240 | `uring_setup_fallbacks` | 8 | Setup fallback count | 8 |
| 312 | 248 | `uring_last_submit_errno` | 4 | Last submit failure errno | 4 |
| 316 | 252 | `uring_last_submit_reason` | 4 | Last submit fallback reason | 4 |
| 320 | 256 | `uring_file_ops` | 8 | Regular-file SQE operation counter | 8 |
| 328 | 264 | `uring_file_fallbacks` | 8 | Worker-pool fallback count | 8 |
| 336 | 272 | `uring_file_fallback_errno` | 4 | Last file fallback errno | 4 |
| 340 | 276 | `uring_file_fallback_reason` | 4 | Last file fallback reason (`1..9`) | 4 |
| 344 | 280 | `uring_fixed_slots_active` | 4 | Fixed-file table enabled flag | 4 |
| 348 | 284 | `uring_fixed_slots_used` | 4 | Occupied fixed-file slots (`0..64`) | 4 |
| 352 | 288 | `uring_file_probe_cache` | 8 | Bit 0 probed flag, bits 32..63 cached errno | 8 |
| 360 | 296 | `uring_chain_handle` | 8 | `bytes` handle of linked-chain state table | 8 |
| 368 | 304 | `post_read_fd` | 4 | Cross-thread post pipe read fd (`-1` if absent) | 4 |
| 372 | 308 | `post_write_fd` | 4 | Cross-thread post pipe write fd (`-1` if absent) | 4 |
| 376 | 312 | `signal_read_fd` | 4 | Signal self-pipe read fd (`-1` if absent) | 4 |
| 380 | 316 | `signal_write_fd` | 4 | Signal self-pipe write fd (`-1` if absent) | 4 |
| 384 | 320 | `post_drain_handle` | 8 | 4 KiB post-pipe drain `bytes` handle | 8 |
| 392 | 328 | `signal_drain_handle` | 8 | 1 KiB signal drain `bytes` handle | 8 |
| 400 | 336 | `loop_tag` | 8 | 32-bit mixed tag used for ready metadata validation | 8 |
| 408 | 344 | `provider_private_handle` | 8 | Backend-private handle (IOCP/key, future kqueue) | 8 |
| 416 | 352 | `timer_horizon_ns` | 8 | Cached earliest wheel deadline (0 if empty) | 8 |
| 424 | 360 | `timer_scan_budget` | 4 | Max timers fired per poll (`64`) | 4 |
| 428 | 364 | `op_expired_count` | 4 | Ops expired during the current poll | 4 |
| 432 | 368 | `timer_fired_total` | 8 | Cumulative timer fires | 8 |
| 440 | 376 | `op_completed_total` | 8 | Cumulative terminal completions | 8 |
| 448 | 384 | `op_cancelled_total` | 8 | Cumulative cancellations | 8 |
| 456 | 392 | `ready_overflow_total` | 8 | Ready entries dropped/coalesced due to 128 cap | 8 |
| 464 | 400 | `comp_overflow_total` | 8 | Backpressure events on the 4096 completion cap | 8 |
| 472 | 408 | `deferred_delivery_total` | 8 | io_uring deferred CQEs awaiting delivery | 8 |
| 480 | 416 | `generation` | 8 | Full slot generation (19 bits nonzero) | 8 |
| 488 | 424 | `free_list_next` | 4 | Reserved slot-link for a future handle table | 4 |
| 492 | 428 | `reserved_flags` | 4 | Must be zero; reads reject nonzero in debug validation | 4 |
| 496 | 432 | `created_ns` | 8 | `monotonic_ns()` at creation | 8 |
| 504 | 440 | `last_poll_ns` | 8 | `monotonic_ns()` at last poll start | 8 |
| 512..576 | 448..512 | `reserved` | 64 | Eight zero `u64` words reserved for forward-compatible fields | 8 |

**Opaque handle design (target).** A public loop handle stays an `i64` with
bit 63 clear, and callers must treat it as opaque: they never decode an
address, index or generation. The target encoding is:

```
bits  0..3   generation low nibble          (nonzero component)
bits  4..9   loop slot index 0..63          (6 bits, capacity 64)
bits 10..47  process table cookie           (38-bit nonzero identity tag)
bits 48..62  generation high bits 4..22     (19-bit nonzero generation)
bit  63      0
```

`slot = (h >> 4) & 0x3f`, `cookie = (h >> 10) & ((1 << 38) - 1)`,
`gen = (h & 0xf) | (((h >> 48) & 0x7ffff) << 4)`. Validation is:
handle `> 0`; `slot < 64`; table cookie matches the process-wide cookie
(initialized once from `monotonic_ns()` and a build-independent mixing constant
in `loop_table_init`); slot state is live; slot generation equals decoded
`gen`; then the arena header magic, `state_version` and `self_handle` match.
`loop_free` clears the slot generation entry and marks the slot reusable only
after the arena is freed, so a stale handle never validates. During the Phase 1
compatibility window, `loop_encode`/`loop_arena` keep the current arena-address
encoding behind the same validation entry point; the handle format is
internal state, not part of [STABLE_API.md](STABLE_API.md).

**Boundary (ffi/unsafe).** No new FFI or C/C++ engine code is introduced: all
state lives in AnLang `bytes` buffers and syscall wrappers remain thin `std.os`
imports from AnLangCode. Raw `bytes.load_u64_le_unchecked` /
`bytes.store_u64_le_unchecked` calls are the only "unsafe" operations; they are
confined to the state access helpers (current `load_field`/`store_field`,
`src/anio.anl:176-185`), which must first run `valid_loop`/`state_bounds_check`.
New code must not call unchecked loads directly outside those helpers, and no
new `ffi` imports are added for state, timers, handles or uring slots.

## 多 loop 句柄表与容量上限

The process-wide handle table is a single AnLang `bytes` buffer allocated
lazily by `loop_table_init()`: `64` slots x `64` bytes = 4096 bytes. Each slot
contains: cookie/generation metadata (`u64` handle word, `u32` slot state:
`0` free, `1` live, `2` releasing; `u32` free next), the arena base (`i64`),
state-block pointer (`i64`), backend tag (`u32`) and reserved padding. The
table itself is not exported and is protected only by the same rule as loop
mutation (creation/free are serialized by the caller or worker-thread
lifecycle; `valid_loop` reads are lock-free on the loop thread).

- **Capacity cap**: `ANIO_MAX_LOOPS = 64` simultaneously live loops per
  process. The cap covers epoll, IOCP and io_uring loops uniformly and is
  counted at slot allocation in `loop_new`.
- **Over-capacity error**: when all 64 slots are live, `loop_new` returns
  `0` and sets the thread errno to `EMFILE` (the same positive errno value
  used for fd-table exhaustion; Linux `24`, Windows `WSAEMFILE` mapping in the
  thin `std.os` wrapper). No arena is allocated and no slot is reserved. A new
  query `loop_table_capacity()` returns `64`; `loop_table_live_count()` returns
  the current live count (both additive exports, documented in
  [API.md](API.md) when implemented).
- **Invalid/forged/stale handle error**: every public API that takes a loop
  returns the existing sentinel (`0` for constructors/ids, `false` for
  booleans, `-1` where documented, no-op for `loop_free`) and any operation
  that sets errno sets `EINVAL`; `poll` on an invalid handle returns `0`, not
  `-1`, preserving the current contract in `src/anio.anl:4429-4431`.
- **Handle encoding**: as specified in the previous section. Slots are reused
  with a new 19-bit generation; generation `0` is never issued. `slot + 1`
  encoding is 1-based only inside the free list, never in the public handle.
- **Threading**: one loop is owned by one thread for mutation; a handle posted
  to another thread must still validate against the table cookie and
  generation on the owning loop thread. The table is allocated before the
  first `loop_new` succeeds, so a failed table allocation also returns `0`
  with `ENOMEM`.

## timer wheel / 到期扫描与 epoll/io_uring 双后端一致性

The target timer store replaces the flat 24-byte binary-heap records with a
**tickless hierarchical timing wheel** backed by a `bytes` timer table. The
public API (`timer_start`, `timer_stop`, `timer_count`, timer ready events
with `events=8` and `token=id`) is unchanged.

- **Timer record (32 bytes)**: `id` (`u64`), `deadline_ns` (`u64`, earliest
  absolute monotonic deadline), `repeat_ns` (`u64`, `0` for one-shot), and a
  packed `u32` control word (`next`/`prev` indices into the timer table,
  `level` 0..5, bucket 0..63, state). `next == 0` is the end sentinel, with
  timer slots 1-based like the op reuse list.
- **Wheel geometry**: 6 levels x 64 buckets, level-0 tick = 1 ms. Level `k`
  covers `64^k` ticks: level 0 = 1 ms, level 1 = 64 ms, level 2 = 4.096 s,
  level 3 = 262.144 s, level 4 = 4.66 h, level 5 = 12.4 days. Deadlines beyond
  level-5 horizon are clamped into level 5 and re-bucketed as levels advance
  (coarse-to-fine cascade), preserving exact `deadline_ns` in the record.
  Bucket granularity affects only how early a bucket is visited, never whether
  a timer fires early: `fire_due` checks `deadline_ns <= now` before firing.
- **Insert/cancel**: insert computes the highest differing bit between
  `deadline_ns` and `now_ns` to choose the level and bucket in O(1)
  amortized; `timer_stop` unlinks in O(1) via `prev`/`next`; capacity doubles
  by copying records and rebuilding bucket links (peak capacity retained,
  matching current reuse behaviour). Ids start at `1`; `timer_count` returns
  live timers only.
- **Expiry scan**: each `poll` calls `timer_advance(now_ns)` once after the
  backend wait and before collecting I/O; it cascades due buckets into lower
  levels, then fires due level-0 (and overflow) timers up to the
  `timer_scan_budget` of 64 per poll. A repeating timer fires at most once per
  poll and is reinserted at `now_ns + repeat_ns`. A zero-delay timer is stored
  with `deadline_ns = 0` and fires on the next poll without a clock read at
  `timer_start`, preserving current behaviour.
- **Backend consistency**: epoll and io_uring share the same wheel, the same
  `timer_advance`/`fire_due` code and the same `compute_wait` derivation. The
  wait timeout passed to `epoll_wait` or `io_uring_enter` is
  `min(caller_timeout_ms, ceil((earliest_timer_or_op_deadline - now)/1e6))`,
  clamped to at least 0, with `-1` meaning infinite. On io_uring, internal
  wait timeouts (whichever timer/op deadline is earliest) are still submitted
  as tracked requests (`uring_timeout_add`, `src/anio.anl:3766`) to wake the
  ring, but their CQE is only a wake hint: authoritative expiry is computed by
  the common `timer_advance`/`op_expire_due` path so epoll and io_uring produce
  identical ready/completion/error sequences for the same deadline schedule.
  A timeout CQE must not double-fire or double-complete; the request slot is
  marked consumed before delivery, and deferred deliveries are drained in
  `uring_drain_deferred` (`src/anio.anl:3815`) in stable sequence order.
- **Invariants**: (1) no timer fires before `deadline_ns`; (2) due timers fire
  within one poll after becoming due (subject to the 64-per-poll budget, which
  is carried to the next iteration in priority order); (3) epoll, io_uring and
  IOCP expose identical `ready_token`/`ready_events` for the same schedule.

## pending op 与 completion 生命周期

Op records stay 96 bytes in a 64-to-16384-slot table with the LIFO reuse list
(`reuse_head`, `slot + 1` encoded), allocated by `op_begin` (`src/anio.anl:2651`)
and completed by `op_finish_slot` (`src/anio.anl:2493`) / `op_finish`
(`src/anio.anl:2717`). Internal lifecycle substates are explicit; the public
`op_state` values remain `0` free/unknown, `1` pending, `2` completed,
`3` cancelled.

1. **Allocate**: `op_begin(loop, kind, token, timeout_ms)` takes a slot from
   `reuse_head` or extends `op_used`, zeros the record, assigns a nonzero
   `op_id` from `next_op_seq`, records `kind`, `token`, `deadline_ns =
   now + timeout_ms` (0 = no deadline), sets public state `1`, increments
   `op_pending`, and returns `op_id`. Capacity exhaustion beyond 16384 slots
   returns `0` with `EMFILE`.
2. **Submit**: the caller registers interest or submits work. epoll:
   `add_fd` binds the fd to the op token; IOCP: a pending-submission record
   advances to in-flight, then stale/cancelled awaiting drain, then harvested
   awaiting queue space; io_uring: `uring_begin_op` (`src/anio.anl:4791`)
   allocates a request slot (128 cap) carrying `op_id` and a request
   generation in `user_data`, and the SQE is queued or submitted. A failed
   submission rolls back to cancelled/cleanup and frees owned aux buffers.
   Aux fields remain `aux0` fd, `aux1` owned buffer handle, `aux2`
   argument/offset, `aux3` action code (`1..6`); `op_set_aux`
   (`src/anio.anl:2882`) writes them before the op becomes visible to any
   completion path.
3. **Terminal transition**: completion, error, deadline expiry and
   cancellation are serialized on the loop thread. The first terminal
   transition wins: if a completion was harvested, a later `op_cancel` is a
   no-op returning `false`; if cancellation won first, a later CQE/ready
   event is dropped by matching `op_id` plus token/generation. On terminal
   transition the loop unregisters the fd (`remove_fd`), releases any io_uring
   request slot, frees owned aux buffers, writes `result` and `error`, sets
   public state `2` or `3`, decrements `op_pending`, increments the relevant
   cumulative counter, and appends a 40-byte completion record
   (`op_id`, `token`, `kind`, `result`, `error`) to the fixed 4096-entry FIFO
   completion queue.
4. **Backpressure**: if the completion queue is full (`comp_count == 4096`),
   the op stays terminal in its table slot but its completion record is held
   in a reserved deferred-delivery marker (op record flags bit) and
   `comp_overflow_total` is incremented; the slot is not returned to
   `reuse_head` until the record is enqueued. `op_take_completion`/completion
   reads drain in FIFO order; `take_result`/`op_response` remove the record.
   No terminal op is ever prematurely reused, preventing op_id/token aliasing.
5. **Cancel and shutdown**: `op_cancel` (`src/anio.anl:2729`) transitions
   pending -> cancelled, unregisters backend interest, issues
   `IORING_OP_ASYNC_CANCEL` on io_uring when available (falling back to
   dead-letter of the request slot until its CQE drains), marks IOCP pending
   records stale, and returns `true`; unknown/terminal/free slots return
   `false`. `loop_shutdown` (`src/anio.anl:2773`) cancels all pending ops,
   clears the timer wheel, sets the stop flag, resets ready counters and wakes
   a blocked poll, returning the cancelled count. `loop_free` (`src/anio.anl:1746`)
   marks the loop stopped first so racing posts reject, then frees all tables
   and the arena exactly once.
6. **Ready/completion visibility**: ready events are transient per poll
   (max 128 entries); completions are queued records (max 4096). An op with a
   synchronous action completion may produce both a ready entry (if I/O
   readiness is reported) and a completion record; both are keyed by the same
   `op_id` and validated against the loop tag before use.

## dns-cache-test io_uring abort：已知现象、代码位置推测与修复方案

**Known symptom (baseline, from `main` at `65c05c5`).** `make dns-cache-test`
under the io_uring backend in interpreter mode aborts with the raw AnLang
evaluation error:

```
E_CONTROL_FLOW [EVAL] at 96167:11: program aborted
```

This run was not repeated in this specification slice (`未重跑，原始行为见
main 当前失败行 E_CONTROL_FLOW [EVAL] at 96167:11`). No diagnostic scripts
were created and the engine source was not modified. The epoll baseline for
the same cache smoke test is the one tracked by `make dns-cache-test`; the
test entry point is [`tests/anio_dns_cache_smoke.py`](../tests/anio_dns_cache_smoke.py)
and the cache/resolver code is in [`src/anio_dns.anl`](../src/anio_dns.anl).

**Code-position hypotheses (unverified until reproduced).** `resolve_with_cache`
ultimately calls `submit_query` (`src/anio_dns.anl:2027`), which uses
`op_begin`, `add_fd` (`src/anio_dns.anl:2076`), `op_set_aux`
(`src/anio_dns.anl:2083`) and `finish_or_fail` on an op-model deadline; the
blocking helper polls via `poll` (`src/anio_dns.anl:2192`). On an io_uring
loop this path intersects with the loop state block fields for pending ops and
uring request slots (`src/anio.anl:4791`, `src/anio.anl:1023`). Candidate
causes, in order of plausibility:

1. **AnLang control-flow defect on a rare interpreter path**, not a crash in
   a syscall: `E_CONTROL_FLOW [EVAL]` is an AnLang VM/evaluator error raised
   at a bytecode offset, so the most likely source is a function shape
   reached only by the cache + io_uring combination (for example the nested
   conditionals in `submit_query`/`finish_or_fail` or the generated smoke
   harness) hitting an evaluator/codegen control-flow check. The offset
   `96167:11` should be mapped back to the generated program once reproduced.
2. **Op/request slot state collision**: DNS query ops use action code `5`
   with a loop-owned connected UDP socket; on io_uring, a stale request-slot
   or timeout record reading zeroed/garbage op fields could send the action
   dispatcher down an unexpected branch (and then abort at a control-flow
   merge). This would be consistent with the abort appearing only with the
   io_uring backend.
3. **Cleanup-path return after `add_fd`/`op_set_aux` failure**: failure
   rollback paths in `submit_query` (`src/anio_dns.anl:2047-2089`) contain
   nested `if`/`return` blocks; an existing control-flow imbalance there
   would be hit only when the io_uring setup path returns a different error
   sequence than epoll.

**Fix plan (future slice, not executed here).**

- Reproduce narrowly: run the cache smoke in interpreter + native with
  `ANIO_BACKEND=io_uring` and `ANIO_BACKEND=epoll`, and map bytecode offset
  `96167:11` to the AnLang source function using the compiler's location
  metadata; confirm whether the epoll path passes and whether the abort occurs
  before or after the first `poll`.
- If the offset maps to an evaluator/codegen defect, split the affected
  helper into smaller functions and add a focused regression program to
  `tests/anio_dns_cache_smoke.py` (or a dedicated smoke) that exercises the
  exact op/action-5 sequence; report the compiler defect upstream rather than
  working around it in `src/anio.anl`.
- If the offset maps to loop/op state, fix the ownership/lifecycle bug under
  this specification (validated state access, explicit pending substate,
  request slot generation check) and add a regression assertion that the
  DNS query completes or times out with `state 2`, `error == 110` on timeout,
  and no leaked fd/buffer across repeated cache lookups on both epoll and
  io_uring.
- Gate: `make dns-cache-test` must exit `0` in interpreter and native on both
  backends before this item is marked resolved; until then it stays on the
  blocked list in [ROADMAP.md](ROADMAP.md) and is not claimed in evidence.

## 迁移阶段拆分与回归门禁

Each phase is a separate change with its own gate; phases must keep
interpreter/native parity and must not weaken existing assertions. The
existing smoke scripts already run both modes, so the listed `make` targets
cover both unless noted.

| Phase | Change | Regression gate (`make` targets) |
| --- | --- | --- |
| P0 (this slice) | Add this specification, the spec smoke test and doc pointers; no engine change | `make loop-state-spec-test`, `make test` |
| P1 | Introduce typed state accessors and the 512-byte v2 field table behind the current 384-byte compatibility layout; remove stale offset comments and bounds-check every field access | `make test`, `make mem-test`, `make negative-matrix-test`, `make parity-fuzz-test` |
| P2 | Add the 64-slot multi-loop handle table, opaque handle encoding behind one validation entry point, `EMFILE` at capacity and invalid-handle `EINVAL` rules | `make test`, `make mem-test`, `make negative-matrix-test`, `make net-advanced-test`, `make uring-test` |
| P3 | Replace the timer min-heap with the hierarchical timing wheel and shared `timer_advance`/`fire_due`; wire io_uring timeout wake hints to the shared expiry path | `make test`, `make op-test`, `make op-tcp-test`, `make uring-test`, `make uring-opt-test`, `make uring-file-test`, `make parity-fuzz-test` |
| P4 | Normalize pending-op substates, completion backpressure and terminal-transition rules across epoll/IOCP/io_uring; make completion/op_id reuse explicit | `make op-test`, `make op-tcp-test`, `make dns-test`, `make net-advanced-test`, `make uring-test`, `make uring-multishot-test`, `make uring-link-test`, `make parity-fuzz-test` |
| P5 | Resolve the `dns-cache-test` io_uring abort per the plan above and unblock it | `make dns-cache-test`, `make dns-test`, `make uring-test`, `make parity-fuzz-test`, `make negative-matrix-test` |

Additional cross-cutting gates: after any engine phase run `make file-test`,
`make uring-file-fixed-test`, `make signal-wakeup-test` and
`make iocp-test` (IOCP is interpreter/VM-limited; label Windows native as
unverified until VM evidence is recorded). Any performance claim requires
reproducible `bench/` files and Phase 1 parity evidence per
[ROADMAP.md](ROADMAP.md) and [BENCHMARKS.md](BENCHMARKS.md).

## 风险与非目标

**Risks.**

- **Handle/state ABI churn**: moving from arena-address handles to table
  slots touches every validation path; a missed `valid_loop` call could turn
  a stale handle into an unchecked access. Mitigate with a single validation
  helper, `state_bounds_check`, and negative-handle tests in every phase.
- **Generation/ABA**: slot reuse requires a nonzero 19-bit generation; low
  entropy generation could collide after many create/free cycles. Mix
  `monotonic_ns()` with slot index and reject generation `0`.
- **Timer semantic drift**: bucket granularity and io_uring wake-hint CQEs
  can double-fire, reorder or delay timers relative to epoll. Mitigate by
  keeping one shared scan path and asserting identical ready/completion
  digests in `parity-fuzz-test`.
- **Completion backpressure**: holding terminal ops until completion-queue
  space exists must not block `loop_shutdown`/`loop_free` or leak owned
  buffers; shutdown must drain/defer deterministically.
- **Backend/OS coverage**: kqueue, macOS/BSD and Windows native codegen are
  unverified and must remain labelled unknown; IOCP is covered only to the
  extent of its existing smoke and archived VM evidence.
- **Boundary discipline**: raw unchecked `bytes` loads and any future syscall
  additions must stay behind the `std.os`/state-helper boundary; no C/C++
  engine code and no new `ffi` surface for loop state.

**Non-goals for this slice and the listed phases.**

- No change to `src/anio.anl` engine behaviour in this specification-only
  slice; no fix or reproduction of the `dns-cache-test` abort here.
- No C/C++ engine implementation, no new AnLangCode syscall primitives, no
  C `malloc` or exported raw pointers.
- No kqueue implementation, no new public callback API, and no Phase 2
  throughput/latency target claim.
- No guarantee of kernel-direct completion for all regular-file ops beyond
  the existing documented fallback paths.
- No new temporary/debug artifacts in the repository; all evidence must be
  reproducible from tracked tests and `make` targets.
