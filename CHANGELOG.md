# Changelog

All notable changes to anio are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
semantic versioning; while pre-1.0, releases increment the minor version.
Entries are generated from conventional commit subjects.

## [Unreleased]

### Changed

- Rewrote the engine in AnLang: Linux epoll loop, binary-heap timers, ready
  event buffer, wakeup handling and stop/free behavior now live in
  `src/anio.anl`; the C++20 prototype is archived at `cpp-prototype`.
- Added polling/event-iteration API (`poll`, `ready_count`, `ready_token`,
  `ready_events`) and interpreter+native AnLang smoke tests.

### Added

- Phase 0 foundation: MIT licence, C ABI (`include/anio/anio.h`), C++20 backend
  interface (`src/backend.hpp`), loop lifecycle, backend selection and smoke test.
- Cross-platform CI (Linux/macOS/Windows), PR title and author-readiness gates,
  issue/PR templates and contribution/security/governance docs.
- Roadmap and benchmark plan: Phase 1 feature parity with libuv/Asio; Phase 2
  +30–50% performance targets with io_uring/IOCP/kqueue and SIMD.

## [0.1.0] - 2026-12-20

Initial public repository scaffold.
