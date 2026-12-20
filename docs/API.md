# API overview

The authoritative declarations are in `include/anio/anio.h`. This document
describes the intended shape of the API across Phase 1; unimplemented functions
are added behind the same conventions when their backend lands.

## Core types

- `anio_loop_t` — single-threaded event loop; created with `anio_loop_create(backend)`.
- `anio_handle_t` — opaque handle for timers, sockets, pipes, files, DNS and
  other operations. Handles are owned by the loop that created them.
- `anio_buf_t { char *base; size_t len; }` — caller-owned byte buffer.
- All functions return `ANIO_OK` or a negative `ANIO_ERR_*` code; operations
  that can fail asynchronously report the error in callbacks.

## Backend selection

`anio_backend_name()` / `anio_loop_backend_name()` / `anio_loop_backend()` report
the compiled/selected backend. `ANIO_BACKEND_AUTO` prefers the best engine on the
running platform and falls back without failing loop creation where a baseline
exists.

## Timers

`anio_timer_start(loop, timeout_ms, repeat_ms, cb, userdata)` returns a handle
(one-shot when `repeat_ms == 0`), `anio_timer_stop(handle)` cancels it. Callbacks
run on the loop thread. Cancellation from inside a callback is safe.

## Planned Phase 1 surface (added as backends land)

- TCP: `anio_tcp_listen`, `anio_tcp_accept`, `anio_tcp_connect`,
  `anio_read_start`/`anio_read_stop`, `anio_write`, `anio_shutdown`,
  `anio_close`.
- UDP: `anio_udp_bind`, `anio_udp_send`, `anio_udp_recv_start`.
- Pipes/Unix sockets: `anio_pipe`, `anio_unix_connect`, `anio_unix_listen`.
- Filesystem: `anio_fs_open`, `anio_fs_read`, `anio_fs_write`, `anio_fs_stat`,
  `anio_fs_rename`, `anio_fs_unlink` (completion-based, loop thread never blocks).
- DNS: `anio_getaddrinfo`, `anio_freeaddrinfo` (bounded worker pool).
- Cancellation: `anio_cancel(handle)`; cancellation callbacks always fire exactly
  once with `ANIO_ERR(CANCELLED)`.
- Thread pool: `anio_loop_set_workers(loop, n)` bounds fallback workers.

## C ABI rules

1. Never expose C++ types, exceptions or `std::` objects across the boundary.
2. Handles are opaque; invalid/double closes return an error and are tested.
3. Every buffer has an explicit length and bounds; no hidden NUL assumptions.
4. Callbacks run only on the loop thread; cross-thread calls use explicit
   `anio_loop_wakeup` / thread-safe submission functions.
5. Release builds keep assertions as explicit error returns.
