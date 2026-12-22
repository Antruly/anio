# anio ↔ AnLang standard library contract

This document records the agreed boundary between `anio` and the AnLang
standard library, following RFC issue Antruly/anio#6. It is normative for both
repositories until superseded by a later revision.

Status note: the §2 low-level operation model (stable op ids/tokens, bounded
completion queue, deterministic cancellation, per-operation deadlines with
`err_timeout()`) is implemented in `src/anio.anl`; see
[OP_MODEL.md](OP_MODEL.md) for states, transitions, bounds, error codes and
memory strategy. Async DNS (wire codec, resolver config, TTL cache and
connected-UDP op-deadline queries) is implemented in `src/anio_dns.anl`
(`anio.dns`). The TLS **transport hook** over AnLangCode `std.tls` stepwise
memory-BIO handles is implemented in `src/anio_tls.anl` (`anio.tls`): non-blocking
client/server handshake, session tickets, record reads/writes with partial
writes and `EAGAIN` fallback, op deadlines, cancellation, error/close semantics
and fd event/action-6 integration on the Linux epoll backend; `std.tls` still
lacks a stepwise `close_notify` output primitive. Loop state, ready/op/
completion and IOCP tables are allocated from a per-loop `std.mem` arena, and
loop handles are generation-tagged so `loop_free` releases the arena and
timer/receive buffers with no tombstone leak while stale/forged handles are
rejected (`make mem-test`). Linux io_uring is implemented in pure AnLang with
provider selection, setup/enter/register probe,
read/write/accept/connect/poll/close/timeout, completion mapping,
cancellation/dead-letter cleanup and explicit epoll fallback (`make uring-test`);
the opt-in Phase 2 slice adds persistent multishot accept/recv, provided-buffer
rings (PBUF_RING with legacy PROVIDE_BUFFERS fallback), per-operation fallback
recording and explicit epoll parity (`make uring-opt-test`,
`make uring-multishot-test`);
Stateless pure-AnLang scan/copy helpers live in `src/anio_simd.anl`
(`anio.simd`): buffer classification, newline/header boundary scans, strict
UTF-8 validation, small-buffer copy/fill and FNV-1a/Adler-32 checksums, each
with a scalar reference and the `ANIO_SIMD_DISABLE` runtime feature check; the
module uses Core `simd.*` builtins, adds no `std.os` primitives, loop/op state,
fds or action codes, and is validated by `make simd-scan-test`; its
scalar-vs-SIMD benchmark driver `bench/anl/anio_simd_bench.anl` and runner
`bench/simd_runner.py` (`make simd-bench-test`) add no boundary surface or
primitives and record parity/measured results under `bench/results/`.
coroutine integration, callback layers, kqueue and Windows native codegen
remain follow-up work.

## 1. Position

**anio is the standard asynchronous I/O interface and engine; it owns transport
and scheduling primitives, not protocols.**

| anio owns | anio does not own |
| --- | --- |
| Event loop and pluggable backends (`epoll`, `io_uring`, `kqueue`, `IOCP`) | HTTP/1.1, HTTP/2, HTTP/3, QUIC, WebSocket, gRPC/protobuf, JSON |
| Timers, operation ids/tokens, completion queues, error codes, cancellation, deadlines | Routing, middleware, TLS protocol handshake/implementation |
| Handles and lifetime rules, TCP/UDP/pipe/Unix sockets, async files, DNS, buffer/backpressure | Blocking/synchronous `std.net`/`std.fs` APIs |
| TLS **transport hooks** that drive OpenSSL/mbedTLS without owning the TLS implementation | Thread pool policy of the standard library coroutine scheduler |

One public cross-platform API must cover all platforms; switching backends
(`epoll` ↔ `io_uring` ↔ `kqueue` ↔ `IOCP`) must not change the API.

## 2. Async I/O and coroutines

Both usage styles are supported by the same engine:

1. **Low-level polling/op model** (always available): every operation has a
   stable operation id/token, submission, completion status/result/error, and
   deterministic cancellation; the loop exposes a bounded `poll` that dispatches
   completions and ready events.
2. **Callback layer** (thin, built on the op model): AnLang now has static
   function values (`(fnref NAME)` / `(call.fn ...)`, see
   AnLangCode `docs/FUNCTION_VALUES.md`); completion callbacks use
   `(fnref ...)` + `ctx u64`, no captured environment. Closure support can be
   added later without breaking the op-id/polling API.
3. **Coroutines live in the standard library, not inside anio**: the stdlib
   coroutine scheduler drives `anio.poll`, attaches each await point to an op-id,
   and resumes the coroutine state machine on completion/readiness using the
   stable token. anio does not depend on `std.coro`; `std.coro` does not depend on
   a backend. Fairness and resume order are stdlib policy.

Required semantics for the op model:

- Stable op-id/token mapping; completion queue with result and error code.
- Cancellation with deterministic outcome for not-started / in-flight / already
  completed states.
- Per-operation timeouts and deadlines integrated with the timer heap.
- Bounded events per poll (the current 64-event runtime cap is acceptable).
- Multiple loops and threads (`std.thread`): clear ownership rules and
  thread-safe cross-thread wakeup/post; invalid/double-completed handles are
  rejected. Loop handles are opaque generation-tagged `i64`s; freed/stale
  handles are rejected on every API call, and `loop_free` releases all
  loop-owned memory (arena-backed state/tables, timer heap, receive buffer and
  action-op buffers) without retaining tombstones.
- Testable time: at minimum an injectable clock or deterministic timer advance
  hook for tests.

## 3. Standard-library integration: thin adapters and vendoring

- The standard library contains **only thin wrappers/adapters**:
  `anlang/lib/std/anio.anl` imports and forwards anio's public API, matching the
  established `std.json` / `std.http1` / `std.http2` pattern. No loop or engine
  logic is duplicated in the standard library.
- anio stays an independent repository with its own CI, benchmarks, tests and
  review gates. It is vendored into the standard library as a pinned copy:
  - `anlang/lib/vendor/anio/` — pinned commit copy, each file header carries
    `; vendored from Antruly/anio @ <sha>`; `anio` imports `std.mem` in
    addition to `std.os`/`std.errno`/`std.time`, preserving the acyclic
    `std.os`/`std.mem` ← `anio` ← `std.anio` direction;
  - `anlang/scripts/vendor_anio.sh` — idempotent sync script;
  - `anlang/lib/std/anio.anl` — thin adapter (`import "../vendor/anio/..."` plus
    forwarding; may be generated like `std.http1`/`std.http2` adapters).
- Dependency direction is acyclic:
  `std.os` (syscall wrappers in AnLangCode runtime) ← `anio` (vendored, imports
  `std.os`) ← `std.anio` (thin adapter). The standard library never imports
  anio private modules; only the public `std.anio` surface is exposed.
- Naming and compatibility: `std.anio` is the public async API; existing
  `std.async` is migrated gradually into a thin wrapper/compatibility export over
  anio's loop/timers, then sockets; there must be **one** public async API, not
  two competing loops. Migration notes document the old-to-new mapping.
- Synchronous I/O remains entirely in the standard library (`std.net`, file and
  terminal synchronous APIs, plain AnLang plus syscall/provider wrappers). anio
  does not provide blocking APIs and the synchronous layer must not depend on
  the anio engine. They share address types/error-code conventions, but a simple
  blocking call must not pull in an event loop.

## 4. Vendor/update flow

1. anio tags a release and keeps `CHANGELOG.md` + `docs/STABLE_API.md` listing
   the public surface stdlib may depend on (functions, types, error codes,
   semantic rules and ABI/stability notes).
2. `anlang/scripts/vendor_anio.sh <sha>` copies the pinned commit into
   `anlang/lib/vendor/anio/`, updates file headers and regenerates
   `std.anio` if needed; it is idempotent and verifiable (`git diff`).
3. Standard-library conformance tests run against the vendored adapter; bumping
   the vendored commit requires those tests to pass and is recorded in both
   CHANGELOGs.

## 5. Capability checklist from protocol layers (anio Phase 1+)

- **Zero-copy buffers**: read/write accept caller-provided AnLang `bytes`
  handles with offset/length spans and multi-span/iov views; hot paths must not
  allocate an immutable `string` per read (AnLang does not reclaim strings).
  Buffer pools belong to anio; a caller's bytes handle must stay alive and not be
  resized/freed while an operation is pending. Completion reports bytes
  transferred; optional borrowed views carry explicit lifetime rules.
- **Backpressure/write queue watermarks**, half-close (`shutdown write`),
  graceful stream/connection close, and deterministic close-while-pending rules.
- **Cancellation/timeouts/per-operation deadlines** (header, idle and request
  timeouts for servers).
- **TLS**: transport hooks implemented in `anio.tls` drive `std.tls` stepwise
  memory-BIO handshake/read/write bytes through anio fd events and the
  op/deadline/cancel model; ALPN, certificates and session tickets stay in the
  provider. Current limits: Linux epoll, one pending op per connection,
  caller-owned fds, 1 MiB writes, no stepwise `close_notify` output primitive.
- **UDP/datagram**: datagram boundaries, batch send/recv, optional GSO.
- **Async DNS** with a cache interface; eviction policy is upper-layer policy.
- **Multiple listeners**, `SO_REUSEPORT`, multiple loop threads/workers with
  `std.thread`, and thread-safe wakeup/post. Multiple listeners on distinct
  ports, multiple loop+thread workers (`anio.worker`), and thread-safe
  `loop_post`/`loop_post_cancel`/`loop_post_stop`/`loop_wake` plus
  `loop_shutdown` are implemented in the network-advanced slice;
  `SO_REUSEPORT` remains a documented gap because AnLangCode `std.os` does not
  expose the socket option.
- Socket options including `TCP_NODELAY` and keepalive.
- **Benchmarks**: keep the libuv/Asio matrix and publish loop/timer/TCP echo/UDP
  echo numbers; protocol-layer benchmarks (for example HTTP/2 decode) can feed
  the TCP path for end-to-end measurements.

## 6. Platform order

1. Linux `epoll` (implemented in AnLang in this repository, with generic
   `add_fd`/`remove_fd` registration and raw non-blocking IPv4 TCP helpers in
   `src/anio_tcp.anl`; operation-id/completion/cancel/deadline layer
   implemented in `src/anio.anl`, TCP operations not yet mapped to op ids)
2. Linux `io_uring` (implemented in AnLang here using `std.os` primitives; provider/fallback documented in `API.md`/`OP_MODEL.md`)
3. `kqueue` for macOS/BSD (optional early; same public API)
4. Windows `IOCP`/Winsock: depends on AnLangCode gaining a Windows runtime and
   build; schedule together with that work. Platform differences stay inside
   backends behind the same public API.

Syscall wrappers stay in AnLangCode `std.os` for now (they need the compiler
runtime, ABI tables and cross-platform guards). Once the raw-pointer/FFI surface
is sufficient, platform-specific bindings may move into anio backend modules
while the public API and the `std.os ← anio ← std.anio` dependency direction
remain unchanged.

## 7. Stability and versioning

- Before any standard-library vendor PR, anio publishes `docs/STABLE_API.md`
  listing the exact public functions, types, error codes and semantic guarantees
  exposed to `std.anio` (plus non-goals).
- Semantic versioning while pre-1.0: minor bumps for phases/API additions, patch
  bumps for fixes; breaking changes require an RFC issue and a deprecation note.
- `CHANGELOG.md` records each public addition/change; the standard library pins a
  vendored commit and updates both repositories' changelogs when bumping.
