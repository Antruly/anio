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
- Loop state is now a 256-byte header with backend tag dispatch; ready entries
  keep the 16-byte token/events layout with IOCP completion
  result/error/op/data metadata in a parallel buffer, and `loop_new` selects
  epoll on Linux or IOCP when `epoll_create` reports `ENOSYS` (Windows).

### Added

- Async file I/O module `anio.file` in `src/anio_file.anl`: bounded
  `std.thread`/`std.sync` worker pool bound to a loop, submit/completion
  helpers for open/read/write/append/close and whole-file read/write/append
  (`pool_new`/`pool_free`/`pool_shutdown`, `submit_open`/`submit_read`/
  `submit_write`/`submit_close`, `submit_read_file`/`submit_write_file`/
  `submit_append_file`/`submit_append`), stable op ids and kinds
  `8193..8199` with result/error conventions (`ENOENT`/`EACCES`/`EISDIR`/
  `EINVAL`/`EBADF`/`EFBIG`), cancellation (`cancel`/`op_cancel` with late
  result discard), deadline expiry through `anio.poll`, completion harvesting
  (`harvest`/`poll`), bounded queues and 64 MiB whole-file cap, and leak-free
  pool lifecycle; `make file-test` (`tests/anio_file_smoke.py`, interpreter +
  native + ASan plus native FIFO deadline/cancel scenarios) and docs/API,
  STABLE_API and OP_MODEL updates.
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
