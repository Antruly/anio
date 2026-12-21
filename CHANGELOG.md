# Changelog

All notable changes to anio are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
semantic versioning; while pre-1.0, releases increment the minor version.
Entries are generated from conventional commit subjects.

## [Unreleased]

### Changed

- Phase 2 engine hot-path slice in `src/anio.anl`: timer heap records are
  24 bytes with geometric `bytes.reserve`/`bytes.set_len` growth instead of a
  per-byte append loop, and zero-delay timers use an immediate deadline fast
  path; ready-buffer writes are inlined and IOCP metadata is cleared only when
  present; op records are 96 bytes and the op table grows geometrically up to
  16384 slots; idle `poll` skips clock reads, wait computation and op scans
  when no timers or pending ops exist; loop validity uses the single
  `backend_tag` word. Same-host 9-repetition full benchmark: timer storm
  4.94M -> 16.74M timers/s (3.39x), TCP echo +6-9% across all cells; see
  `docs/BENCHMARKS.md`.
- Added `tests/anio_perf_smoke.py` and `make perf-test` covering optimized
  timer/ready/op paths in interpreter and native modes plus native timer/TCP
  benchmark regression floors.
- Rewrote the engine in AnLang: Linux epoll loop, binary-heap timers, ready
  event buffer, wakeup handling and stop/free behavior now live in
  `src/anio.anl`; the C++20 prototype is archived at `cpp-prototype`.
- Added polling/event-iteration API (`poll`, `ready_count`, `ready_token`,
  `ready_events`) and interpreter+native AnLang smoke tests.
- Loop state is now a 256-byte header with backend tag dispatch; ready entries
  keep the 16-byte token/events layout with IOCP completion
  result/error/op/data metadata in a parallel buffer, and `loop_new` selects
  epoll on Linux or IOCP when `epoll_create` reports `ENOSYS` (Windows).

### Added

- Windows IOCP backend slice in `src/anio.anl`: completion port lifecycle,
  per-fd association/registration (`add_fd`/`remove_fd` completion key = fd),
  `PostQueuedCompletionStatus` wakeup (`loop_wake`/`loop_stop` key 0),
  registered overlapped helpers (`submit_recv`/`submit_send`/`submit_accept`/
  `submit_connect`, kinds 1..4), op-model integration with cancel/deadline
  stale draining, ready metadata (`ready_result`/`ready_error`/`ready_op`/
  `ready_data`), `loop_backend`, and `tests/anio_iocp_smoke.py` (epoll
  compatibility on Linux plus Windows VM run via `--vm`). Requires the
  AnLangCode `std.os` `iocp_post`/`iocp_cancel` primitives (now on AnLangCode
  main, `9f9e3f0`).
- `docs/IOCP.md` documenting IOCP architecture, lifecycle, overlapped
  operations, wakeup, socket/file mapping, required `std.os` primitives, test
  matrix and raw Windows 10 VM evidence (`docs/evidence/iocp_win10.txt`).
- Operation model in `src/anio.anl`: stable monotonic op ids/loop-tagged
  tokens, pending/completed/cancelled states, deterministic cancel and finish,
  per-op deadlines expired by `poll` with `err_timeout()` (110), bounded
  4096-record completion queue with cleared-count/index accessors, and
  `make op-test` covering interpreter/native parity and memory-bounded cycles.
- TCP operations on the op model in `src/anio_op_tcp.anl` (module
  `anio.op_tcp`): `submit_connect`/`submit_accept`/`submit_recv`/`submit_send`
  returning stable op ids and completing through the loop completion queue,
  `op_data`, kind constants, generic op aux fields (`op_set_aux`/`op_aux`),
  `poll` readiness dispatch to pending action ops, deterministic cancel/
  deadline cleanup, and `make op-tcp-test` interpreter/native smoke coverage.
- Phase 0 foundation: MIT licence, C ABI (`include/anio/anio.h`), C++20 backend
  interface (`src/backend.hpp`), loop lifecycle, backend selection and smoke test.
- Cross-platform CI (Linux/macOS/Windows), PR title and author-readiness gates,
  issue/PR templates and contribution/security/governance docs.
- Roadmap and benchmark plan: Phase 1 feature parity with libuv/Asio; Phase 2
  +30–50% performance targets with io_uring/IOCP/kqueue and SIMD.

## [0.1.0] - 2026-12-20

Initial public repository scaffold.
