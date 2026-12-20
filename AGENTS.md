# AGENTS.md

Guidance for AI agents working in this repository.

## What this repository is

anio is the cross-platform asynchronous I/O runtime for AnLang: a stable C ABI
(`include/anio/anio.h`) over a C++20 core (`src/backend.hpp`) with one file per
backend (`backend_epoll.cpp`, `backend_uring.cpp`, `backend_kqueue.cpp`,
`backend_iocp.cpp`). AnLang's runtime and `std.anio` module reference it; do not
move engine code into the language standard library.

## Build and verify

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

Run with ASan/UBSan when touching memory, handles or cancellation. CI builds and
tests on Linux, macOS and Windows; platform-specific code must compile or degrade
cleanly everywhere.

## Rules

- Follow [CONTRIBUTING.md](CONTRIBUTING.md): conventional commits, tests/docs in
  the same change, no weakened tests, evidence with raw output.
- Public C ABI is frozen by review: never expose C++ types, exceptions or
  `std::` objects; never break existing declarations without a design discussion.
- Backends implement `src/backend.hpp` in their own file; do not add shared-file
  edits inside a backend-only task. Return `nullptr`/`ANIO_ERR_UNSUPPORTED` when a
  backend is unavailable so `ANIO_BACKEND_AUTO` can fall back.
- Performance claims require reproducible benchmark files and Phase 1 parity
  before Phase 2 tuning; label unverified platforms as unknown.
- Do not put assistant or tool names in commits, PRs or docs. Agents do not tick
  PR author readiness declarations or push to `main` without instruction.
