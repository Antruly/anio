# IOCP (Windows) backend slice

Status: **implemented in pure AnLang and verified on the local Windows 10 VM
through the interpreter (`anlangc run`)**. Windows native code generation
(`anlangc build`) is still unported in AnLangCode, so there is no native-mode
evidence on Windows yet; Linux epoll interpreter/native parity remains green.

This document describes the IOCP backend architecture, completion-port
lifecycle, overlapped operation model, wakeup, socket/file mapping, the
`std.os` primitives required from AnLangCode, known limits and the test
matrix. See [REFERENCE_IMPLS.md](REFERENCE_IMPLS.md) for the libuv/Asio design
guidance and [ARCHITECTURE.md](ARCHITECTURE.md) for the shared loop layout.

## 1. Architecture

`src/anio.anl` keeps the same public polling/op API on both backends. The loop
state is a 256-byte little-endian `u64` block in the loop's `std.mem` arena
(see [ARCHITECTURE.md](ARCHITECTURE.md)); `backend_tag` at offset 152 selects
the backend:

- `1` — Linux epoll + eventfd (unchanged behavior);
- `2` — Windows IOCP completion port (`CreateIoCompletionPort`,
  `GetQueuedCompletionStatusEx`).

`loop_new()` first tries `epoll_create`; when it fails with `errno == ENOSYS`
(AnLangCode's non-Linux stub), it creates the IOCP backend with
`iocp_create(0)`. `loop_backend(loop)` reports `1`/`2`, `0` for invalid/freed
loops. `loop_free` dispatches on the tag, closes the backend and releases the
loop arena (state block and tables); stale handles are rejected via the
generation-tagged handle self-check and `bytes.is_live` without retaining
tombstones on either backend.

IOCP-only state is three arena-backed tables plus one AnLang `bytes` receive
buffer allocated in `loop_new`:

- **registrations** (64 slots x 32 bytes): `fd`, `token`, `events`, `active`;
- **pending submissions** (64 slots x 96 bytes): `fd`, `op_id`, `kind`,
  `token`, `state` (`1` in-flight, `2` stale/cancelled waiting for the kernel
  completion to drain, `3` harvested and waiting for completion-queue space),
  `result`, `error`, `data_off`, `data_len`, `order`;
- **receive data** (starts at 4 KiB, length 0): bytes copied from completed
  recv requests for the current poll's ready entries (`ready_data`);
- **ready metadata** (128 slots x 40 bytes, handle at header offset 192):
  `result`, `error`, `op_id`, `data_off`, `data_len` parallel to the ready
  entries.

Ready entries keep the shared 16-byte layout (`token`, `events`); IOCP
completion metadata lives in the parallel ready-metadata buffer and is zero
for timer/epoll entries. This preserves ready ordering (due timers first, then
I/O), the 128-entry cap and the common ready layout on both backends. `poll` on
IOCP performs no allocation after loop creation, except growing the
received-data buffer when larger payloads are appended.

Operation integration: every native submission starts with `op_begin` and
stores its op id in the pending table. Completions harvest through the same
`op_finish` path, appending to the fixed 4096-record completion queue with
`result`/`error`, and also emit a ready entry carrying the operation token and
`event_read`/`event_write`/`event_error` plus `result`/`error`/`op_id`.
`op_cancel`, deadline expiry and `remove_fd` on an in-flight request mark the
pending record stale and call `iocp_cancel(fd)` (`CancelIoEx`); the resulting
`ECANCELED` completion drains the runtime request without appending a
completion or ready event. Late/stale completions are ignored deterministically
(never double-completed). If the completion queue is full when a completion is
harvested, the pending record enters state `3` with its result/error/data
offset preserved, `poll` uses a zero wait while state `3` exists, and
`drain_pending_harvest` delivers records in harvest order once the caller
clears completions.

## 2. Completion port lifecycle

- **Create**: `loop_new` calls `std.os.iocp_create(0)`. AnLangCode allocates a
  bounded 64-slot generation handle for a `CreateIoCompletionPort(
  INVALID_HANDLE_VALUE, NULL, 0, concurrency)` port. No wake eventfd/socket is
  created on Windows.
- **Associate**: `add_fd(loop, fd, events, token)` resolves the AnLang handle
  through the Windows handle table and calls `iocp_associate(iocp, fd, fd)` so
  the completion key is the AnLang fd value itself. The loop records the token,
  interest bits and active state in its registration table; duplicate
  registration, token `0`, events `0`, negative fd or associate failure return
  `false`. `remove_fd` drops the registration (unknown fd returns `false`) and
  cancels any pending operation on that fd; the underlying handle stays
  associated with the port but produces no events once stale.
- **Wait / harvest**: `poll` computes the timeout from timers and operation
  deadlines and calls `iocp_wait(iocp, wait_ms)` (blocking `-1`, polling `0`,
  bounded `> 0`). The runtime fills a per-thread 64-entry batch and exposes
  `key`=completion key, `bytes`=transferred count, `status`=mapped AnLang
  errno (`0` success), `token`=runtime request token (`0` for posted/foreign
  packets), plus accept fd and recv data accessors. `collect_iocp` only accepts
  entries with a nonzero runtime token that match a live pending record; posted
  wake packets (token `0`) and stale entries are ignored. Event mapping:
  success recv/accept → `event_read` (1) with result = bytes/new fd; success
  send/connect → `event_write` (2) with result = bytes/0; any nonzero status or
  failed accept → `event_error` (4); 0-byte recv is EOF with `event_read`.
- **Close**: `loop_free` cancels pending requests on tracked fds, drains a few
  non-blocking `iocp_wait(0)` batches to let the runtime release request
  buffers, calls `iocp_close` (`CloseHandle` on the port only), frees the
  timer heap and receive-data buffer and releases the loop arena. Associated
  caller-owned
  sockets/files are never closed by `loop_free`; the caller closes them with
  `fd_close`/`anio.tcp.close`. A port handle is never closed while it holds
  live loop references, and repeated `loop_free` is a no-op.
- **Runtime bounds**: AnLangCode's Windows handle table and IOCP port table are
  64 slots each, and its overlapped request table is 256 slots; a batch returns
  at most 64 completions. Exhaustion reports `EMFILE`.

## 3. Overlapped operations

The public submission helpers are purely AnLang policy on top of the thin
`std.os` overlapped wrappers. Operation kinds are fixed:

| Kind | Function | Submission | Success result |
|---|---|---|---|
| 1 | `submit_recv(loop, fd, max_len, token, deadline_ms)` | `WSARecv` with runtime-owned buffer, 1..16 MiB | bytes received; data via `ready_data` |
| 2 | `submit_send(loop, fd, data, token, deadline_ms)` | `WSASend`, data copied to runtime-owned buffer, non-empty | bytes transferred (partial writes reported; caller resubmits remainder) |
| 3 | `submit_accept(loop, fd, token, deadline_ms)` | `AcceptEx` on listening socket, new `WSA_FLAG_OVERLAPPED` socket | new AnLang fd (caller must `add_fd` it to receive completions) |
| 4 | `submit_connect(loop, fd, ip, port, token, deadline_ms)` | `ConnectEx` (socket must be bound by caller) | 0 (connect failure is `event_error` with mapped errno) |

Each returns the positive operation id from `op_begin` or `-1`. Preconditions:
IOCP backend, `fd >= 0` registered via `add_fd` with the matching interest bit
(recv/accept require read bit 1, send/connect require write bit 2), no other
live pending submission on the same fd (one in-flight submission per fd in
this slice), free pending slot and successful `op_begin`. Validation or
submission failure rolls back the pending record and cancels the just-begun op
so `op_pending_count` and later submissions are unaffected, and preserves the
`std.os` errno (for example `EINVAL` for bad IP/port, `max_len == 0`/too large,
empty send data or unbound ConnectEx socket). On the epoll backend all four
return `-1` without touching pending state.

Observation: after `poll`, completed operations appear both in the completion
queue (`completion_op/token/kind/result/error`) and as ready entries
(`ready_token/events/result/error/op/data`). `ready_data` returns an
independent string copy from the loop-owned receive buffer and is valid until
the next `poll` (unless deferred state-3 records keep the buffer alive).
Deadlines use the shared op timer/clock logic; an expired submission produces
one completion with `error == err_timeout()` (110) and no ready event, and the
in-flight kernel request is cancelled/stale-drained.

## 4. Wakeup via PostQueuedCompletionStatus

Windows has no eventfd. `loop_wake(loop)`—and `loop_stop(loop)`, which sets the
stop flag first and then calls `loop_wake`—posts a completion packet with
`key = 0`, `bytes = 0`, `lpOverlapped = NULL` through
`std.os.iocp_post`, i.e. `PostQueuedCompletionStatus(port, 0, 0, NULL)`.
`GetQueuedCompletionStatusEx` returns it promptly with completion key `0`,
token `0`, status `0`. `collect_iocp` skips all token-`0` entries, so the wake
packet is consumed without producing a ready event, exactly matching the
reserved token-`0` eventfd wakeup on epoll. `poll` returns the ready count
(usually `0` if nothing else is ready). `loop_stop`'s post wakes a blocked
`poll` cross-thread and the stopped check then clears ready state and returns
`0`. `loop_wake` is also usable as a non-stopping cross-thread wakeup.

## 5. Socket and file mapping

- **Sockets**: all `std.os` Windows sockets are registered in the runtime's
  bounded handle table (32-bit positive generation/slot encoding), which is
  what `iocp_associate` and the overlapped submit wrappers resolve; raw
  `SOCKET`/`HANDLE` values are never exposed. `add_fd` accepts normal stream
  sockets (`socket_stream`/`accept`/`listen`), associates them with the port
  using the fd as completion key, and stores the caller token/events. Accepted
  sockets from `AcceptEx` are registered in the same handle table and returned
  as AnLang fds; they are not auto-associated with the loop until the caller
  calls `add_fd`. `Dotted-quad IPv4 parsing and `SO_UPDATE_ACCEPT_
  CONTEXT`/`SO_UPDATE_CONNECT_CONTEXT` are handled inside the thin runtime.
- **Files**: `std.os.iocp_associate` resolves file handles from the same table
  (kind 1 files, kind 2 sockets), and `add_fd`/`remove_fd` therefore work for
  file handles at the association/registration level. However, this slice has
  no overlapped file read/write wrappers (`ReadFile`/`WriteFile` with
  `OVERLAPPED`) in `std.os`, and existing `file_open_*` handles are opened for
  synchronous I/O. File completion semantics through IOCP are therefore
  **not implemented or verified** yet; callers must not expect file readiness
  from `add_fd`. This is an explicit boundary documented in the primitive list
  below.
- **Handle ownership/close**: `loop_free` never closes caller sockets/files.
  The runtime closes sockets created for failed `AcceptEx` harvests, and
  `iocp_cancel` cancels pending I/O on a handle but does not close it. File
  handles and sockets share the 64-slot Windows handle table, so concurrent
  handles are bounded in this slice.
- **Single-threaded rule**: only the loop thread mutates loop/pending tables.
  `loop_wake`/`loop_stop` post packets (thread-safe at the OS level); there is
  no thread-safe submission queue yet.

## 6. AnLang `std.os` primitives needed

Implemented Windows primitives used by this backend (all are thin wrappers in
AnLangCode; non-Windows builds compile ENOSYS stubs and keep Linux behavior):
`iocp_create`, `iocp_associate`, `iocp_wait`, `iocp_event_key`,
`iocp_event_bytes`, `iocp_event_status`, `iocp_event_token`, `iocp_close`,
`iocp_overlapped_recv`, `iocp_overlapped_send`, `iocp_overlapped_accept`,
`iocp_overlapped_connect`, `iocp_event_fd`, `iocp_recv_data`. The slice also
adds two thin primitives that the landed Windows port lacked and that the
wakeup/cancel design requires:

- `os.iocp_post(iocp i64, key u64, bytes u64) -> bool` — wraps
  `PostQueuedCompletionStatus(port, bytes, key, NULL)`; 32-bit `bytes` range
  check, handle-table validation, error mapping and ENOSYS stub.
- `os.iocp_cancel(handle i64) -> bool` — wraps `CancelIoEx(handle, NULL)` on a
  resolved socket/file handle; `ERROR_NOT_FOUND` maps to `ENOENT`; ENOSYS
  stub.

These additions were developed on AnLangCode branch `feat/iocp-primitives`
(`011353e`, stdlib submodule `038ac3d`) for `lib/std/os.anl` and
`docs/STDLIB.md`, and are now exported by AnLangCode main (`9f9e3f0`).
AnLangCode's `make iocp-stub-test` / `make iocp-overlapped-stub-test` verify
the ENOSYS stub contract on Linux, and the raw VM evidence below was recorded
with the branch build of `anlangc.exe` before the merge. The requirements of
this backend are:

1. **Present**: the 16 primitives above, including post/cancel, with handle
   table, generation checks, 64-entry wait batch, request token/status
   reporting, and mapped AnLang errno values.
2. **Still needed for full parity** (not blockers for this slice, but needed
   before full socket/file parity):
   - zero-copy caller `bytes` overlapped recv/send (`recv_into`/`send_from`
     style) so hot paths avoid the runtime's per-op buffer copy and immutable
     string allocation;
   - overlapped file read/write/close (`ReadFile`/`WriteFile` with
     `OVERLAPPED` and `FILE_FLAG_OVERLAPPED` opens), and optionally
     `GetFileSizeEx`/`SetFilePointerEx` equivalents;
   - datagram (`WSARecvFrom`/`WSASendTo`) overlapped operations for UDP;
   - per-request cancellation (`CancelIoEx` with the request's `OVERLAPPED*`)
     and explicit unassociate/close semantics when handles are reused;
   - a way to correlate runtime-allocated request tokens with submissions
     (return token from submit, or an opaque user context) so more than one
     in-flight operation per fd can be matched unambiguously;
   - pre-posted `AcceptEx` pool / `DisconnectEx` reuse and batch wakeups
     (Phase 2 performance work).

Note: AnLangCode's runtime `iocp_wait` maps `OVERLAPPED_ENTRY.Internal`
NTSTATUS values through a small table and falls back to `EIO` for unknown
statuses; tests assert status `0`, `ECANCELED`/timeout behavior and validation
paths rather than platform-specific Win32 codes. `std.os` `errno` values stay
AnLang/Linux-numbered (`EINVAL=22`, `ENOENT=2`, `EBADF=9`, `ETIMEDOUT=110`).

## 7. Test matrix and raw evidence

| Test | Backend | Mode | Result |
|---|---|---|---|
| `make test` (timer smoke) | epoll Linux | interpreter + native | pass |
| `make tcp-test` (loopback TCP/add_fd/remove_fd) | epoll Linux | interpreter + native | pass |
| `make op-test` (op ids/cancel/deadlines/completions) | epoll Linux | interpreter + native | pass |
| `make iocp-test` / `tests/anio_iocp_smoke.py` (new API + portable branch) | epoll Linux | interpreter + native | pass |
| `tests/anio_iocp_smoke.py` under Wine pre-check | IOCP (Wine) | interpreter | pass |
| `tests/anio_iocp_smoke.py --vm` on Windows 10 19045 guest | IOCP | interpreter (`anlangc.exe run`) | pass (raw output below) |
| `make evidence-vm-test` / `tests/anio_evidence_smoke.py --vm` on Windows 10 19045 guest | IOCP | interpreter (`anlangc.exe run`) | pass (probe + IOCP smoke, screenshot in `docs/evidence/win10-iocp-desktop.png`) |
| AnLangCode `iocp-stub-test`, `iocp-overlapped-stub-test` | non-Windows stubs | interpreter + native | pass |

`tests/anio_iocp_smoke.py` generates one AnLang program covering: backend
selection and `loop_backend`; `loop_wake` wakeup timing; one-shot/repeating/
cancelled/ordered timers; poll timeout; `loop_stop` wake and tombstone/freed
loop rejection; `add_fd`/`remove_fd` validation; submit validation and rollback
for bad IP/`max_len`/empty send; `AcceptEx`/`ConnectEx` completion with op,
ready-entry fields and completion records; overlapped send/recv round trips
(`ping`/`pong`, `ready_data`); deadline expiry with `err_timeout()`; in-flight
`op_cancel` and `remove_fd` cancellation without completions; and socket
close/loop free. On Linux it also asserts the epoll backend id (`1`) and that
the IOCP-only submit helpers return `-1` without leaking pending ops. The VM
staging script copies the AnLang sources, stdlib, test program and Windows
`anlangc.exe` (`ANLANG_WIN_EXE`, default `$ANLANG_ROOT/build-win/anlangc.exe`)
to `<VM_SHARE>/iocp_win`, writes `run.cmd` and triggers the guest agent via
`run.now` (`\\host.lan\Data` SMB share). It waits for `== IOCP END ==` and
requires `backend=2`, `IOCP_RC=0` and the success marker.

Raw guest output saved at [docs/evidence/iocp_win10.txt](evidence/iocp_win10.txt)
(Windows 10 19045, `anlangc 0.1.0` from AnLangCode `feat/iocp-primitives`
`011353e`, 2026-12-21). The expanded 2026-12-22 evidence rerun (same toolchain
pair, current `src/anio.anl`, probe + IOCP smoke + VNC console screenshot) is
at [docs/evidence/ANIO_EVIDENCE.md](evidence/ANIO_EVIDENCE.md),
[win10-iocp.log](evidence/win10-iocp.log) and
[win10-iocp-desktop.png](evidence/win10-iocp-desktop.png). The Windows
interpreter binary predates newer AnLangCode stdlib syntax, so that rerun
stages the matching `win-port` stdlib snapshot (`038ac3d`) and records both
hashes.

```text
== IOCP START == 
anlangc 0.1.0
backend
2
anio iocp smoke ok
0
IOCP_RC=0 
== IOCP END == 
```

Reproduce locally:

```sh
cd /home/zwy/dev/anio-wt/iocp
ANLANG_ROOT=/home/zwy/AnLangCode-wt/win-port make test tcp-test op-test iocp-test
ANLANG_ROOT=/home/zwy/AnLangCode-wt/win-port \
ANLANG_WIN_EXE=/home/zwy/AnLangCode-wt/win-port/build-win/anlangc.exe \
  python3 tests/anio_iocp_smoke.py --vm --evidence docs/evidence/iocp_win10.txt
```

## 8. Blockers, limits and next steps

- **No Windows native codegen**: the VM only runs the reference interpreter;
  `anlangc build` still emits a Linux target triple and Linux clang/link flags.
  Native Windows interpreter/native parity for anio remains unverified.
- **AnLangCode primitives**: `iocp_post`/`iocp_cancel` are exported by
  AnLangCode main (`9f9e3f0`, stdlib submodule `698808e`); the earlier local
  branch `feat/iocp-primitives` (`011353e`, submodule `038ac3d`) is the source
  of the recorded VM evidence binary. anio depends on those `std.os` wrappers
  and compiler builtins for the wakeup/cancel paths.
- **No readiness semantics for epoll-style `add_fd`**: IOCP is completion
  based; `add_fd` registers/associates and `submit_*` produces completions.
  Existing `anio.tcp` non-blocking readiness helpers are epoll/BSD-style and
  are not mapped onto IOCP in this slice (`submit_*` is IOCP-only and returns
  `-1` on epoll); higher-level TCP/file APIs still need a portable completion
  wrapper.
- **One in-flight submission per fd**, 64 registrations/pending slots, 256
  runtime requests, copy-based recv/send strings, no overlapped file/UDP ops,
  no per-request cancel/unassociate, and no loop-owned worker pool yet; these
  are documented above and are the next slice's blockers for full Phase 1
  parity.
- **Error/status details**: runtime completion status mapping is coarse
  (`EIO` fallback) and `os.iocp_overlapped_*` copies strings; zero-copy
  `bytes` primitives are required before claiming parity with epoll hot paths
  or benchmarking.
- **Windows VM/session**: guest automation uses the `\\host.lan\Data` share,
  `run.now` trigger and `run.cmd`/agent loop; the Windows VM has no compiler, so
  cross-built `anlangc.exe` is staged from Linux/Wine toolchain.
