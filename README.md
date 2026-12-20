<div align="center">

<p>
  <img src="docs/assets/anio-logo.svg" alt="anio" width="88">
</p>

**English** · [简体中文](README.zh-CN.md) · [AnLang](https://github.com/Antruly/AnLang) · [AnLangCode](https://github.com/Antruly/AnLangCode) · [Roadmap](docs/ROADMAP.md)

# anio: high-performance cross-platform asynchronous I/O for AnLang

### One small C ABI. Native engines everywhere. Built with io_uring, IOCP and kqueue from the start.

[![MIT license](https://img.shields.io/badge/license-MIT-f4c430?style=flat-square)](LICENSE)
[![CI](https://github.com/Antruly/anio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Antruly/anio/actions/workflows/ci.yml)
[![C++20](https://img.shields.io/badge/C%2B%2B-20-00599c?style=flat-square)](#requirements)
[![Backends](https://img.shields.io/badge/backends-io__uring%20%C2%B7%20IOCP%20%C2%B7%20kqueue%20%C2%B7%20epoll-5c4ee5?style=flat-square)](docs/ROADMAP.md)
[![Status](https://img.shields.io/badge/status-pre--alpha-orange?style=flat-square)](#status)

[Overview](#overview) · [Roadmap](#roadmap) · [Architecture](#architecture) · [Build](#build) · [API](#api-preview) · [Benchmarks](#benchmarks) · [Contributing](#contributing)

</div>

> [!IMPORTANT]
> `anio` is a standalone runtime repository. The AnLang standard library only
> references it through a C ABI; the compiler and language live in
> [Antruly/AnLangCode](https://github.com/Antruly/AnLangCode) and
> [Antruly/AnLang](https://github.com/Antruly/AnLang).

---

**anio** is the cross-platform asynchronous I/O engine for AnLang's `std.async`
and `std.anio` modules. It is a small library with a plain C ABI and a C++20
core, designed after the proven models of libuv and Asio and aimed at the
performance characteristics of modern kernels: **io_uring** on Linux, **IOCP +
WinAPI** on Windows, and **kqueue** on macOS/BSD, with epoll as the stable Linux
baseline.

The AnLang standard library does not reimplement the engine in `.anl`. It wraps
`anio`'s safe C ABI as `std.anio`, while keeping the existing pure-AnLang
fallback provider so every platform builds and passes its tests even without
the native library.

## Status

Phase 0: foundation. The repository contains the public C ABI, backend
selection, loop interface and a build/test skeleton. Phase 1 (feature parity,
not slower than libuv/Asio) and Phase 2 (+30–50% performance) are tracked in
[docs/ROADMAP.md](docs/ROADMAP.md); measured results live in
[docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Roadmap in one table

| Phase | Goal | Key work |
|---|---|---|
| **0** | Foundation | C ABI, internal backend interface, CI on Linux/macOS/Windows |
| **1** | Feature parity, **not slower** than libuv & Asio | epoll/io_uring/kqueue/IOCP, timers, TCP/UDP/pipes/Unix sockets, async filesystem, DNS pool, TLS hooks, cancellation, stress and sanitizer gates, parity benchmark matrix |
| **2** | **30–50% faster** than libuv & Asio | io_uring multishot/provided buffers/SQPOLL/registered files, IOCP `GetQueuedCompletionStatusEx`/AcceptEx pool/RIO, kqueue batching, slab/intrusive handles, timing wheel, SIMD scans/copies, measured on Linux and Windows |

Detailed phase acceptance criteria, workload matrix and reporting rules are in
[docs/ROADMAP.md](docs/ROADMAP.md) and [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Architecture

- Public boundary: `include/anio/anio.h` — opaque handles, C enums and status
  codes only. The AnLang runtime links or `dlopen`s the shared library.
- Internal core: C++20 behind `src/backend.hpp`; one file per backend
  (`backend_epoll.cpp`, `backend_uring.cpp`, `backend_kqueue.cpp`,
  `backend_iocp.cpp`).
- Loop model: single-threaded loop, explicit cross-thread wakeup, backends own
  native timers; unavailable backends return `nullptr` so `ANIO_BACKEND_AUTO`
  falls back deterministically.

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the contract.

## Build

Requirements: CMake 3.20+, a C++20 compiler, and (on Linux) `liburing` only when
building the io_uring backend. The current skeleton builds with no external
dependencies.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

## API preview

```c
#include <anio/anio.h>

anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_AUTO);
const char *engine = anio_loop_backend_name(loop);

anio_handle_t *t = anio_timer_start(loop, 100, 0, on_timer, userdata);
anio_loop_run(loop);

anio_timer_stop(t);
anio_loop_destroy(loop);
```

The Phase 1 API adds TCP/UDP/pipe/Unix-socket handles, completion-based
filesystem operations, DNS resolution, cancellation and TLS transport hooks.
See [docs/API.md](docs/API.md).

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

- `anio` builds `libanio` with a versioned C ABI.
- AnLangCode runtime wrapper (`runtime/anl_anio_runtime.c`) binds the ABI to the
  existing safe handle contract.
- `std.anio` (new pure-standard-library module) exposes safe wrappers; the
  `async` provider can select `anio` via `ANLANG_ASYNC_BACKEND=anio` once the
  Phase 1 parity gate is met. Until then the current provider remains default.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development loop, conventional
commits, evidence and the human-owner readiness model; scope decisions are in
[GOVERNANCE.md](GOVERNANCE.md). Security reports go through the private process
in [SECURITY.md](SECURITY.md). The repository gates mirror the AnLang projects:
PR title, author readiness check, CI on Linux/macOS/Windows, issue templates and
branch protection.

## License

[MIT](LICENSE) © 2026 Antruly. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
for planned optional dependencies (libuv/Asio are benchmark references only and
are not distributed or linked by the library).
