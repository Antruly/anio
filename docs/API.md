# API overview

Normative stable surface and versioning rules: [STABLE_API.md](STABLE_API.md).

Authoritative AnLang module: `src/anio.anl` (module `anio`). It imports the
syscall wrappers from `std.os` (AnLangCode). API is polling/event-iteration
based until AnLang gains first-class closures.

## Types and conventions

- Loop handle: `i64` returned by `loop_new()` (0 invalid).
- Timer id: positive `i64`.
- Event mask: `u32` bits — 1 read, 2 write, 4 error/hangup, 8 timer.
- Reserved token 0 is used internally by the wakeup eventfd and is never
  returned in ready events.

## Functions

| Function | Description |
| --- | --- |
| `loop_new() -> i64` | Create a loop (epoll, wakeup eventfd, heap and ready buffers). 0 on failure. |
| `loop_free(loop i64) -> unit` | Release fds and heap/ready buffers. Safe on 0/freed loop (marks state as tombstone). |
| `loop_stop(loop i64) -> unit` | Set stop flag and signal the wakeup eventfd. |
| `loop_stopped(loop i64) -> bool` | Query stop flag. |
| `timer_start(loop i64, delay_ms u64, repeat_ms u64) -> i64` | Schedule timer; `repeat_ms == 0` is one-shot. Returns id, 0 on failure/stopped. |
| `timer_stop(loop i64, id i64) -> bool` | Cancel a pending timer. |
| `timer_count(loop i64) -> i64` | Pending timer count. |
| `poll(loop i64, timeout_ms i64) -> i64` | One loop iteration. `timeout_ms` < 0 waits for I/O/wakeup, 0 non-blocking, > 0 max wait. Returns ready count or -1 on syscall error. |
| `ready_count(loop i64) -> i64` | Events stored by the last poll. |
| `ready_token(loop i64, index u64) -> u64` | Event token (timer id for timers, user token for I/O); 0 out of range. |
| `ready_events(loop i64, index u64) -> u32` | Event mask; 0 out of range. |
| `add_fd(loop i64, fd i64, events u32, token u64) -> bool` | Register `fd` with mask `events` (1 read, 2 write) and nonzero `token`. Rejects invalid loops, negative fds, zero token (reserved for wakeup) and zero mask. |
| `event_read() -> u32` | 1 |
| `event_write() -> u32` | 2 |
| `event_error() -> u32` | 4 |
| `event_timer() -> u32` | 8 |
| `remove_fd(loop i64, fd i64) -> bool` | Unregister `fd` from the loop. False on invalid loop/fd or epoll error. |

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

## `std.os` primitives used (AnLangCode)

`epoll_create`, `epoll_add`, `epoll_mod`, `epoll_del`, `epoll_wait`,
`epoll_event_token`, `epoll_event_events`, `eventfd_create`, `eventfd_signal`,
`eventfd_drain`, `fd_close`, `fd_set_nonblock`, `errno`, plus constants
`read_event`/`write_event`/`error_event`. TCP helpers also use
`socket_stream`, `set_reuseaddr`, `bind_v4`, `listen`, `accept`,
`local_port`, `connect_v4`, `socket_error`, `send`, `recv`, `shutdown`.
They validate fds and preserve errno; epoll ready events are thread-local in
the runtime.

## Planned Phase 1 surface

- Higher-level TCP read/write/shutdown/close with cancellation and handles on top
  of the raw `anio.tcp` helpers.
- UDP bind/send/recv, pipe/Unix sockets, async filesystem operations, DNS.
- Higher-level callback API once AnLang has first-class function values; the
  standard library coroutine scheduler wraps the polling API in the meantime.
