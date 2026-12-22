# Changelog

All notable changes to anio are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
semantic versioning; while pre-1.0, releases increment the minor version.
Entries are generated from conventional commit subjects.

## [Unreleased]

### Added

- Evidence refresh attempt 4 for the 2026-12-22 baseline
  (`dcbfc5444ae8901cc8297a103c515f10735eaf5f`, docs/evidence and test scripts
  only, no engine or public API change): `docs/evidence/ANIO_EVIDENCE.md`
  records the refreshed baseline commit/source hashes and adds local-measured
  slice rows with commands, exit codes, raw output and raw logs for
  cancellation semantics (`make cancel-semantics-test`,
  `CANCEL_SEMANTICS_OK cases=41`, `docs/evidence/linux-cancel-semantics.log`),
  fire-and-forget CQE_SKIP_SUCCESS (`make uring-cqe-skip-test`,
  `URING_CQE_SKIP_OK`, `docs/evidence/linux-uring-cqe-skip.log`), pure-AnLang
  SIMD scan/copy (`make simd-scan-test`, `SIMD_SCAN_CAPS`,
  `docs/evidence/linux-simd-scan.log`) and expanded benchmark workloads
  (`make bench-workloads-test`, `anio bench workloads smoke ok`,
  `docs/evidence/linux-bench-workloads.log`). It also states the merged
  slices included in the baseline and removes stale "not implemented" wording
  for the benchmark workload classes while keeping quiet-host Phase 1/Phase 2
  claims unverified. `tests/anio_evidence_refresh_smoke.py` now requires the
  refresh-4 baseline commit, merged slice commits, raw logs/markers and the
  four new slice entries (`slices=21`, `failed_slices=0`) without deleting
  existing assertions. Updated `docs/ROADMAP.md`, `docs/API.md`,
  `docs/STABLE_API.md`, `docs/OP_MODEL.md` and `CHANGELOG.md`.
- Pure-AnLang `anio.simd` scalar-vs-SIMD benchmark slice (no C/C++ engine
  code, no public API change): `bench/anl/anio_simd_bench.anl` benchmarks all
  12 `anio.simd` helpers (`find_byte`, `find_any`, `count_byte`,
  `find_newline`, `find_header_end`, `classify_mask`, `find_class`,
  `utf8_valid`, `copy_bytes`, `fill_bytes`, `fnv1a64`, `adler32`) over
  deterministic buffers with per-row scalar-reference parity, canonical
  result/sink/digest output, runtime caps and invalid-argument rejection.
  `bench/simd_runner.py` builds the driver for one or more `--cpu` profiles
  (`baseline`, `x86-64-v2`, `x86-64-v3`, `native`), runs the SIMD and
  `ANIO_SIMD_DISABLE=1` scalar paths with repetitions, validates cross-path/
  profile parity, and writes schema-1
  `bench/results/<date>-simd-<tag>.json` + `.md` with raw timings, medians,
  throughput ratios, comparison cells and a truthful `GATE status=PASS|FAIL`.
  The default gate is a no-regression criterion: every `(cpu, workload)` cell
  records `throughput_ratio` and `throughput_pass` (`ratio >=
  min_throughput_ratio`, default `0.97`, finite and `> 0`; `0` is rejected),
  and the gate block records `status`, `min_throughput_ratio`, criterion text
  and a `failed_cells` list. `tests/anio_simd_bench_smoke.py` and
  `make simd-bench-test` cover interpreter/native/`--cpu native`/scalar-forced
  parity, caps `path=1 features=7 width=32` vs `path=0 features=1 width=0`,
  native ASan/LSan, invalid arguments, schema-1 JSON/Markdown validation, a
  positive case on the default 0.97 threshold (threshold printed) and a strict
  negative gate with non-empty `failed_cells`; `make simd-bench` runs the full
  `baseline`+`native` benchmark. `find_header_end` now scans CR/LF inline
  with `u8x32` blocks instead of calling the public `find_newline` dispatch
  (`env_get` per header line), lifting the earlier 0.37-0.38x regression to
  3.48-3.65x. Committed measured artifact
  `bench/results/2026-12-22-simd-zwy-unbuntu26.json`: scalar/SIMD parity PASS
  for all 12 workloads, default 0.97 gate PASS with no failed cells, native
  `--cpu native` speedups up to 70.7x (`utf8_valid`), 37.7x (`find_any`),
  25.5x (`find_newline`), 20.0x (`copy_bytes`), 18.4x (`fill_bytes`), 19.1x
  (`find_class`), 19.4x (`find_byte`), 5.0x (`count_byte`), 3.48x
  (`find_header_end`), 1.21x (`classify_mask`), ~1.0x
  (`fnv1a64`/`adler32`). No Phase 2 +30-50% or non-Linux claim is made. Updated
  `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`,
  `docs/BENCHMARKS.md`, `docs/ROADMAP.md`, `docs/ANLANG.md`,
  `docs/STDLIB_CONTRACT.md`, `docs/REFERENCE_IMPLS.md` and `CHANGELOG.md`.

- Benchmark workload expansion slice (pure-AnLang drivers, matching libuv/Asio
  reference drivers, no C/C++ engine code): repeating timer storm
  (`bench/anl/anio_timer_repeat_bench.anl`, 10k timers x 10 fires x 10 ms,
  ideal periodic deadline latency), pipelined request/response echo
  (`bench/anl/anio_pipeline_echo.anl`, 1k connections x 256-deep pipeline),
  positional async file read/write (`bench/anl/anio_file_bench.anl`, 4 KiB /
  64 KiB / 1 MiB sequential/random read and write, 4 workers, 16 in-flight),
  and DNS warm-cache lookups (`bench/anl/anio_dns_cache_bench.anl`, 1k lookups
  over a warmed 64-entry `anio.dns` TTL cache) with corresponding
  `bench/ref/{uv,asio}_*` reference drivers. `bench/run.sh` and
  `bench/runner.py` add `timer_repeat`, `pipeline`, `file`, `dns_cache` and
  larger TCP cells (4096 connections x 64 B, 1/64 connections x 64 KiB),
  schema-2 metrics (`bytes_per_s`, `validated`, timer RSS), new Markdown
  tables and updated Phase 2 target-class/unverified reporting; libuv/Asio
  DNS warm-cache references use an equivalent in-process cache table because
  those libraries expose no DNS cache API (caveat recorded in
  `unverified_workloads`).
- `anio.file` positional read/write API in `src/anio_file.anl`:
  `submit_read_at(loop, pool, fd, buf, buf_off, max_len, offset, token,
  deadline_ms)` and `submit_write_at(loop, pool, fd, data, offset, token,
  deadline_ms)` plus `kind_read_at()` = `8201` and `kind_write_at()` = `8202`
  (`io alloc task`, worker-pool `std.os.pread`/`pwrite` without changing the
  fd offset, 1 MiB chunks, `INT64_MAX` range validation `EINVAL`, `EBADF`
  bad-fd errors, unchanged deadline/cancel/harvest semantics).
- `tests/anio_bench_workloads_smoke.py` and `make bench-workloads-test`:
  validates the expanded quick harness JSON/Markdown/metrics/Phase 2 markers,
  positional `anio.file` read/write correctness in interpreter+native modes,
  and interpreter/native parity of the four new pure-AnLang benchmark drivers.
  Updated `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`,
  `docs/BENCHMARKS.md`, `docs/ROADMAP.md`, `docs/REFERENCE_IMPLS.md` and
  `CHANGELOG.md`. Adds `bench/run.sh` driver build caching (mtime-based,
  overridable with `ANIO_BENCH_REBUILD=1`) so repeated harness/test runs reuse
  up-to-date binaries, and `--results-dir DIR` output redirection (used by the
  smoke test so it does not clobber committed result artifacts).
- Pure-AnLang Linux io_uring opt-in fire-and-forget `IOSQE_CQE_SKIP_SUCCESS`
  slice (no C/C++ engine code, no AnLangCode `std.os` change): explicit
  loop-option/API switch `uring_set_cqe_skip(loop, 0/1)` and
  `uring_cqe_skip_enabled` on epoll/io_uring loops; fire-and-forget
  `submit_nop_cqe_skip`, `submit_write_cqe_skip` and `submit_close_cqe_skip`
  submissions (SQE flag `64`, capability bit `2`) that allocate no op or
  request slot, emit no success completion/ready entry and never leave pending
  ops/request slots; counters `uring_cqe_skip_requested`,
  `uring_cqe_skip_submitted`, `uring_cqe_skip_rejected` and recorded last
  rejection errno `uring_cqe_skip_error`/`uring_cqe_skip_last_error`; lazy
  kernel capability probe `io_uring_cqe_skip_probe` plus kernel-unsupported
  rejection degradation to normal non-skip submissions (probe failure,
  `ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO`/`ANIO_IO_URING_CQE_SKIP_DISABLE=1`
  diagnostics and async `EINVAL`/`ENOSYS`/`EOPNOTSUPP` CQE resubmission) with
  silent reaping of degraded completions; epoll and
  `ANIO_IO_URING_DISABLE=1` fallback parity with identical counters/semantics;
  bounded retained staging/metadata tables released by `loop_free`; facade
  forwarders in module `anio.uring`. Added
  `tests/anio_uring_cqe_skip_smoke.py` and `make uring-cqe-skip-test`
  (interpreter + native parity, native ASan/LSan, positive NOP/write/close,
  forced rejection degradation, boundary/negative validation, 70-NOP metadata
  wrap, `/proc/self/fd` leak checks, raw `URING_CQE_SKIP_PASS case=...` and
  `URING_CQE_SKIP_OK` markers); updated `docs/API.md`, `docs/STABLE_API.md`,
  `docs/OP_MODEL.md`, `docs/ROADMAP.md` and `CHANGELOG.md` (this file).

- Pure-AnLang `anio.simd` SIMD scan/copy slice (no C/C++ engine code, no
  AnLangCode `std.os` signature change): new stateless module
  `src/anio_simd.anl` with `u8x32`-based `find_byte`/`find_any`/`count_byte`,
  newline and HTTP header-boundary scans (`find_newline`/`find_header_end`),
  byte classification (`class_control/space/digit/alpha/non_ascii`,
  `byte_in_class`, `classify_mask`, `find_class`), strict UTF-8 validation
  (`utf8_valid`/`utf8_invalid_index` with strict overlong/surrogate/range/
  truncation/continuation checks), small-buffer `copy_bytes`/`fill_bytes`
  with range validation that leaves the destination untouched on rejection,
  and batched `fnv1a64`/`adler32` checksum helpers. Every accelerated
  operation has a public scalar reference (`scalar_*` / `byte_in_class`) and
  a runtime feature check (`scalar_forced`/`features`/`available`/
  `vector_width`/`path`, feature bits `1/2/4` for scalar/u8x16/u8x32);
  `ANIO_SIMD_DISABLE=1` (or any nonzero value) forces the scalar reference
  paths at runtime, while the default uses Core `simd.*` lowering per
  `--cpu`. The module allocates no loop state, uses no op kinds/action
  codes/fds, and adds no `std.os` primitives. Added
  `tests/anio_simd_scan_smoke.py` and `make simd-scan-test` (interpreter and
  native parity, `--cpu native` build, native ASan/LSan when available,
  `ANIO_SIMD_DISABLE=1` scalar-forced parity, specific expected vectors,
  scalar-vs-SIMD parity across boundaries, `std.hash`/`std.utf8` cross-checks,
  `/proc/self/fd` leak check, raw `SIMD_SCAN_CAPS`/`SIMD_SCAN_DIGEST`/
  `SIMD_SCAN_PASS case=...`/`SIMD_SCAN_OK` markers); no performance speedup is
  claimed by this functional slice. Updated `docs/API.md`,
  `docs/STABLE_API.md`, `docs/OP_MODEL.md`, `docs/ANLANG.md`,
  `docs/ROADMAP.md`, `docs/STDLIB_CONTRACT.md`, `docs/BENCHMARKS.md` and
  `CHANGELOG.md` (this file).

- Evidence refresh attempt 3 for the 2026-12-22 baseline
  (`5922b27521c13f6d5200233f31e15d92ae93d779`, which includes the io_uring
  expiry-vs-harvest fix `2262d84` and its documentation `2789fa4`; docs/evidence
  and test scripts only, no engine or public API change):
  `docs/evidence/ANIO_EVIDENCE.md` now records the `make uring-batch-test`
  slice evidence (slice commit, command, exit code `0`, raw
  `URING_BATCH_PASS case=...` / `URING_BATCH_OK` and `URING_BATCH_SKIP`
  fallback markers, sanitizer line and raw log
  `docs/evidence/linux-uring-batch.log`) and moves `make dns-cache-test` from
  the attempt-2 `未验证（失败）` record to local-measured pass with the raw lines
  `anio uring eval abort smoke ok (interpreter + native, backends=[1, 3],
  backend runs=[1, 1, 3, 3], mock queries=4, silent queries=4)` and
  `anio dns cache smoke ok (interpreter + native, backends=[1, 3], mock
  queries=88, dropped=12, silent queries=8)`, the reproduction command and raw
  log `docs/evidence/linux-dns-cache.log`; the historical 063d992 failure and
  `E_CONTROL_FLOW [EVAL]` markers remain recorded for traceability.
  `tests/anio_evidence_refresh_smoke.py` now requires the attempt-3 baseline
  commit, the new raw logs/markers, the `uring-batch-test` slice entry and the
  DNS pass lines, and no longer counts `dns-cache-test` as a failed slice
  (`failed_slices=0`) without deleting existing assertions. Updated
  `docs/ROADMAP.md`, `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`
  and `CHANGELOG.md`.
- Pure-AnLang DNS transport gap slice (no C/C++ engine code, no new AnLangCode
  primitive): new module `anio.dns_tcp` (`src/anio_dns_tcp.anl`) implements
  one-query DNS-over-TCP exchange on the caller's anio loop with `anio.op_tcp`
  connect/send/recv action ops, 2-byte big-endian length prefix, connect/write/
  read deadlines, 65535 response cap, connection close and mapped
  `last_errno()` codes (`110` timeout, positive OS errno, `100101` malformed/
  truncated/zero length framing, `100102` peer closed before response,
  `100103` oversized query); exports `max_response`, `err_timeout`,
  `err_protocol`, `err_closed`, `err_too_large`, `map_error`, `error_name` and
  `query_tcp`. `anio.dns` adds EDNS(0) OPT request building
  (`edns_default_payload()=1232`/`edns_min_payload()`/`edns_max_payload()`,
  `build_query_edns`, `submit_query_edns`), response OPT/extended-rcode/DO
  parsing (`result_rcode` combined 12-bit, `result_extended_rcode`,
  `result_edns_present`/`payload`/`version`/`ext_rcode`/`flags`/`do`),
  resolver EDNS/TCP-fallback configuration (`resolver_edns_enabled`/
  `set_edns`/`edns_payload`/`set_edns_payload`/`tcp_fallback`/
  `set_tcp_fallback`), and forwards `query_tcp`/`tcp_error_name`/
  `tcp_err_*`/`tcp_max_response`. Truncated (TC=1) UDP replies from
  `resolve`/`resolve_with` retry over DNS-over-TCP to the same IPv4
  nameserver with the configured EDNS setting and map failures to
  `last_errno()`. Works identically on epoll, io_uring and
  `ANIO_IO_URING_DISABLE=1` epoll fallback. Added
  `tests/anio_dns_tcp_smoke.py` and `make dns-tcp-test` (local Python UDP+TCP
  fake nameserver covering TC=1 retry/full answer, EDNS(0) OPT request and
  extended rcode/DO, TCP timeout/connect failure/peer close/malformed or zero
  length prefix/truncated body/oversize local rejects, epoll/io_uring/fallback
  and interpreter/native line-by-line parity with `DNS_TCP_PASS case=...`
  markers and the final `DNS_TCP_OK` summary); updated `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`,
  `docs/ROADMAP.md` and `docs/ANLANG.md`.

- Evidence refresh attempt 2 for the 2026-12-22 main baseline
  (`063d9926a3b059d27d2f8afb808386a019bdb6fc`, docs/evidence and test scripts
  only; no engine or public API change): `docs/evidence/ANIO_EVIDENCE.md` now
  records local commands, exit codes, raw marker lines, slice commit SHAs and
  date/hash provenance for loop idle/prepare/check hooks (`make
  loop-hooks-test`), IPv4 multicast UDP (`make udp-multicast-test`), unconnected
  UDP (`make udp-unconnected-test`), io_uring registered fixed-file reuse
  (`make uring-file-fixed-test`), the negative-case/error-code matrix (`make
  negative-matrix-test`) and the deterministic op-model parity fuzz (`make
  parity-fuzz-test`). The current-baseline `make dns-cache-test` failure in the
  io_uring/interpreter path (`E_CONTROL_FLOW [EVAL]`) is recorded as
  `未验证（失败）` with raw output and reproduction command, without hiding it
  or modifying engine behavior; macOS/BSD kqueue, Windows IOCP real paths,
  Windows native codegen, old-kernel fallback and non-loopback multicast remain
  explicitly unverified. `tests/anio_evidence_refresh_smoke.py` now also
  validates the new slice targets/commits/markers, requires cited
  refresh-2 baseline semantics, and asserts that the failed DNS slice carries
  its failure label and raw failure marker instead of `本地实测`. Updated
  `docs/ROADMAP.md` status and `CHANGELOG.md`; existing evidence assertions and
  fixtures were preserved.

- Pure-AnLang Linux io_uring batch submit/harvest coalescing slice (no C/C++
  engine code, no AnLangCode `std.os` signature change): queued SQEs on both
  the raw opt ring and the high-level ring are submitted by one
  `io_uring_enter` per flush/poll (including multi-SQE `IOSQE_IO_LINK`
  write→shutdown→close chains), with bounded retry semantics for partial
  submissions (remaining queued SQEs), `EINTR` and `EBUSY` and fatal-rejection
  preservation of queued SQEs; single harvest calls drain multiple CQEs.
  New additive counters `uring_batch_enters(loop)`,
  `uring_batch_submitted(loop)`, `uring_batch_coalesced(loop)`
  (`sum(max(0, accepted_per_enter - 1))`) and `uring_batch_rejected(loop)`
  complement `uring_batch_submits`/`uring_batch_harvests`/`uring_batch_cqes`;
  internal raw wake-arming submits are not counted. Existing single-SQE
  submission flow and fd-leak invariants are unchanged; epoll and explicit
  `ANIO_IO_URING_DISABLE=1`/feature-disabled fallback loops record the fallback
  error/reason, return `0` from `uring_flush`/`-1`/`ENOSYS` from `submit_nop`
  and keep all batch/coalescing counters at `0` (no claimed coalescing).
  Diagnostic env switches `ANIO_IO_URING_BATCH_MAX_SUBMIT`,
  `ANIO_IO_URING_BATCH_FORCE_ERRNO` and `ANIO_IO_URING_BATCH_FORCE_COUNT`
  exercise partial/retry paths for tests. Added
  `tests/anio_uring_batch_smoke.py` and `make uring-batch-test` (interpreter
  and native parity, native ASan/LSan, positive/negative/boundary cases,
  epoll/`ANIO_IO_URING_DISABLE=1` fallback parity, `/proc/self/fd` leak checks,
  raw `URING_BATCH_PASS case=...` and `URING_BATCH_OK` markers); updated
  `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`, `docs/ROADMAP.md`
  and `docs/CHANGELOG` (this file).
- Pure-AnLang IPv4 UDP multicast slice in `anio.udp` (`src/anio_udp.anl`, no
  C/C++ engine code, no `std.os` signature change): `set_membership_v4(fd,
  group, iface_addr, join)`, `join_membership_v4` and `leave_membership_v4`
  now perform real `IPPROTO_IP` `IP_ADD_MEMBERSHIP`/`IP_DROP_MEMBERSHIP`
  `ip_mreq` calls through AnLangCode `std.os.setsockopt_ip_mreq`;
  `set_multicast_ttl`/`set_multicast_loop` set `IP_MULTICAST_TTL`/
  `IP_MULTICAST_LOOP` through `std.os.setsockopt_ip_u8`, and new
  `get_multicast_ttl(fd) -> i64`/`get_multicast_loop(fd) -> i64` read the
  options back through `std.os.getsockopt_ip_u8`. Validation rejects invalid
  or closed fds (`EBADF`), non-`224.0.0.0/4`/malformed groups, malformed
  interface IPv4 addresses, out-of-range TTL (`> 255`) and unbound sockets
  (`EINVAL`) before any syscall so failed calls leave socket state unchanged;
  kernel rejections are preserved (duplicate join `EADDRINUSE`, leave
  non-member `EADDRNOTAVAIL`, `ENOSYS` on non-Linux). New
  `make udp-multicast-test` (`tests/anio_udp_multicast_smoke.py`) covers real
  local loopback multicast send/receive (including loopback-disabled
  suppression), join/leave with duplicate join/leave negatives, TTL/loopback
  readback and state preservation, invalid group/interface/port/unbound/fd
  negatives, fd leaks, interpreter/native line-by-line parity and ASan/LSan,
  printing `UDP_MULTICAST_PASS case=join_leave`,
  `UDP_MULTICAST_PASS case=loopback_send_recv`,
  `UDP_MULTICAST_PASS case=ttl_loop_readback` and `UDP_MULTICAST_OK`;
  `make udp-unconnected-test` now upgrades its multicast cases from skip to
  real pass.
- Pure-AnLang Phase 1 unconnected UDP slice in `anio.udp` (`src/anio_udp.anl`,
  no C/C++ engine code, no `std.os` signature or runtime change): new
  `sendto(fd, data, ip, port)` and `recvfrom(fd, max_len)` helpers reuse
  AnLangCode `std.os.sendto_v4`/`recvfrom_v4` (non-blocking `MSG_DONTWAIT`,
  EAGAIN preserved, loop `add_fd`/`poll` readiness) with
  `recvfrom_peer_ip()`/`recvfrom_peer_port()` source reporting; the existing
  connected UDP API/semantics are unchanged. New
  `make udp-unconnected-test` (`tests/anio_udp_unconnected_smoke.py`) covers
  connected regression, unconnected sendto/recvfrom with source address/port
  checks, multiple destinations, invalid/closed fd, unbound and out-of-range
  negative cases, multicast join/leave and loopback delivery, fd leaks,
  interpreter/native line-by-line parity and ASan/LSan, printing
  `UDP_UNCONN_PASS case=...` and `UDP_UNCONN_OK`.
- Loop state-block layout specification in `docs/LOOP_STATE.md` (current
  layout analysis, 512-byte v2 field table, 64-slot opaque handle table,
  hierarchical timer wheel with epoll/io_uring parity invariants,
  pending-op/completion lifecycle, `dns-cache-test` io_uring abort note and
  migration phases/gates) plus the `make loop-state-spec-test` spec smoke test
  (`tests/anio_loop_state_spec_smoke.py`); documentation/test-only, no engine
  or public API semantics change.
- Pure-AnLang Linux io_uring registered fixed-file reuse for the regular-file
  SQE slice (no C/C++ engine code, no new AnLangCode primitive): `anio.file`
  read/write ops on io_uring loops now enable a 64-slot
  `IORING_REGISTER_FILES` table by default (reusing
  `uring_register_file`/teardown lifecycle and slot `0..63` cap), bind each fd
  to a reused fixed slot and submit `IOSQE_FIXED_FILE` SQEs (chunk
  continuations keep the slot), and release slots on successful close
  completion before the completion is delivered; open/stat stay direct raw
  SQEs. New probes/exports: `io_uring_file_fixed_probe()`,
  `uring_file_fixed_slots()` (`64`), `uring_file_fixed_active(loop)`,
  `uring_file_fixed_slots_used(loop)`, `uring_file_fixed_ops(loop)` and
  `uring_file_last_submit_reason(loop)` (also forwarded by `anio.uring`).
  Kernel-unsupported/disabled, slots-full (`EMFILE`) and slot-update failures
  explicitly fall back that operation to the worker pool using recorded
  `uring_file_fallback_count`/`error`/`reason` with new reason codes `7`
  fixed registration unsupported, `8` fixed slots full, `9` fixed slot update
  failed (existing reasons `1..6` and `anio.file` API/fd lifecycle/epoll/
  `ANIO_IO_URING_DISABLE=1`/`ANIO_IO_URING_FILE_DISABLE` semantics unchanged;
  diagnostic `ANIO_IO_URING_FILE_FIXED_DISABLE=1` simulates fixed
  unavailability); covered by `make uring-file-fixed-test`
  (`tests/anio_uring_file_fixed_smoke.py`, raw `URING_FILE_FIXED_CAP`/
  `URING_FILE_FIXED_PASS` markers for fixed read/write, slots-full fallback,
  file/ring disable, fixed unsupported, fd leak and interpreter/native parity).
- Pure-AnLang loop idle/prepare/check hook slice (no C/C++ engine code, no new
  AnLangCode primitive): `hook_prepare()`/`hook_idle()`/`hook_check()` kind
  constants (`1`/`2`/`3`), `loop_hook_register(loop, kind, ctx)` returning
  loop-tag/slot/order-tagged positive handles (duplicate active `(kind, ctx)`,
  invalid kind, invalid/freed/stopped loop and full 64-slot table rejected),
  `loop_hook_unregister` (stale/forged/cross-loop/already-removed handles
  rejected), and `loop_hook_count`/`loop_hook_total`/`loop_hook_handle`
  (registration-order index)/`loop_hook_ctx`/`loop_hook_kind`/
  `loop_hook_valid` queries. New `run_once(loop, timeout_ms, prepare_cb,
  idle_cb, check_cb)` and `run(...)` drive hooked iterations with static
  `(fnref NAME)` + `ctx u64` callbacks (existing `anio.signal.dispatch` /
  `std.sched.run_once` convention, since AnLang v1 function values cannot be
  stored in `bytes` state): prepare hooks run in registration order at
  iteration start; when there are no pending timers and no ready events and
  idle hooks exist, idle hooks run in order and poll uses timeout `0`
  (non-blocking), otherwise poll uses `timeout_ms` bounded by timers/deadlines;
  check hooks run in registration order after poll returns. Stop from
  prepare/idle skips poll and check; stop during poll still runs check before
  exit; `run` loops until stopped and returns the summed ready-event count.
  Hooks registered/unregistered during a phase take effect safely on later
  entries (snapshot high-water order mark, active re-validation), nested
  `run`/`run_once` on the same loop returns `-1`, and the lazy hook table is
  freed by `loop_free`. Works identically on epoll, io_uring and
  io_uring-to-epoll fallback (`ANIO_IO_URING_DISABLE=1`). Added
  `tests/anio_loop_hooks_smoke.py` and `make loop-hooks-test` (interpreter and
  native line-by-line parity on epoll/io_uring/fallback, raw
  `LOOP_HOOKS_PASS case=...` + `LOOP_HOOKS_OK` markers covering order,
  idle/timeout semantics, unregister/query/stale/cross-loop rejection,
  reentrancy/stop/wakeup, `/proc/self/fd` leak check and ASan/LSan); updated
  `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`, `docs/ROADMAP.md`
  and `docs/ANLANG.md`.

- Pure-AnLang Linux io_uring regular-file slice (no C/C++ engine code, no new
  AnLangCode primitive): `io_uring_file_probe()`/`io_uring_file_capabilities()`/
  `io_uring_file_capability_error(feature)` probe raw `OPENAT`/`READ`/`WRITE`/
  `CLOSE`/`STATX` SQE support (feature bits `1`/`2`/`4`/`8`/`16`, `uring_file_*`
  constants, `ANIO_IO_URING_FILE_DISABLE` diagnostic switch);
  `uring_file_check(loop)` preflights the SQE route and
  `uring_file_fallback_count/error/reason` expose explicit epoll/worker-pool
  fallback accounting (reasons `1` non-io_uring, `2` probe failed, `3` raw ring
  setup failed, `4` disabled, `5` raw submission rejected, `6` composed
  whole-file helper); async `anio.file` operations run through raw opt-ring
  request kinds `25..29` when the backend is io_uring and keep current fd
  lifecycle/semantics with `ANIO_IO_URING_DISABLE=1` fallback; covered by
  `make uring-file-test` (`tests/anio_uring_file_smoke.py`, raw
  `URING_FILE_CAP`/`URING_FILE_PASS` markers, interpreter+native parity, fd
  leak checks).
- Evidence refresh for the 2026-12-22 merged slices (docs/evidence and test
  scripts only; no engine behavior or public API change):
  `docs/evidence/ANIO_EVIDENCE.md` now records reproducible local commands,
  exit codes, key raw marker lines, slice commit SHAs and date/snapshot hashes
  for io_uring multishot/provided buffers, `IO_LINK` + `CQE_SKIP_SUCCESS`,
  `SQPOLL`/`SINGLE_ISSUER`/deferred taskrun, adaptive busy-poll, DNS cache/
  resolver fallback, POSIX signal wakeup, network-advanced workers/post/
  shutdown, async TLS transport, async file worker pool and the bench-matrix
  Phase 1 gate FAIL / Phase 2 NOT_MET conclusion. Every entry is labeled
  `本地实测（命令 + 原始输出摘要）` or `未验证（...）` (macOS/BSD kqueue,
  Windows IOCP real paths for the new slices, Windows native codegen, real
  old-kernel fallback, TSan/UBSan and missing benchmark workloads are
  unverified), with no scratch/temporary directory paths. Added
  `tests/anio_evidence_refresh_smoke.py` and wired it into
  `make evidence-test`: it asserts required evidence sections/markers, parses
  the Makefile and verifies every cited target exists, verifies every cited
  commit SHA is present in `git log`, requires a non-empty explicit
  unverified checklist and prints `ANIO_EVIDENCE_REFRESH_OK` plus an evidence
  summary line. Updated the `docs/STABLE_API.md` verification status,
  `docs/API.md` and `docs/OP_MODEL.md` evidence notes. Existing assertions in
  `tests/anio_evidence_smoke.py` are unchanged.

- Negative-case and error-code matrix evidence slice (test/evidence only, no
  engine or public API semantics change): `tests/anio_negative_matrix_smoke.py`
  and `make negative-matrix-test` generate a table-driven pure-AnLang program
  (104 cases) covering loop invalid/negative/forged/freed handles, timer
  invalid parameters and cancelled/fired ids, op-model unknown/cancelled/
  cross-loop/freed ids and bad deadlines, fd duplicate/unknown/out-of-range
  registration, io_uring `ENOSYS`/`EINVAL` behavior on an epoll backend and
  `ANIO_IO_URING_DISABLE=1` probe/loop fallback, signal invalid signals and
  duplicate unregistration, DNS invalid hostnames/resolver bounds/negative
  timeout/invalid nameserver completion and deadline expiry (`err_timeout=110`),
  UDP/TCP invalid addresses/ports/fds, and worker invalid/freed/stopped loop
  parameters. Each case asserts its stable return sentinel and errno/error
  code plus fd non-growth and zero pending-op/timer/completion invariants, and
  prints `NEG_CASE ok=<api>.<case> errno=<n>` followed by
  `NEG_MATRIX_OK cases=104`. Interpreter and native (`clang build`) outputs
  are compared line by line with an AddressSanitizer/LeakSanitizer native pass
  when `libasan` is available. Updated `docs/API.md`, `docs/STABLE_API.md`,
  `docs/OP_MODEL.md` and `docs/CHANGELOG.md`; existing tests and expectations
  are unchanged.
- Pure-AnLang Linux io_uring loop-option slice (no C/C++ engine code, no new
  AnLangCode primitive): `loop_new_uring_opts(features, batch_size)` adds
  explicit opt-in bits `64` `SINGLE_ISSUER` and `128` deferred taskrun
  (`IORING_SETUP_DEFER_TASKRUN`, implying `SINGLE_ISSUER`) alongside the
  existing `8` SQPOLL option, with `uring_opt_single_issuer()` /
  `uring_opt_defer_taskrun()` constants and `uring_opt_all() == 255`
  (`io_uring_opt_capabilities()` now probes all eight bits; invalid masks/bits
  fail `0`/`EINVAL`). SQPOLL setup passes the configured `sq_thread_idle`
  (`ANIO_IO_URING_SQPOLL_IDLE`, default 1000 ms) and the raw opt ring builds
  its flags from the requested options. Kernel rejection of SQPOLL,
  `SINGLE_ISSUER` or deferred taskrun (`EPERM`/`ENOSYS`/`EINVAL` or another
  positive errno, including the incompatible SQPOLL+deferred-taskrun
  combination) no longer fails loop creation or falls back to epoll: the
  options degrade one at a time in SQPOLL -> deferred taskrun ->
  `SINGLE_ISSUER` order on the io_uring standard userspace submit path, with
  the rejected bit cleared from `loop_opt_features` and each rejection
  recorded in new `loop_opt_fallback_count(loop)` /
  `loop_opt_fallback_error(loop)` and per-option
  `loop_sqpoll_fallback_error(loop)` /
  `loop_single_issuer_fallback_error(loop)` /
  `loop_defer_taskrun_fallback_error(loop)` exports. New
  `loop_sqpoll_active(loop)` (alias of `uring_sqpoll_active`),
  `loop_single_issuer(loop)` and `loop_defer_taskrun(loop)` report the flags
  actually active on the raw opt ring; all return `false`/`0` on epoll/IOCP,
  invalid/freed loops or after degradation. Diagnostic
  `ANIO_IO_URING_SQPOLL_FORCE_ERRNO`,
  `ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO` and
  `ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO` switches simulate per-option
  kernel rejection for capability/fallback tests, while
  `ANIO_IO_URING_OPT_DISABLE` retains explicit epoll fallback (reason `10`).
  Added `tests/anio_uring_sqpoll_smoke.py` and `make uring-sqpoll-test`
  (interpreter + native parity, raw `SQPOLL_CAP`/`SQPOLL_PASS` markers, option
  parsing, capability detection, real + simulated restricted-kernel fallback
  and errno/count checks, epoll/io_uring timer/pipe/op/submit_nop completion
  correctness, explicit epoll fallback and per-case `/proc/self/fd` leak
  checks). Updated `docs/STABLE_API.md`, `docs/API.md`, `docs/OP_MODEL.md`,
  `docs/ANLANG.md`, `docs/ROADMAP.md` and the opt-in smoke invalid-bit test
  for the new valid bits.
- Pure-AnLang Linux io_uring adaptive busy-poll slice (no C/C++ engine code, no
  new AnLangCode primitive): `uring_set_busy_poll(loop, spin_us)` configures a
  bounded user-space busy-poll window (microseconds) for io_uring loops,
  clamped to `uring_busy_poll_max_us()` (`1000`) with the raw requested value
  recorded; `uring_busy_poll_window(loop)` and
  `uring_busy_poll_requested(loop)` expose the effective/requested values and
  `uring_busy_poll_spins/hits/misses(loop)` count windows attempted, windows
  that observed a completion and windows that expired. At `poll_io_uring`
  entry, before a blocking wait and only when a nonzero window is configured,
  the loop spins for at most the window using non-blocking
  `io_uring_enter(GETEVENTS, min_complete=0)` plus mapped CQ tail/head
  availability checks on the raw ring (and non-blocking submit +
  `io_uring_peek` snapshot on the high-level ring); a hit skips the blocking
  wait (no internal timeout SQE), a miss falls through to the unchanged
  blocking wait, and window `0`/unset keeps the exact existing behavior with
  zero spins. Requested values above the max are clamped; negative or
  `> u32` max fail with `EINVAL`; freed/stale/invalid loops return
  `false`/`EBADF` and read zero from every query; epoll/IOCP loops return
  `false`/`ENOSYS`, read zero counters and preserve existing semantics,
  including explicit `ANIO_IO_URING_DISABLE=1` epoll fallback loops. This is
  user-space adaptive polling only: it does not enable, require or claim
  kernel busy-poll/`IORING_SETUP_SQPOLL` privileges (bit `8` SQPOLL remains a
  separate opt-in feature with its own probe/fallback). `src/anio_uring.anl`
  (`anio.uring`) forwards `busy_poll_max_us`, `set_busy_poll`,
  `busy_poll_window/requested/spins/hits/misses`; the internal
  `src/anio_uring_core.anl` adds the mapped CQ-availability helper
  (`raw_ring_cq_pending`). Added `tests/anio_uring_busypoll_smoke.py` and
  `make uring-busypoll-test` (positive hit/timeout miss, window `0`/unset,
  clamp + requested recording, negative/freed validation, epoll and
  `ANIO_IO_URING_DISABLE=1` fallback, facade forwarders, fd leak and pending
  zero checks, interpreter/native output parity and native ASan/LSan when
  available). Updated `docs/ROADMAP.md`, `docs/OP_MODEL.md`, `docs/API.md` and
  `docs/STABLE_API.md`.
- Deterministic randomized op-model parity fuzz slice: added
  `bench/anl/anio_parity_fuzz.anl`, `tests/anio_parity_fuzz_smoke.py` and
  `make parity-fuzz-test` (plus a CI step). Fixed seeds expand to identical
  pseudo-random operation sequences executed on an epoll loop and a requested
  io_uring loop (including the `ANIO_IO_URING_DISABLE=1` epoll fallback); each
  step writes a canonical 13-field trace compared record-by-record for ready
  results, completion events, errors, timer/pending counters and fd-leak
  invariants. Native full corpus reports
  `PARITY_FUZZ seeds=16 steps=1664 mismatches=0`; interpreter/native stdout
  parity is checked on a bounded 4x12 prefix (the evaluator limits execution
  to 1,000,000 steps) and the fallback path records `actual=1
  fallback_errno=38` with zero mismatches. The driver model documents that
  direct drains of a registered fd between readiness polls are deferred to
  keep epoll level-triggered readiness and io_uring one-shot `POLL_ADD`
  latching deterministic. Updated `docs/API.md` and `docs/ROADMAP.md`. No
  public API changed.
- Pure-AnLang Linux io_uring persistent multishot accept/recv + provided-buffer
  slice (no C/C++ engine code, no new AnLangCode primitive): `src/anio.anl`
  extends the Phase 2 raw-opt path so one armed multishot accept/recv request
  keeps delivering `IORING_CQE_F_MORE` completions without re-arming, provided
  buffers are returned only after the payload copy, buffer exhaustion surfaces
  `ENOBUFS`, and cancellation queues `IORING_OP_ASYNC_CANCEL` with dead-letter
  and slot cleanup. Provided buffers select `IORING_REGISTER_PBUF_RING` (mode
  `1`) when available and fall back to legacy `IORING_OP_PROVIDE_BUFFERS`
  (mode `2`) on `ENOSYS`/`EINVAL`/`EOPNOTSUPP` (or
  `ANIO_IO_URING_PBUF_LEGACY=1`). Duplicate arm on an active fd returns
  `EBUSY`; invalid ring sizes/bgid return `EINVAL`; missing ring returns
  `EINVAL`; freed/stale loops reject every API with `EBADF`/sentinel values.
  Kernels lacking multishot (`ENOSYS`/`EINVAL`/`EOPNOTSUPP` or inactive bit)
  degrade `submit_accept_multi`/`submit_recv_multi` to per-operation
  `submit_accept`/`submit_recv` and record the reason in new
  `uring_multishot_fallback_count(loop)` /
  `uring_multishot_fallback_error(loop)` exports; new `uring_pbuf_mode(loop)`
  reports the active provided-buffer mechanism. `src/anio_uring.anl`
  (`anio.uring`) forwards the multishot/provided-buffer subset
  (`submit_accept_multi`, `submit_recv_multi`, `setup_buf_ring`,
  `buf_ring_mode`, `multishot_fallback_count/error`,
  `multishot_accept_cqes`, `multishot_recv_cqes`, `async_cancels`). Raw-only
  `poll` now waits on the raw opt ring so multishot completions are delivered
  immediately. Added `tests/anio_uring_multishot_smoke.py` and
  `make uring-multishot-test` (interpreter+native parity split into per-case
  processes, epoll fallback consistency, cancellation/close cleanup and fd
  leak check, duplicate arm/closed loop/invalid ring size/buffer exhaustion
  negatives, forced legacy PROVIDE_BUFFERS flow) and
  `bench/anl/anio_uring_multishot_bench.anl` producing schema-1 before/after
  JSON. Archived measured sample
  `bench/results/linux-uring-multishot-2026-12-22-zwy-unbuntu26.json` on
  `Linux 7.3.0-15-generic` (PBUF_RING mode 1 selected, legacy mode 2 verified):
  accept 165,915 -> 359,640 conns/s (2.168x), recv 48.03 -> 704.99 MB/s
  (14.677x), geomean 5.640x, slice target PASS; full Phase 2 (three workload
  classes + libuv/Asio) not claimed. Updated `docs/STABLE_API.md`,
  `docs/API.md`, `docs/OP_MODEL.md`, `docs/BENCHMARKS.md` and
  `docs/ROADMAP.md`.
- Pure-AnLang io_uring link chains and `IOSQE_CQE_SKIP_SUCCESS`:
  `submit_write_shutdown_close(loop, fd, buf, len, offset, how, skip_mask,
  token, deadline_ms)` submits linked `write -> shutdown -> close` SQEs on the
  raw ring (lazily created on standard io_uring loops, write payload staged in a
  loop-owned host mapping for interpreter/native parity) and returns a chain id.
  A failure short-circuits follow-up ops with stable
  `result -1, error err_chain_cancelled()` (`125`), while the failing op reports
  its own errno; `IOSQE_CQE_SKIP_SUCCESS` (`skip_mask` bits `1`/`2`, or the
  extended `submit_write_ex`/`submit_shutdown`/`submit_close_ex` SQE-flag
  helpers) suppresses successful CQEs and reports only failures, with
  `iosqe_io_link()`/`iosqe_cqe_skip_success()` constants and
  `err_chain_cancelled()`. Added chain status queries
  (`uring_chain_state/error/failed_index/ops/completed/cancelled/op_id`),
  loop counters (`uring_link_chains*`, `uring_link_cancelled_ops`,
  `uring_skip_success_submits/errors`), link probes
  (`io_uring_link_probe/capabilities/capability_error`,
  `uring_link_feature_*`) and `anio.uring` facade forwarders. The epoll
  fallback backend executes chains sequentially in order with identical
  completion results/errors and chain status and rejects standalone manual
  `IOSQE_IO_LINK` with `ENOSYS`. Fixed `loop_new`/`loop_new_with_backend(3)` to
  flush the post-queue poll registration at creation so `uring_flush` reports
  only caller submissions. Added `tests/anio_uring_link_smoke.py` and
  `make uring-link-test` (interpreter + native parity, epoll/io_uring/fallback,
  positive chain, failure short-circuit at op 0/1, no success CQE for skip,
  negative/boundary validation, ASan/LSan pass when available). Updated
  `docs/API.md`, `docs/OP_MODEL.md` and `docs/STABLE_API.md`.

- Pure-AnLang Linux io_uring Phase 2 optimization slice (no C/C++ engine code,
  no new AnLangCode primitive): `loop_new_uring_opts(features, batch_size)`
  and `io_uring_opt_capabilities()` / `io_uring_opt_capability_error(feature)`
  probe and enable optional batching (`1`), registered files (`2`), registered
  buffers (`4`), SQPOLL (`8`), multishot accept (`16`) and multishot recv
  (`32`). Unavailable registered/ring features (or requested features disabled
  by `ANIO_IO_URING_OPT_DISABLE`) fall back explicitly to epoll recording the
  positive errno in `loop_fallback_error` and a new `loop_fallback_reason`
  code (SQPOLL/SINGLE_ISSUER/deferred-taskrun rejections later degrade on
  io_uring as described in the loop-option slice above); opt-in loops
  expose `loop_opt_features`/`loop_batch_size`, batched submit/harvest
  (`uring_flush`, `uring_set_batch_size`, `submit_nop`, batch counters), fixed
  file/buffer reuse (`uring_register_file`, `uring_register_buffers`,
  `uring_unregister_buffers`, `submit_read/write_file_fixed`,
  `submit_read/write_fixed`), SQPOLL (`uring_sqpoll_active`) and multishot
  accept/recv with a provided buffer ring (`uring_setup_buf_ring`,
  `submit_accept_multi`, `submit_recv_multi`, `IORING_OP_ASYNC_CANCEL` for raw
  ops, dead-letter cleanup and resource recycling). The internal
  `anio.uring_core` module maps a raw ring via `std.os` `io_uring_setup` +
  `mmap_shared`/`munmap` with host buffer pools/staging so interpreter and
  native modes stay in parity. Added `tests/anio_uring_opt_smoke.py` and
  `make uring-opt-test` (capability/SKIP reporting, explicit fallback checks,
  batching, fixed files/buffers, SQPOLL, multishot accept/recv, interpreter ==
  native functional output, and the reproducible pure-AnLang
  `bench/anl/anio_uring_opt_bench.anl` schema-1 throughput/latency comparison
  JSON with lenient positive, strict negative and `ANIO_IO_URING_DISABLE=1`
  skip/fallback gate runs). Archived the measured native sample
  `bench/results/linux-uring-opt-2026-12-22-zwy-unbuntu26.json`: `op` parity
  1.001x throughput / 0.924x p99 vs epoll, `nop_batch` batch16 vs batch1
  1.198x throughput / 0.585x p99, `fixed_io` 851,825.6 ops/s p50 9.2 us
  (no Phase 2 +30-50% target claim). Updated `docs/OP_MODEL.md`,
  `docs/API.md`, `docs/STABLE_API.md`, `docs/BENCHMARKS.md` and
  `docs/ANLANG.md`.

### Fixed

- io_uring/interpreter deadline-race abort in `src/anio.anl` (commit
  `2262d84bef9d35404e64f6b8bf1d0e428f8ae9f1`): `poll` for epoll, IOCP and io_uring now harvests I/O
  completions/readiness and dispatches ready action ops before calling
  `op_expire_due`. Previously `poll_io_uring` expired pending operations first;
  in interpreter mode `submit_query` plus one poll iteration can exceed the
  1000 ms operation deadline, so an already-queued DNS reply CQE was discarded
  as `error 110 (err_timeout())`, failing the `op_error == 0` / `take_result > 0`
  assertion with `E_CONTROL_FLOW [EVAL] ... program aborted`. A completion
  observed in the same poll now wins over an elapsed deadline while operations
  with no observed completion still expire with `result 0`, `error 110`; no
  loop state-block, request-slot or public API change. Adds
  `tests/anio_uring_eval_abort_smoke.py` and `make uring-eval-abort-test`
  (also run first by `make dns-cache-test`), covering the deterministic race
  and the silent-peer timeout on epoll/io_uring in interpreter/native modes.
  Raw verification: pre-fix `make dns-cache-test` printed
  `E_CONTROL_FLOW [EVAL] at 99795:11: program aborted`; post-fix it prints
  `anio dns cache smoke ok (interpreter + native, backends=[1, 3], mock
  queries=88, dropped=12, silent queries=8)` and the new target prints
  `anio uring eval abort smoke ok (interpreter + native, backends=[1, 3],
  backend runs=[1, 1, 3, 3], mock queries=4, silent queries=4)`. Updated
  `docs/LOOP_STATE.md`, `docs/ROADMAP.md`, `docs/OP_MODEL.md`, `docs/API.md`,
  `docs/ANLANG.md` and `docs/STABLE_API.md`.

### Changed

- Timer store rewritten in pure AnLang as a tickless hierarchical timing wheel
  (6 levels x 64 buckets at 1 ms tick, saturating far-deadline handling) with a
  growable `bytes` table of 32-byte slot records (free-list reuse, 64 initial
  slots doubling up to 524288), an open-addressed id-hash `bytes` table
  (128 entries doubling up to 1048576) for O(1) `timer_stop` lookup/unlink, a
  FIFO due list and lazy horizon recomputation; the public
  `timer_start`/`timer_stop`/`timer_count` API, timer ids/tokens, 64-timer
  per-poll cap and repeating timer semantics are unchanged. Added
  `tests/anio_perf_timer_smoke.py` and `make perf-timer-test` (interpreter +
  native correctness for repeat/cancel/large timer counts/expiry ordering
  across wheel levels/large deadlines, deterministic same-workload A/B native
  microbenchmark against the pre-wheel baseline with loose regression floors
  and `PERF_TIMER_OK` marker; CI runs it), and updated `docs/API.md`,
  `docs/ANLANG.md`, `docs/ARCHITECTURE.md`, `docs/OP_MODEL.md`,
  `docs/STABLE_API.md`, `docs/ROADMAP.md`, `docs/BENCHMARKS.md` and this file.
- Migrated loop state and fixed loop tables to `std.mem` arenas: the
  sequence/state block, ready table, op table, completion queue and IOCP
  registration/pending/metadata tables now live in one `std.mem` arena per
  loop, while the growable timer heap keeps in-place capacity reuse (growth
  doubles and `timer_stop` compacts). Loop handles are generation-tagged arena
  handles validated with `bytes.is_live` plus a stored self handle/magic, so
  `loop_free` releases the arena and all loop-owned buffers with no 80/256-byte
  tombstone header leak, and stale/forged/freed handles are rejected
  deterministically (including when allocations reuse an arena address). The
  epoll `poll`/timer hot path keeps zero allocation and uses bounds-checked
  indices with unchecked table loads/stores after validation.
- Phase 2 engine hot-path slice merged onto the arena/io_uring/DNS/TLS engine:
  timer heap records are 24 bytes with geometric `bytes.reserve`/`bytes.set_len`
  growth and zero-delay timers use an immediate deadline fast path; ready
  entries are written inline and IOCP metadata is cleared only when present;
  op records are 96 bytes and the op table grows geometrically up to 16384
  slots; idle epoll `poll` skips clock reads, wait computation and op scans
  when no timers or pending ops exist. The slice's same-host 9-repetition full
  benchmark at commits `9fd8312` -> `ca230be` measured timer storm 4.94M ->
  16.74M timers/s (3.39x) and TCP echo +6-9% across all cells; see
  `docs/BENCHMARKS.md` for the provenance and merged-tree verification.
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
- DNS cache and resolver expansion in `anio.dns` (`src/anio_dns.anl`, pure
  AnLang): resolver configs now hold up to 8 IPv4 nameservers with per-attempt
  timeout override (`resolver_set_timeout_ms`, max 600000 ms), attempt rounds
  (`resolver_set_attempts`, default 2, max 8), starting-nameserver rotation
  (`resolver_set_rotate`) and list accessors/mutators
  (`resolver_nameserver_count/ip/port`, `resolver_add_nameserver`,
  `resolver_attempts`, `resolver_timeout_ms`, `resolver_rotate`,
  `resolver_max_nameservers/default_attempts/max_attempts/max_timeout_ms`);
  `resolver_parse_text`/`resolver_load` parse all valid resolv.conf
  `nameserver` lines plus `options attempts/timeout/rotate`; async queries add
  `submit_query_with_index`, multi-nameserver timeout fallback/retry in
  `resolve_with`, CNAME answer-chain following with loop/hop protection in
  `resolve_follow`, and cache-integrated resolution in `resolve_with_cache`.
  The bounded TTL/LRU cache adds configurable negative caching
  (`cache_set_negative_ttl`/`cache_negative_ttl`, `cache_put_negative`,
  `cache_max_negative_ttl`), entry kind queries (`cache_entry_kind`,
  `cache_entry_positive/negative`), expiry purge and live counts
  (`cache_purge_expired`, `cache_live_count`); wire parsing now rejects
  packets >65535 bytes, >16 questions, >512 answer/authority/additional
  entries, compression pointers below offset 12 or pointing at themselves, and
  out-of-bounds sections/rdata. Adds `tests/anio_dns_cache_smoke.py` and
  `make dns-cache-test` covering the new cache, resolv.conf, AAAA/CNAME,
  fallback/retry, cancellation/timeout and malformed-packet behaviour in
  interpreter and native modes on epoll and io_uring; updates
  `docs/API.md`, `docs/OP_MODEL.md` and `docs/STABLE_API.md`.
- Phase 2 performance regression smoke (`tests/anio_perf_smoke.py`,
  `make perf-test`): verifies timer batch/order/cancel/growth, ready accessors,
  op record reuse/deadline expiry in interpreter and native modes, and runs
  native timer-storm and TCP-echo benchmarks against conservative throughput
  floors.
- io_uring stress and robustness verification slice (pure AnLang tests and
  Makefile; no C/C++ engine code): added `tests/anio_uring_stress_smoke.py` and
  `make uring-stress-test` covering both Linux epoll and io_uring loop
  backends with a parity profile (reduced identical workload in interpreter
  and native, outputs compared byte-for-byte) and a high-count full profile
  (native-only because of the interpreter's fixed 1,000,000-step budget,
  matching the benchmark policy). Coverage includes thousands of op
  begin/finish/cancel cycles and op-table growth batches, deadline expiry
  batches, cancellation/deadline dead-letter reclaim, one-shot and repeating
  timer storms, fd register/unregister cycles with late poll dead-letters,
  loop create/destroy cycles exceeding the 64-slot ring table, counter
  invariants (`pending_requests`, `dead_letters`, `cq_harvested`, `cancels`,
  `loop_timeouts`, op/completion counts) and a `/proc/self/fd` leak check;
  error paths cover negative/unknown fds, duplicate finish/cancel, closed-fd
  `EBADF` completion, raw `std.os` ring and loop request/fd-table `EAGAIN`
  saturation with recovery, and a separate-process
  `ANIO_IO_URING_DISABLE=1` explicit `ENOSYS` fallback/skip case. Native full
  runs are repeated under AddressSanitizer/LeakSanitizer when `libasan` is
  available. Updated `docs/API.md`, `docs/OP_MODEL.md`, `docs/STABLE_API.md`
  and `docs/ANLANG.md`.
- Cross-thread wakeup and POSIX signal integration slice (pure AnLang, no C/C++
  engine code): `anio` now supports thread-safe `loop_post`/
  `loop_post_cancel`/`loop_post_stop`/`loop_wake` on both Linux epoll and
  io_uring via a loop-owned nonblocking pipe (bursts beyond the 128-entry ready
  cap stay queued for later polls, cross-thread timer wakeups preserve pending
  timers, stop/cancel races and repeated `loop_free` are safe), and adds
  `event_signal()` (16), `signal_kind()` (4120), `signal_start`, `signal_stop`
  and `signal_count` backed by a lazily created loop-owned nonblocking
  self-pipe and AnLangCode `std.process.signal_watch`/`signal_unwatch`
  handlers. New module `anio.signal` (`src/anio_signal.anl`: `kind`,
  `event_signal`, `sig_int`/`sig_term`/`sig_usr1`, `start`, `stop`/`cancel`,
  `count`, `dispatch` fnref callbacks) exposes SIGINT/SIGTERM/SIGUSR1 and other
  catchable signals as one-shot pending ops completed with a completion record
  and a signal ready entry (`event_signal` = 16, `ready_result` = signal,
  `ready_op`/`ready_token` = watch op id); cancellation before/after raise
  suppresses delivery, `loop_shutdown` cancels pending watches and `loop_free`
  unwatches remaining handlers and closes the self-pipe. Loop state block grew
  from 288 to 384 bytes and epoll now allocates the ready-metadata region to
  match IOCP/io_uring completion metadata. Added
  `tests/anio_signal_wakeup_smoke.py` and `make signal-wakeup-test`
  (interpreter + native parity and a native AddressSanitizer/LeakSanitizer
  pass, with explicit `SKIP io_uring unavailable` when unsupported). Updated
  `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md` and
  `docs/ANLANG.md`.
- Phase 1/2 benchmark acceptance matrix expansion (pure AnLang engine; no
  C/C++ engine code): added `bench/anl/anio_timer_cancel_bench.anl`,
  `bench/anl/anio_udp_echo.anl` and `bench/anl/anio_dns_burst.anl` plus
  same-workload libuv/Asio reference drivers for timer cancellation, UDP echo
  and raw-UDP DNS burst (`bench/ref/uv_*`, `bench/ref/asio_*`), and
  `bench/dns_mock.py` local mock resolver. `bench/runner.py`/`bench/run.sh`
  gained a `--matrix` mode, schema-2 JSON with raw per-repetition runs,
  kernel/compiler/flags/dependency metadata, medians, RSS per 1k
  timers/connections metrics, a Phase 1 parity gate (throughput >= 0.97x,
  p50/p99 <= 1.05x, RSS <= 1.05x, geomean >= 1.00x) and an explicit Phase 2
  +30-50% target evaluation with unverified workload markers. Added
  `tests/anio_bench_matrix_smoke.py` and `make bench-matrix-test` (quick
  interpreter+native smoke, then `bench/run.sh --matrix --reps 5`, plus
  independent median/gate/status/Markdown validation). New result
  `bench/results/2026-12-22-zwy-unbuntu26.json` reports Phase 1 gate **FAIL**
  honestly (only the 1k concurrent DNS burst cell fails: 0.074x throughput /
  16.72x p99 at 65.1 MiB RSS; all timer, cancellation, TCP, UDP and RSS cells
  pass) and Phase 2 **NOT_MET** (+2.6% geomean throughput uplift, +10.9% p99
  reduction), with pipelined request/response, file I/O, repeating timers,
  larger TCP cells and DNS warm-cache lookups marked unverified. Updated
  `docs/BENCHMARKS.md` with the full matrix tables and root-cause notes,
  plus `docs/API.md`, `docs/STABLE_API.md`, `docs/OP_MODEL.md`,
  `docs/REFERENCE_IMPLS.md`, `docs/evidence/ANIO_EVIDENCE.md` and archived the
  prior 2026-12-22 reps9 result under `docs/evidence/`.
- Cross-platform evidence kit: `tests/anio_evidence_smoke.py` (pure-AnLang
  consistency probe covering loop wake/stop, timers, op model/deadline/cancel,
  and TCP loopback echo on epoll and IOCP, plus artifact validation and VM
  staging/screenshot capture), `make evidence-test`, `make evidence-linux`,
  `make evidence-vm-test` and `make evidence-bench`.
- `docs/evidence/ANIO_EVIDENCE.md` capability matrix (Linux epoll passed,
  Windows 10 IOCP interpreter subset passed, io_uring/kqueue unverified) with
  raw logs, binary/commit hashes, Windows VM screenshot
  (`docs/evidence/win10-iocp-desktop.png`) and rerun libuv/Asio benchmark
  JSON/markdown/logs for 2026-12-22. The reruns report the Phase 1 gate FAIL
  on one tail-latency cell each instead of hiding the result; no Phase 2 claim.
- `tests/anio_iocp_smoke.py` timer check now retries bounded poll iterations
  for an 80 ms timer so the Windows interpreter's coarse clock granularity does
  not cause flakes on the VM; it still asserts the same token/event/result.

- Network-advanced vertical slice (pure AnLang, no C/C++): multiple
  independent listeners on distinct ports (including ephemeral `port 0`) each
  served by its own loop + `std.thread` worker; new `anio.worker` module
  (`src/anio_worker.anl`: `poll_bounded`, `run_until_stopped`, `shutdown`) for
  driving one loop per worker thread; thread-safe cross-thread APIs
  `loop_post` (ready-event post queue), `loop_post_cancel`, `loop_post_stop`
  and `loop_shutdown` with an epoll nonblocking-pipe post queue (32-byte
  records drained on token-0 wakeup, bounded ready-list delivery; IOCP
  ready-event posts via `iocp_post`) and loop-thread graceful shutdown
  cancelling pending ops, clearing timers, unregistering action fds and
  waking a blocked `poll`. Adds `tests/anio_net_advanced_smoke.py` and
  `make net-advanced-test` covering multi-listener workers on distinct ports,
  multi-worker loopback stress through `anio.op_tcp`, cross-thread post/wakeup/
  cancel/stop, graceful shutdown and `anio.worker` helpers in interpreter and
  native modes. Documented gaps: `SO_REUSEPORT` same-port multi-listener
  binding is not implemented because AnLangCode `std.os` does not expose the
  socket option (use distinct listeners/ports), and OS signal handler/
  `signalfd` integration is not exposed by `std.os` (cross-thread
  `loop_post_stop`/`loop_wake`/`loop_post_cancel` provide the signal-style
  wakeup/cancel path). `loop_post_cancel`/`loop_post_stop` return `false` on
  the IOCP backend in this slice.
- Async TLS transport module `anio.tls` (`src/anio_tls.anl`, pure AnLang, no
  C/C++ engine code): wraps AnLangCode `std.tls` stepwise memory-BIO handles
  over a caller-owned non-blocking TCP fd with op kinds `4110` handshake,
  `4111` read and `4112` write and action `aux3 = 6` (fd unregister plus
  op-owned output-buffer cleanup on finish/cancel/expiry, caller fd never
  closed). Adds `client_new`/`client_new_ticket` and `server_ctx_*`/`server_new`
  constructors, `handshake_start`/`read_start`/`write_start`, `step`, `cancel`,
  `close`, `op_data`, connection state accessors, session ticket
  save/offer/query wrappers, provider metadata queries and stable TLS error
  codes `100001..100009` (plus `err_timeout()` `110`). Implements non-blocking
  `recv_into`/`read_step` and `write_step`/`send_from` with partial-write
  offsets and `EAGAIN`/`EWOULDBLOCK`/`EINTR` fallback, bounded `max_len`
  decrypted read buffering, peer `close_notify` EOF semantics, deterministic
  timeout/cancellation cleanup and provider fallback (`provider_last_error()`).
  Linux epoll only; the stepwise `std.tls` API has no `close_notify` output
  primitive (minimal documented gap). Adds `tests/anio_tls_transport_smoke.py`
  and `make tls-transport-test` covering real loopback TLS handshake/echo,
  ALPN/SNI, multi-record payloads, read buffering, write backpressure,
  session resumption, timeout, cancel, error, close and provider fallback in
  interpreter and native modes, plus docs updates (`API.md`, `STABLE_API.md`,
  `OP_MODEL.md`, `ANLANG.md`, `STDLIB_CONTRACT.md`).
- Linux io_uring vs epoll benchmark slice (pure AnLang, no C/C++): adds
  `bench/run_uring.sh` + `bench/uring_runner.py` with pure-AnLang drivers
  `bench/anl/anio_op_bench.anl` (op lifecycle `op_begin`/`op_finish` with
  per-batch completion verification/clear and `poll(0)`) and
  `bench/anl/anio_uring_probe.anl`, plus additive `backend=`/`fallback_errno=`
  fields in the existing timer/TCP driver `BENCH_RESULT` lines. Runs timer
  storm, loopback TCP echo and op throughput on epoll vs io_uring with
  p50/p99/max latency, CPU% and max RSS, writes schema-1
  `bench/results/linux-<date>-<tag>.json` (+ `.md`), evaluates a configurable
  io_uring/epoll gate (default throughput >= 0.97x, p50/p99 <= 1.05x) that
  prints measured values and exits non-zero on failure, records the Phase 2
  +30-50% evaluation separately, and marks unavailable/fallback io_uring rows
  as `skip` with `SKIP`/`fallback=epoll` markers (including
  `ANIO_IO_URING_DISABLE=1`) instead of fabricating metrics. Adds
  `tests/anio_uring_bench_smoke.py` and `make uring-bench-test` (positive JSON,
  negative threshold gate, disabled skip/fallback, interpreter+native
  timer/op correctness) and `make uring-bench`. Publishes measured results in
  `bench/results/linux-2026-12-22-zwy-unbuntu26.json` and
  `docs/BENCHMARKS.md`: timer ~1.02x and op ~1.03x throughput vs epoll, TCP
  0.73-0.80x throughput with p99 1.06-1.59x (gate FAIL on TCP), geomean
  throughput uplift -15.24% and p99 11.23% worse, so the Phase 2 +30-50%
  target is explicitly NOT MET; compares against the existing libuv/Asio
  baseline data and explains the gap (no multishot/SQPOLL/provided
  buffers/registered files, per-readiness poll_add re-arm and 128-slot/64-fd
  bounds). `tests/anio_evidence_smoke.py` now selects the Phase 1 reference
  benchmark JSON by its `deps` block so the new `linux-*.json` artifact does
  not shadow it. Updates `docs/API.md`, `docs/STABLE_API.md`,
  `docs/OP_MODEL.md` and `docs/BENCHMARKS.md`.
- Linux io_uring loop backend in pure AnLang (`src/anio.anl` backend id `3`,
  provider facade `anio.uring` in `src/anio_uring.anl`, raw availability probe
  in `src/anio_uring_core.anl`): uses `std.os` io_uring primitives
  (`io_uring_setup`/`enter`/`register` probe plus
  `io_uring_init`/`prep_read`/`prep_write`/`prep_poll`/`prep_timeout`/
  `prep_close`/`prep_accept`/`prep_connect`/`submit`/`peek`/`result`/
  `user_data`/`destroy`) with interpreter/native parity and no C/C++ engine
  code. Adds provider selection via `loop_new_with_backend(0..3)`,
  `backend_*` constants and `ANIO_BACKEND` (`epoll` default, `io_uring`/`uring`
  and `auto` with explicit epoll fallback recording `loop_fallback_error`,
  `iocp`, unknown -> `EINVAL`), `ANIO_IO_URING_DISABLE=1` explicit ENOSYS
  fallback testing, and io_uring operations `submit_read`/`submit_write`
  (zero-copy caller `bytes` buffers), `submit_recv`/`submit_send`/`submit_accept`/
  `submit_connect` legacy dispatch, `submit_poll`, `submit_close` (fd ownership
  transfer), `submit_timeout` (err_timeout `110`), completion-queue mapping
  into completion records and ready metadata (`ready_result`/`ready_error`/
  `ready_op`/`ready_data`), tracked internal wait timeouts, deferred
  completion delivery when the 4096-record queue is full, and
  cancellation/dead-letter cleanup for late CQEs (`io_uring_dead_letters`,
  `io_uring_cq_harvested`, `io_uring_pending_requests`, `io_uring_cancels`,
  `io_uring_loop_timeouts`). Adds `tests/anio_uring_smoke.py` and
  `make uring-test` covering real Linux epoll+io_uring dual backends, raw
  setup/enter/register, all listed ops, cancel/dead-letter cleanup, provider
  env selection and explicit unavailable fallback/skip in interpreter and
  native modes, and updates `docs/API.md`, `docs/OP_MODEL.md` and
  `docs/STABLE_API.md`.
- Async DNS module `anio.dns` (`src/anio_dns.anl`, pure AnLang): DNS wire
  builder/parser for A/AAAA/CNAME with compressed names, TTLs, TC/rcode
  reporting and malformed-packet rejection; resolver config handles with
  explicit IPv4 address/port and optional `/etc/resolv.conf` text/file loading;
  a bounded TTL/LRU response cache interface; and async queries over loop-owned
  connected UDP sockets using op kind `4101`, action `aux3 = 5` (receive
  dispatch in `src/anio.anl` with loop-owned fd close and buffer cleanup on
  completion/deadline/cancel), `submit_query`/`submit_query_with`,
  `op_response`/`take_result`, and `resolve`/`resolve_with` convenience
  helpers. Adds `tests/anio_dns_smoke.py` and `make dns-test` covering wire
  vectors, bad packets, resolver config, cache TTL/LRU, local UDP mock
  A/AAAA/CNAME/NXDOMAIN/TC/malformed/id-mismatch queries, deadline timeout and
  deterministic cancellation in interpreter and native modes.
- `tests/anio_mem_smoke.py` and `make mem-test`: repeated loop/op/timer
  create/release cycles, stale/freed/forged handle rejection (including live
  non-loop `bytes` handles and tagged forgeries), op-slot growth/reuse,
  timer-heap capacity reuse and pending-resource cleanup, run on interpreter
  and native backends plus a native AddressSanitizer/LeakSanitizer pass.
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