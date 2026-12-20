# AGENTS.md

Guidance for AI agents working in this repository.

## What this repository is

anio is the cross-platform asynchronous I/O runtime for AnLang, implemented in
AnLang (`src/anio.anl` and future `src/*.anl` backends). It imports syscall-thin
`std.os` wrappers from AnLangCode; engine logic (loop, timers, handles,
dispatch, cancellation) must stay here in `.anl`. The C++20 prototype lives only
on the `cpp-prototype` branch/tag as reference.

## Build and verify

```sh
make test
# needs a built anlangc with std.os: ANLANG_ROOT=$HOME/AnLangCode
```

Tests run in interpreter and native modes. Engine changes must be in AnLang
(`src/*.anl`); C/C++ engine code is not accepted. Syscall primitives belong in
AnLangCode `std.os` and must stay thin. CI runs on Linux.

## Rules

- Follow [CONTRIBUTING.md](CONTRIBUTING.md): conventional commits, tests/docs in
  the same change, no weakened tests, evidence with raw output.
- Public API is AnLang functions in `src/anio.anl`; keep docs/API.md and
  docs/ANLANG.md in sync. C/C++ engine implementation is not accepted; platform
  syscall wrappers belong in AnLangCode `std.os` and stay thin.
- Engine state uses AnLang `bytes` buffers; keep interpreter and native behavior
  in parity and test both.
- Performance claims require reproducible benchmark files and Phase 1 parity
  before Phase 2 tuning; label unverified platforms as unknown.
- Do not put assistant or tool names in commits, PRs or docs. Agents do not tick
  PR author readiness declarations or push to `main` without instruction.
