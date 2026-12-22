<div align="center">

<p>
  <img src="docs/assets/anio-logo.svg" alt="anio" width="88">
</p>

**English** · [简体中文](README.zh-CN.md) · [AnLang](https://github.com/Antruly/AnLang) · [AnLangCode](https://github.com/Antruly/AnLangCode) · [Roadmap](docs/ROADMAP.md) · [AnLang design](docs/ANLANG.md)

# anio: high-performance cross-platform asynchronous I/O for AnLang

### Written in AnLang. One syscall boundary. Native engines everywhere.

[![MIT license](https://img.shields.io/badge/license-MIT-f4c430?style=flat-square)](LICENSE)
[![CI](https://github.com/Antruly/anio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Antruly/anio/actions/workflows/ci.yml)
[![Language](https://img.shields.io/badge/language-AnLang-5c4ee5?style=flat-square)](docs/ANLANG.md)
[![Backends](https://img.shields.io/badge/backends-epoll%20now%20%C2%B7%20io__uring%20%C2%B7%20IOCP%20%C2%B7%20kqueue-1f6feb?style=flat-square)](docs/ROADMAP.md)
[![Status](https://img.shields.io/badge/status-Linux%20RC%20%C2%B7%20macOS%2FWindows%20WIP-orange?style=flat-square)](#status)

[Overview](#overview) · [Roadmap](#roadmap) · [Architecture](#architecture) · [Build and test](#build-and-test) · [API](#api) · [Benchmarks](#benchmarks) · [Contributing](#contributing)

</div>

> [!IMPORTANT]
> `anio` is a standalone AnLang project. The AnLang standard library references
> it directly; only the syscall-thin `std.os` wrappers live in the AnLang
> standard library runtime. The earlier C++20 prototype is archived at the
> `cpp-prototype` tag/branch and is not part of the main line.

---

**anio** is the cross-platform asynchronous I/O engine for AnLang's async
standard library. The loop, timer wheel, handle table, dispatch and cancellation
logic are written in **AnLang**. C is limited to syscall-thin `std.os` wrappers
(`epoll_*`, `eventfd_*`, `close`, `fcntl`, `errno` on Linux) so the engine can
be written, audited and evolved in AnLang itself.

The current main line is the **Linux release-candidate line**: an AnLang-native
epoll loop, opt-in kernel io_uring backend, hierarchical timer wheel, TCP/UDP/
Unix pipes, async file worker pool, DNS wire codec/cache/UDP/TCP/EDNS, signal
wakeup, TLS transport hook, worker threads and SIMD scan/copy helpers are
implemented in `src/` with interpreter/native smoke gates. Linux epoll is the
default; io_uring is opt-in. Windows IOCP primitives and a Win10 VM archive
exist, while macOS/BSD kqueue is not implemented yet.

## Status

**Linux RC / feature-complete for wrap-up; cross-platform Phase 1 still in
progress.** Core Linux modules and tests are in `src/` and `tests/`; the evidence
matrix is in `docs/evidence/ANIO_EVIDENCE.md`. The Phase 1 parity gate is
tracked honestly in [docs/BENCHMARKS.md](docs/BENCHMARKS.md): some workloads
still have measured gaps (notably async file, DNS burst/warm-cache, repeated
timers and io_uring TCP echo), and Phase 2 (+30–50%) is not met. The AnLang
boundary and API design are in [docs/ANLANG.md](docs/ANLANG.md) and
[docs/STDLIB_CONTRACT.md](docs/STDLIB_CONTRACT.md).

## Roadmap in one table

| Phase | Goal | Key work |
|---|---|---|
| **0** | AnLang foundation | `std.os` syscall primitives in AnLangCode; AnLang loop + timer heap; smoke tests interpreter/native; remove C++ engine |
| **1** | Feature parity, **not slower** than libuv & Asio | io_uring/epoll/kqueue/IOCP in AnLang; TCP/UDP/pipes/Unix sockets; async filesystem; DNS pool; cancellation; stress and sanitizer gates; parity benchmark matrix |
| **2** | **30–50% faster** than libuv & Asio | io_uring multishot/provided buffers/SQPOLL/registered files, IOCP `GetQueuedCompletionStatusEx`/AcceptEx pool/RIO, kqueue batching, timing wheel, slab/intrusive handles, SIMD scans/copies |

Detailed phase acceptance criteria, workload matrix and reporting rules are in
[docs/ROADMAP.md](docs/ROADMAP.md) and [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Architecture

- Engine: `src/anio.anl` (module `anio`) — loop state, min-heap timers, ready
  events and wakeup handling in AnLang, stored in `bytes` buffers; no C/C++ loop
  code.
- Syscall boundary: `std.os` in [AnLangCode](https://github.com/Antruly/AnLangCode)
  — `epoll_create/add/mod/del/wait`, ready token/events getters,
  `eventfd_create/signal/drain`, `fd_close`, `fd_set_nonblock`, `errno`. These
  wrappers stay thin; future platform wrappers (io_uring, kqueue, IOCP) join them
  while the engine stays in AnLang.
- API style: because AnLang does not yet have first-class closures, the initial
  API is polling/event-iteration based (`poll` + `ready_token/ready_events`);
  the standard library scheduler and coroutine layer build callbacks on top.
- Reference designs: libuv (cross-platform handles and tests) and Asio
  (proactor/lifetime discipline). No code is copied.

Read [docs/ANLANG.md](docs/ANLANG.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
and [docs/LOOP_STATE.md](docs/LOOP_STATE.md) (loop state-block layout
specification).

## Build and test

Requirements: a built AnLang toolchain (`anlangc`) from
[Antruly/AnLangCode](https://github.com/Antruly/AnLangCode) containing the
`std.os` primitives used by the current `src/` modules (epoll/timer/fd wrappers
plus `io_uring_*`, socket/UDP, DNS, file, pipe, signal and TLS primitives), plus
Python 3 for the smoke harness. Toolchain compatibility is pinned to
**AnLangCode `67ec7b3` (0.1.0, 2026-12-22)** or newer `main`; older checkpoints
such as `836510f` predate the `std.os` io_uring exports and fail with
`FORMAT [ANL-IMPORT] imported name is not exported by target module`.

```sh
make test
# or explicitly:
ANLANG_ROOT=$HOME/AnLangCode python3 tests/anio_timer_smoke.py
# point ANLANG_ROOT at a matching AnLangCode checkout when not $HOME/AnLangCode
```

The test builds a program importing `src/anio.anl`, runs it with
`anlangc run` (interpreter) and `anlangc build` (native), and checks one-shot,
repeating, cancelled, ordered timers, timeout waits and stop/free behavior.

## API

```lisp
(import "../src/anio.anl" (only loop_new loop_free loop_stop timer_start
                              timer_stop timer_count poll
                              ready_count ready_token ready_events))

(let loop (call loop_new))
(let id (call timer_start loop (const u64 50) (const u64 0)))
(let n (call poll loop (const i64 200)))   ; >= 1, ready_token(loop,0) == id
```

The full module contract is in [docs/API.md](docs/API.md).

## Benchmarks

Two stages, same conditions:

1. **Phase 1 parity** — anio must be at least as fast as libuv and Asio
   (throughput ≥ 0.97×, latency ≤ 1.05× of the better reference; geomean ≥ 1.00×).
2. **Phase 2 target** — geometric mean +30–50% throughput or −30–50% p99 latency
   over the best of libuv/Asio on TCP echo, pipelined request/response and file
   I/O, with no class regressing below Phase 1 parity.

Benchmark methodology, workload sizes and reporting rules are in
[docs/BENCHMARKS.md](docs/BENCHMARKS.md). No claim is accepted without a stored
result file and a reproducible command.

## AnLang integration

- `anio` is imported by AnLang code as a normal module; the standard library
  references it and wraps its polling loop in the coroutine scheduler.
- Provider selection will be `ANLANG_ASYNC_BACKEND=anio` once the Phase 1
  conformance and parity gates are met; the existing fallback keeps all
  platforms green until then. Tracking issue: [Antruly/AnLang#19](https://github.com/Antruly/AnLang/issues/19).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), [GOVERNANCE.md](GOVERNANCE.md) and
[SECURITY.md](SECURITY.md). The repository gates mirror the AnLang projects:
conventional PR title, human-owner author readiness, CI on Linux, issue
templates and branch protection.

## License

[MIT](LICENSE) © 2026 Antruly. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
for benchmark reference notices (libuv/Asio are not distributed or linked by
the library).
