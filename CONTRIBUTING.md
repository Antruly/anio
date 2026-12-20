# Contributing to anio

anio is the cross-platform asynchronous I/O runtime for AnLang. It exposes a
small C ABI and implements native engines per platform (Linux io_uring/epoll,
Windows IOCP, macOS/BSD kqueue). Contributions are welcome: backend work,
portable tests, benchmarks, API review and documentation.

## Scope

Good first contributions:

- A failing test for an event-loop, timer, socket, pipe, filesystem or
  cancellation edge case on any supported platform.
- A platform backend improvement with a measured benchmark result.
- Documentation or API comments that remove ambiguity for callers.
- Reproducible benchmark scripts in `bench/`.

Needs a design discussion issue first:

- Public C ABI changes (types, function names, calling conventions, ownership).
- Backend selection or fallback semantics.
- New external dependencies or build systems.
- Thread model, cancellation or handle lifetime rules.
- Performance claims or benchmark methodology changes.

## Development setup

Requirements: CMake 3.20+, a C++20 compiler, and on Linux `liburing` only when
building the io_uring backend. No database, network or external service is
needed to build or run the base tests.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

Before opening a PR run the build and tests on your platform, plus sanitizers
when the change touches memory or concurrency:

```sh
cmake -S . -B build-asan -DCMAKE_BUILD_TYPE=Debug -DCMAKE_CXX_FLAGS="-fsanitize=address,undefined"
cmake --build build-asan -j && ctest --test-dir build-asan --output-on-failure
```

## Evidence rules

- Paste the command you ran and its raw output. "Should work" is not a result.
- Label claims as observed, derived, or not verified. If a platform was not
  tested, say so explicitly; CI matrix results count as evidence.
- A performance change must include before/after numbers from the same machine
  and a saved `bench/results/` file; no claim without a measurement.
- Do not weaken or delete tests to make a suite pass.

## Pull request ownership and readiness

Every PR must have a human owner who takes responsibility for the complete
change — code, tests, documentation, and anything produced with AI assistance.
The PR author is the owner unless another human is named and explicitly accepts
ownership.

The owner must review the final diff, confirm the evidence matches the current
branch, and complete the **Author readiness** declarations in the PR template.
The **Validate author declaration** check verifies the declaration was filled in; it
does not verify code quality.

## AI contribution policy

AI is a first-class tool in this project, and a human is accountable for every
change. With the operator's standing authorization an agent may create a branch,
push it, open one PR against `main`, and write the PR description. It never
approves a change, never attests to human review and never ticks the author
readiness declarations on behalf of a person. No assistant or tool names in
commits, PR descriptions, or docs.

## Commit and PR conventions

- Conventional Commits for PR titles and commit subjects:
  `feat(backend): add io_uring multishot recv`,
  `fix(epoll): cancel timer before freeing handle`.
  Allowed types: `feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `build`,
  `ci`, `chore`, `revert`.
- Keep changes focused: one topic per PR. Update docs with behaviour changes.
- Platform-specific code is isolated under `#if defined(...)`; unsupported
  backends must return `nullptr`/`ANIO_ERR_UNSUPPORTED`, never abort at build time.
- Public C ABI changes require updating `docs/API.md` and ABI version notes.

## Contribution licensing

By contributing, you agree your contribution is licensed under the project's
[MIT License](LICENSE) and that you have the right to submit it, including
AI-assisted content you are responsible for.

## Review and merge

The maintainer reviews the diff, test evidence and benchmark results. A green
CI run is evidence, not approval. Unsupported claims, missing platform coverage
notes, or weakened tests will be sent back.
