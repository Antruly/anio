# anio cross-platform and performance evidence

Status: **partial, evidence-backed**. This document records what was actually
run on this machine and in the local Windows 10 VM, what passed, what failed,
and what remains unverified. A capability is local-measured (`本地实测`) only
when a raw log, benchmark result, command/exit-code record or screenshot in
this directory backs it. Platforms or paths without a run are `未验证`
(`unverified`), never `passed`.

Historical baseline evidence was collected on 2026-12-22 from branch
`feat/anio-evidence` at anio engine commit
`b39852f92b27fcf8e05e834b19e4261a61d4123a` (`src/anio.anl` SHA-256
`a9c524bac5b9384b9761d27c8b92287bdc715e15f588e09751cf2ea076a10e50`).
The 2026-12-22 slice refresh below was collected on 2026-12-22 from branch
`feat/anio-evidence-refresh` at snapshot commit
`4d98c0abc7b40a09df78175767d9dbd0d061d9e9` (`src/anio.anl` SHA-256
`6d02711370b57910e07bf42e7b04a89d6a901a0372c16ca894e8b05a4575a88a`,
`src/anio_uring.anl` SHA-256
`2b3ac8747a807044ace0871f64134ed4a21762c6f78d4fae269fc3d960ebfeae`,
`src/anio_dns.anl` SHA-256
`b9381969d10e5fce9923970b65c323151540281421c8c774f127749e6755bf7d`,
`src/anio_signal.anl` SHA-256
`4a40f114032aa5fe3402a3ec5775bc0733901d07389ebc0ff77fd51be27bf19f`,
`src/anio_worker.anl` SHA-256
`ce9a8e17c45428f9c03c10a8f7860ea2e4a4b4ff1526a3764224f4dca1ff04d2`,
`src/anio_tls.anl` SHA-256
`3ff650f96a33251169ab660aed74cddf49a637c14d811411655ed95dd3155d87`,
`src/anio_file.anl` SHA-256
`fc3cbee7a38fc24c6b401a8f17fa86bc872d7ab66957565a285cd503b3e339a6`).
The refresh adds docs, evidence and test-script validation only; it does not
change engine behavior or public API.

A second 2026-12-22 slice refresh (attempt 2) was collected from branch
`feat/anio-evidence-refresh-2` at main baseline commit
`063d9926a3b059d27d2f8afb808386a019bdb6fc` (which includes loop-state docs
commit `075e09e2bc7a9612caad7406f983700273e9efd6`). It adds evidence entries
for loop idle/prepare/check hooks, UDP IPv4 multicast, unconnected UDP,
io_uring registered fixed-file reuse, the negative-case/error-code matrix and
the deterministic op-model parity fuzz, and records the current-baseline
`make dns-cache-test` failure as `未验证（失败...）` without modifying the
engine. This refresh again changes docs, evidence and test scripts only.

A third 2026-12-22 slice refresh (attempt 3) was collected from branch
`feat/anio-evidence-refresh-3` at baseline commit
`5922b27521c13f6d5200233f31e15d92ae93d779` (which includes the poll
expiry-vs-harvest fix `2262d84bef9d35404e64f6b8bf1d0e428f8ae9f1`, its
documentation commit `2789fa4c7e3a6e90e6e9dd1df1fd06682c4cd59d`, and the
io_uring batch submit/harvest coalescing slice
`5922b27521c13f6d5200233f31e15d92ae93d779`). It moves `dns-cache-test` from
the attempt-2 `未验证（失败）` record to local-measured pass with raw output and
reproduction command, adds the `uring-batch-test` slice evidence (raw log and
markers) and keeps the historical attempt-2 failure note with
`E_CONTROL_FLOW [EVAL]` for traceability. This refresh changes docs, evidence
and test scripts only; it does not modify the engine or public API.

A fourth 2026-12-22 slice refresh (attempt 4) was collected from branch
`feat/anio-evidence-refresh-4` at baseline commit
`dcbfc5444ae8901cc8297a103c515f10735eaf5f` (which includes the merged slices
`18b06e963a55ac6ae8805cdc070905d426122f24` pure-AnLang `anio.simd` scan/copy,
`754ba802e656c78acb4c804c7bb2fedd2ef9dd09` benchmark workload expansion,
`98aa81c380fcc0e5340c439e2c7fd9fe716e9a51` fire-and-forget
`IOSQE_CQE_SKIP_SUCCESS`, `823c301738392506de6fa13b8abed56ad0ddfbe9` +
`dcbfc5444ae8901cc8297a103c515f10735eaf5f` cancellation semantics, and
`124cf4be6385ae718186a6c7ef3bb6f6d39bac94` +
`59c76ae5990dd3ccefb9cf66a0baad6ec3ae711a` DNS-over-TCP fallback/EDNS(0)).
It adds local-measured slice rows with commands, exit codes, raw output and
raw logs for cancellation semantics (`CANCEL_SEMANTICS_OK`), CQE_SKIP_SUCCESS
(`URING_CQE_SKIP_OK`), SIMD scan/copy (`SIMD_SCAN_CAPS`) and benchmark
workloads (`anio bench workloads smoke ok`), plus the refreshed baseline
commit/source hashes. This refresh changes docs, evidence and test scripts
only; it does not modify the engine or public API, and no merged slice is
recorded as failed or stale.

## Provenance and environment

| Item | Value |
| --- | --- |
| anio baseline engine commit | `b39852f92b27fcf8e05e834b19e4261a61d4123a` |
| anio refresh snapshot commit | `4d98c0abc7b40a09df78175767d9dbd0d061d9e9` |
| anio refresh-2 baseline commit (main) | `063d9926a3b059d27d2f8afb808386a019bdb6fc` |
| anio refresh-3 baseline commit | `5922b27521c13f6d5200233f31e15d92ae93d779` |
| anio refresh-4 baseline commit | `dcbfc5444ae8901cc8297a103c515f10735eaf5f` |
| anio `src/anio.anl` SHA-256 (baseline) | `a9c524bac5b9384b9761d27c8b92287bdc715e15f588e09751cf2ea076a10e50` |
| anio `src/anio.anl` SHA-256 (refresh) | `6d02711370b57910e07bf42e7b04a89d6a901a0372c16ca894e8b05a4575a88a` |
| anio `src/anio.anl` SHA-256 (refresh-2) | `2cbe5f6b6ea2dd46924c8d812de5551a841f9841b270014cd70303b6b0f164e6` |
| anio `src/anio.anl` SHA-256 (refresh-3) | `8f60c52e173ef4d29a40c2e4dd117159a1806f62d5689e8e1587fb1eb04dc59b` |
| anio `src/anio_uring.anl` SHA-256 (refresh-3) | `2bc8495abb0af6b3e11d91a1be3f7dd320b9197274cf09006253d6d6e7ab1b04` |
| anio `src/anio_dns.anl` SHA-256 (refresh-3) | `b9381969d10e5fce9923970b65c323151540281421c8c774f127749e6755bf7d` |
| anio `src/anio.anl` SHA-256 (refresh-4) | `28e4a3944b676f215cd5ef40976a059b0a9ba054891d5384351abc1a92174b2a` |
| anio `src/anio_uring.anl` SHA-256 (refresh-4) | `ceff6b8bc68a61088efc64bbc6bddc49868a0171af1819b93b68df5407f651ae` |
| anio `src/anio_simd.anl` SHA-256 (refresh-4) | `835e8946047ea6bd6855c8bc208a13189018274db1f39e439db11c69864615a4` |
| anio `src/anio_file.anl` SHA-256 (refresh-4) | `b20c4488a86b17b715c9867682d63723bb1bd8f65c197d9cb461731ccf693847` |
| anio `src/anio_dns.anl` SHA-256 (refresh-4) | `30098d0b3c2813fbd93821119b9e027450776c1eaa86a7f12867e496367833ad` |
| anio `src/anio_dns_tcp.anl` SHA-256 (refresh-4) | `4f0a08b85e0d8a99c9d17c88bbe052578f359add0e395399c6a1d6fbdf0faad3` |
| anio `src/anio_op_tcp.anl` SHA-256 (refresh-4) | `3523e850eb695ab0d46437cc303ddf7f1949b4aed901cee885120e708a3956da` |
| anio `src/anio_pipe.anl` SHA-256 (refresh-4) | `63c7392b0e7475f6c8324bdcad737ac33f1ff0fd6f8bfdfb5c1e7416c4c08da5` |
| anio `src/anio_tcp.anl` SHA-256 (refresh-4) | `0797dc65af2d4c9c3fb8ec146c06760116c3c91d472c315590a99902cab22408` |
| anio `src/anio_udp.anl` SHA-256 (refresh-4) | `fe3d050d91e06a80abe7a752025b62da1a67929b5cc57bbcf47552a52dd419e1` |
| anio `src/anio_udp.anl` SHA-256 (refresh-2) | `32fe4d7cd1ffee58a3d1645f9ed65c576d8af5ed5280ed67eb751fd9b39033ad` |
| anio `src/anio_uring.anl` SHA-256 (refresh-2) | `2bc8495abb0af6b3e11d91a1be3f7dd320b9197274cf09006253d6d6e7ab1b04` |
| anio `src/anio_file.anl` SHA-256 (refresh-2) | `697f151e5837051dc62adb7b771faf6348f0444b0abee59aff4679c8bed45270` |
| Linux host / kernel / arch | `zwy-unbuntu26`; `Linux 7.3.0-15-generic #15-Ubuntu SMP PREEMPT_DYNAMIC Mon Nov 30 18:49:54 UTC 2026`; `x86_64` |
| CPU | Intel(R) Core(TM) i7-14700K, 28 logical CPUs; benchmark pinned to CPU 0 |
| Linux AnLang compiler | `/home/zwy/AnLangCode/build/anlangc`, `anlangc 0.1.0`, SHA-256 `4ca94a27a39e9bfd57e2652bfb8cbd9a0830dfe43dd60eb46b80da46cafcf47d` |
| AnLangCode checkout at Linux collection | HEAD `3238b03` when the baseline log was written (the shared worktree moved during the session; the binary SHA-256 above is authoritative) |
| AnLangCode root used for refresh | `/home/zwy/AnLangCode` (`ANLANG_ROOT=/home/zwy/AnLangCode`) |
| AnLang compiler used for refresh-3 | `/home/zwy/AnLangCode/build/anlangc`, `anlangc 0.1.0`, SHA-256 `ed05822738abe82fe6a3481e923162e8f3cc21de4f7b01bd4a58c70a30b65996` |
| AnLang compiler used for refresh-4 | `/home/zwy/AnLangCode/build/anlangc`, `anlangc 0.1.0`, SHA-256 `0146acbdb8292ad7c1d71d3f2709ab4011574ace4600aca7ece98b8359e74dee` |
| AnLangCode checkout at refresh-4 collection | `/home/zwy/AnLangCode`, HEAD `6dc366e` (AnLangCode commit, not anio) |
| Reference compilers | Ubuntu clang version 22.1.8 (`clang`, `clang++`) |
| libuv | 1.51.0, tag `v1.51.0`, commit `5152db2` |
| Asio | standalone `asio-1-30-2`, commit `12e0ce9` |
| Windows guest | Microsoft Windows `10.0.19045.2965` (Windows 10 22H2 x64), QEMU VM |
| Windows interpreter | `anlangc.exe` `anlangc 0.1.0`, SHA-256 `e1c19c6c2356eace8bbc9e67f0136cb57c852e264e09729eac558b259737357f` |
| Windows toolchain provenance | AnLangCode `win-port` commit `011353e`; stdlib submodule `038ac3d`; `std/os.anl` SHA-256 `9669dd0f7ae2dde1467e5aa53d42cc5cd422e0ce886f609b847a10c97d99a3bf` |
| Screenshot | VNC `127.0.0.1::5900`, 1280x800 PNG, trigger through QEMU HMP fallback (the guest agent loop was not consuming `run.now`) |

The Windows interpreter binary predates newer AnLangCode stdlib syntax, so the
VM run stages the matching `win-port` stdlib snapshot rather than the current
`$ANLANG_ROOT/anlang/lib`. The incompatible newer snapshot failed to parse with
this binary; using the matching snapshot is recorded here so the run is
reproducible instead of silently mixing versions.

Raw provenance is repeated inside each log. Repository-root artifact paths:
`docs/evidence/linux-epoll.log`, `docs/evidence/win10-iocp.log`,
`docs/evidence/win10-iocp-desktop.png`, `docs/evidence/bench-2026-12-22.log`,
`docs/evidence/bench-2026-12-22-reps5.json`,
`docs/evidence/bench-2026-12-22-reps5.md`,
`docs/evidence/bench-2026-12-22-reps9.log`,
`docs/evidence/bench-2026-12-22-reps9.json`,
`docs/evidence/bench-2026-12-22-reps9.md`,
`docs/evidence/linux-uring-batch.log`,
`docs/evidence/linux-dns-cache.log`,
`docs/evidence/linux-cancel-semantics.log`,
`docs/evidence/linux-uring-cqe-skip.log`,
`docs/evidence/linux-simd-scan.log`,
`docs/evidence/linux-bench-workloads.log`,
`bench/results/2026-12-22-zwy-unbuntu26.json`,
`bench/results/2026-12-22-zwy-unbuntu26.md` (the latter two hold the
2026-12-22 expanded matrix result; the earlier reps9 run is archived under
`docs/evidence/`), plus the io_uring slice artifacts
`bench/results/linux-2026-12-22-zwy-unbuntu26.json`,
`bench/results/linux-uring-multishot-2026-12-22-zwy-unbuntu26.json` and
`bench/results/linux-uring-opt-2026-12-22-zwy-unbuntu26.json`.

- [linux-epoll.log](linux-epoll.log) — historical baseline command, `uname`,
  kernel, commit, compiler and AnLang binary hashes, probe output for
  interpreter and native, and raw output of the smoke targets present at
  commit `b39852f`. Its `io_uring_status: unverified` line is the historical
  state at that commit; the refreshed io_uring evidence is below.
- [win10-iocp.log](win10-iocp.log) — Windows version, `certutil` hash of the
  guest binary, stdlib provenance, probe and IOCP smoke output, guest rc.
- [win10-iocp-desktop.png](win10-iocp-desktop.png) — VNC screenshot of the
  guest console showing the same run (`backend 2`, all `CHECK ...=pass`,
  `PROBE_RC=0`, `IOCP_SMOKE_RC=0`).
- [linux-uring-batch.log](linux-uring-batch.log) — attempt-3 raw run of
  `ANLANG_ROOT=/home/zwy/AnLangCode make uring-batch-test`: provenance,
  interpreter/native parity output (`URING_BATCH_PASS case=...`,
  `URING_BATCH_OK`), `ANIO_IO_URING_DISABLE=1` fallback output, sanitizer
  line and `rc=0`.
- [linux-dns-cache.log](linux-dns-cache.log) — attempt-3 raw run of
  `ANLANG_ROOT=/home/zwy/AnLangCode make dns-cache-test`: provenance,
  `uring-eval-abort-test` prerequisite output, raw DNS cache pass line and
  `rc=0`.
- [linux-cancel-semantics.log](linux-cancel-semantics.log) — attempt-4 raw run
  of `ANLANG_ROOT=/home/zwy/AnLangCode make cancel-semantics-test`: provenance,
  epoll/io_uring/disabled scenario lines, `CANCEL_PASS case=...` /
  `CANCEL_SEMANTICS_OK cases=41`, sanitizer line and `rc=0`.
- [linux-uring-cqe-skip.log](linux-uring-cqe-skip.log) — attempt-4 raw run of
  `ANLANG_ROOT=/home/zwy/AnLangCode make uring-cqe-skip-test`: provenance,
  interpreter/native parity output, `URING_CQE_SKIP_PASS case=...` /
  `URING_CQE_SKIP_OK`, `ANIO_IO_URING_DISABLE=1` fallback output, sanitizer
  line and `rc=0`.
- [linux-simd-scan.log](linux-simd-scan.log) — attempt-4 raw run of
  `ANLANG_ROOT=/home/zwy/AnLangCode make simd-scan-test`: provenance,
  `SIMD_SCAN_CAPS features=7 path=1 width=32`, `SIMD_SCAN_PASS case=...` /
  `SIMD_SCAN_DIGEST` / `SIMD_SCAN_OK`, `ANIO_SIMD_DISABLE=1` caps, sanitizer
  line and `rc=0`.
- [linux-bench-workloads.log](linux-bench-workloads.log) — attempt-4 raw run of
  `ANLANG_ROOT=/home/zwy/AnLangCode make bench-workloads-test`: provenance,
  positional file API and quick harness results, driver parity line and
  `anio bench workloads smoke ok`, `rc=0`.

## Commands

All commands were run from the repository root with
`ANLANG_ROOT=/home/zwy/AnLangCode`:

```sh
make test tcp-test op-test op-tcp-test pipe-test udp-test dns-test iocp-test
make evidence-linux

# Windows 10 VM (VNC + HMP/guest share; no Windows native codegen):
ANLANG_ROOT=/home/zwy/AnLangCode \
ANLANG_WIN_EXE=/home/zwy/AnLangCode-wt/win-port/build-win/anlangc.exe \
ANLANG_WIN_STDLIB=/home/zwy/AnLangCode-wt/win-port/anlang/lib \
  make evidence-vm-test

make bench-test
./bench/run.sh --full --reps 5
./bench/run.sh --full --reps 9

# 2026-12-22 slice refresh (Linux x86_64, interpreter + native):
make test
make uring-multishot-test
make uring-link-test
make uring-sqpoll-test
make uring-busypoll-test
make dns-cache-test
make signal-wakeup-test
make net-advanced-test
make tls-transport-test
make file-test
make evidence-test

# 2026-12-22 attempt-2 refresh (main 063d9926a3b059d27d2f8afb808386a019bdb6fc,
# Linux x86_64, interpreter + native; commands run with timeout 300 except
# dns-cache-test which was run with timeout 180):
make loop-hooks-test
make udp-multicast-test
make udp-unconnected-test
make uring-file-fixed-test
make negative-matrix-test
make parity-fuzz-test
make dns-cache-test
make evidence-test

# 2026-12-22 attempt-3 refresh (baseline 5922b27521c13f6d5200233f31e15d92ae93d779,
# Linux x86_64, interpreter + native):
make uring-batch-test
make dns-cache-test
make evidence-test

# 2026-12-22 attempt-4 refresh (baseline dcbfc5444ae8901cc8297a103c515f10735eaf5f,
# Linux x86_64, interpreter + native):
make cancel-semantics-test
make uring-cqe-skip-test
make simd-scan-test
make bench-workloads-test
make evidence-test
# 2026-12-22 anio.simd scalar-vs-SIMD benchmark (Linux x86_64, native):
make simd-bench-test
make simd-bench
```

`make evidence-test` validates the committed logs/JSON/PNG markers, runs the
same pure-AnLang probe locally in interpreter and native modes, and runs
`tests/anio_evidence_refresh_smoke.py` to validate this document's required
sections, cited Makefile targets, cited commit SHAs and explicit unverified
checklist. It does not contact the VM or the network.

## 2026-12-22 slice evidence refresh

Every entry below records the local command, exit code, key raw output lines,
slice commit SHA and date. Labels use exactly one of:

- `本地实测（命令 + 原始输出摘要）` — run on this Linux x86_64 host on
  2026-12-22 against the snapshot commit above;
- `未验证（...）` — no real run on that platform/path exists in this evidence
  set; the reason and platform are listed explicitly.

### 1. io_uring multishot accept/recv + provided buffers

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `c8cbadcab57bea92314daae4e2d684f9b107b641` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-multishot-test`
- 退出码: `0`
- 原始输出摘要:
  - `MS_CAP name=multishot_accept supported=true errno=0`
  - `MS_CAP name=multishot_recv supported=true errno=0`
  - `MS_PBUF mode=1`
  - `MS_LEGACY_PBUF mode=2`
  - `multishot_accept ok` / `multishot_recv ok` /
    `buffer_exhaustion ok` / `legacy_pbuf ok` / `fallback_per_op ok` /
    `epoll shared ok` / `fallback epoll shared ok` / `fallback_epoll ok` /
    `negatives ok` / `fd leak check ok`
  - `MS_TARGET overall status=pass geomean_throughput_ratio=5.1335 best_workload_ratio=15.8370 pbuf_mode=1`
    (test-run throughput sample: accept 1.6640x, recv 15.8370x; this is a
    two-workload slice sample, not a full Phase 2 claim)
  - `anio uring multishot smoke ok (interpreter + native parity)`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无真实 io_uring multishot/PBUF
  path；真实旧内核缺少 multishot/PBUF_RING 的主机未跑，只覆盖了本地强制
  legacy/fallback 路径）.

### 2. IO_LINK chains + CQE_SKIP_SUCCESS

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `4f6bf33249119007f8f6540f66bdd41f20b1f99c` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-link-test`
- 退出码: `0`
- 原始输出摘要:
  - `LINK_PROBE rc=0 caps=3`
  - `chain success ok io_uring`
  - `chain failure first ok io_uring`
  - `chain failure middle ok io_uring`
  - `cqe skip ok io_uring`
  - `negative ok io_uring`
  - `chain success ok epoll` / `chain success ok fallback` / `facade ok`
  - `sanitizer check: LSan/ASan preload`
  - `anio uring link smoke ok`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无对应 SQE link/skip-success
  语义；Windows native codegen 未跑）.

### 3. SQPOLL / SINGLE_ISSUER / deferred taskrun

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `d414783b8b78efe6535fa9ecefb924928da8efbf` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-sqpoll-test`
- 退出码: `0`
- 原始输出摘要:
  - `SQPOLL_CAPS mask=255`
  - `SQPOLL_CAP name=sqpoll supported=true errno=0`
  - `SQPOLL_CAP name=single_issuer supported=true errno=0`
  - `SQPOLL_CAP name=defer_taskrun supported=true errno=0`
  - `SQPOLL_PASS case=options` / `SQPOLL_PASS case=capability` /
    `SQPOLL_PASS case=epoll` / `SQPOLL_PASS case=sqpoll` /
    `SQPOLL_PASS case=single_issuer` / `SQPOLL_PASS case=defer_taskrun`
  - `SQPOLL_COMBO case=combo features=193 fallback_count=1 fallback_errno=22 sqpoll=false single_issuer=true defer_taskrun=true`
  - `SQPOLL_PASS case=forced_sqpoll` / `SQPOLL_PASS case=forced_single` /
    `SQPOLL_PASS case=forced_defer` / `SQPOLL_PASS case=fallback`
  - `fd leak check ok`
  - `anio uring sqpoll smoke ok (interpreter + native parity, raw SQPOLL_CAP/SQPOLL_PASS markers)`
- 未验证（受容器/CAP 限制而真实拒绝 `SQPOLL` 的独立主机未跑，仅在本地用
  `FORCE_ERRNO` 诊断开关覆盖拒绝路径；macOS/BSD kqueue 与 Windows IOCP
  无对应 loop-option path）.

### 4. Adaptive busy-poll window

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `4d98c0abc7b40a09df78175767d9dbd0d061d9e9` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-busypoll-test`
- 退出码: `0`
- 原始输出摘要:
  - `busy_poll hit ok`
  - `busy_poll miss ok`
  - `busy_poll window0 ok`
  - `busy_poll clamp/negatives/facade ok`
  - `busy_poll io_uring ok`
  - `busy_poll epoll ok`
  - `busy_poll fallback ok`
  - `fd leak check ok`
  - `sanitizer check: LSan/ASan preload`
  - `anio uring busypoll smoke ok`
- 未验证（内核级 `SO_BUSY_POLL`/`IORING_SETUP_SQPOLL` 特权路径未启用也
  不在此 slice 声明；macOS/BSD kqueue 与 Windows IOCP 无此 path）.

### 5. DNS cache / resolver fallback / wire hardening (attempt-3 基线: 本地实测 PASS)

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `d20ab6485078f9b7c9e06adabbd2824bab7fa700` (2026-12-22, original
  DNS cache slice); attempt-3 基线 `5922b27521c13f6d5200233f31e15d92ae93d779`
  (2026-12-22, includes the expiry-vs-harvest fix
  `2262d84bef9d35404e64f6b8bf1d0e428f8ae9f1`)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make dns-cache-test`
- 退出码: `0`
- 原始输出摘要:
  - `anio uring eval abort smoke ok (interpreter + native, backends=[1, 3], backend runs=[1, 1, 3, 3], mock queries=4, silent queries=4)`
  - `anio dns cache smoke ok (interpreter + native, backends=[1, 3], mock queries=88, dropped=12, silent queries=8)`
  - raw log: `docs/evidence/linux-dns-cache.log`
- 复现: `ANLANG_ROOT=/home/zwy/AnLangCode make dns-cache-test`
- 历史记录: attempt-2 at main baseline
  `063d9926a3b059d27d2f8afb808386a019bdb6fc` recorded `未验证（失败）` with
  `E_CONTROL_FLOW [EVAL]` in the io_uring/interpreter path; that was the poll
  expiry-vs-harvest race fixed in `2262d84` and documented in `2789fa4`; this
  attempt re-ran the full target (including `make uring-eval-abort-test`) with
  exit code `0`.
- 未验证（真实公网 DNS 未访问，仅本机 mock resolver；macOS/BSD kqueue 与
  Windows IOCP 的 DNS 传输路径未跑）.

### 6. POSIX signal wakeup + cross-thread wakeup

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `52c4cffeaab307a0ecbbbd9aef9985bf5608163b` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make signal-wakeup-test`
- 退出码: `0`
- 原始输出摘要:
  - `anio signal wakeup smoke ok (interpreter + native)`
  - test covers epoll + io_uring parity, post queue bursts, cross-thread
    cancel/stop, signal self-pipe watch/cancel/raise and native ASan/LSan
    pass when libasan is available.
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无 POSIX signal self-pipe path；
  Windows native codegen 未跑）.

### 7. Network-advanced workers / cross-thread post / graceful shutdown

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `2fc4ba1c13889a04849eb6cb4b66d20bca3c0a1a` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make net-advanced-test`
- 退出码: `0`
- 原始输出摘要:
  - `anio net advanced smoke ok (interpreter + native)`
  - test covers multiple listeners on distinct ephemeral ports with one
    loop+thread worker per listener, cross-thread `loop_post`/`loop_wake`/
    `loop_post_cancel`/`loop_post_stop`, `loop_shutdown` and `anio.worker`
    helpers on epoll and io_uring when available.
- 未验证（macOS/BSD kqueue 未跑；Windows IOCP 仅支持 ready-post，其
  `loop_post_cancel`/`loop_post_stop` 真实路径未验证）.

### 8. Async TLS transport over std.tls

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `6a35b2b07eea197d79165dc1ff5605729747a15c` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make tls-transport-test`
- 退出码: `0`
- 原始输出摘要:
  - `anio tls transport smoke ok (interpreter + native)`
  - real loopback TLS handshake/echo, ALPN/SNI, multi-record payloads,
    read buffering, write backpressure, session resumption, timeout, cancel,
    error and provider fallback paths.
- 未验证（macOS/BSD kqueue 与 Windows IOCP 未跑；TLS transport 当前仅限
  Linux epoll，io_uring loop 上未验证；`std.tls` 无 stepwise
  `close_notify` output primitive 的已记录缺口仍在）.

### 9. Async file I/O (worker pool)

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `2f5a00b655ea1c007184da7dc1965beba1d25c8d` (2026-12-22, merged
  into main via `e347d451b51575dbc298771eb7f90bc0e42f1e77`)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make file-test`
- 退出码: `0`
- 原始输出摘要:
  - `anio file smoke ok (interpreter + native + asan + native fifo)`
  - `anio.file` worker-pool open/read/write/append/close/read_file/
    write_file, pool bounds, deadline/cancel and FIFO behavior.
- 未验证（Windows IOCP overlapped file I/O、macOS/BSD kqueue、真实
  Linux io_uring 直接文件完成路径未跑；当前本地 file smoke 走默认 epoll +
  worker-pool path）.

### 10. Benchmark acceptance matrix (Phase 1 FAIL / Phase 2 NOT_MET)

- 证据标记: 本地实测（命令 + 原始输出摘要）— 归档矩阵运行
- Commits: `1c08ff8bfdf62507dea31e37c09864731082b80f` (matrix harness
  expansion, 2026-12-22) and
  `2fc4ba1c13889a04849eb6cb4b66d20bca3c0a1a` (archived matrix result's
  `commits.anio`, 2026-12-22)
- 命令: `bench/run.sh --matrix --reps 5` (archived run; hash/JSON/Markdown
  recorded under `bench/results/2026-12-22-zwy-unbuntu26.json` and `.md`);
  harness smoke `ANLANG_ROOT=/home/zwy/AnLangCode make bench-matrix-test`;
  current artifact validation `ANLANG_ROOT=/home/zwy/AnLangCode make evidence-test`
- 退出码: archived matrix harness shell exit code was not retained in the
  JSON/Markdown; the JSON/Markdown validation command `make evidence-test`
  exits `0` and re-checks the gate block.
- 原始输出摘要 (`bench/results/2026-12-22-zwy-unbuntu26.md`):
  - `Overall: **FAIL** — per-cell throughput >= 0.97x, p50/p99 latency <= 1.05x of the better reference, RSS <= 1.05x of the better reference, geomean throughput >= 1.0x.`
  - `Geomean throughput ratio: 1.0261; geomean p99 ratio: 0.8906.`
  - `| dns | `{'lookups': 1000}` | fail | 0.0742x (libuv) | 17.3735x (asio) | 16.7198x (asio) |`
  - `Overall: **NOT_MET** — Phase 1 parity gate did not pass; Phase 2 cannot be claimed. Measured throughput uplift geomean=+0.0261, p99 reduction geomean=+0.1094; unverified classes remain.`
  - `Unverified workloads/classes:` — pipelined request/response, file
    read/write, repeating timers 10k, TCP 4096 connections / 64 KiB payloads,
    DNS warm-cache lookups.
- 未验证（macOS/BSD 与 Windows 的性能矩阵未跑；矩阵仍缺 pipelined
  request/response、文件 I/O、repeating timers、大 TCP cell、DNS warm-cache
  与 quiet-host/隔离 CPU 多次中位数；Phase 2 +30-50% 结论为 NOT_MET，无
  Phase 2 声明）.

### 11. Loop idle/prepare/check hooks and run/run_once

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `3603c6a568749652691bc633d4deb6c3b35845b6` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make loop-hooks-test`
  （本轮用 `timeout 300` 包裹）
- 退出码: `0`
- 原始输出摘要:
  - `LOOP_HOOKS_BACKEND provider=1 actual=1 fallback_errno=0`
  - `LOOP_HOOKS_BACKEND provider=3 actual=3 fallback_errno=0`
  - `LOOP_HOOKS_PASS case=prepare_check_order provider=1 backend=1` /
    `case=idle_nonblocking provider=1 backend=1` /
    `case=idle_skipped_by_timer provider=1 backend=1` /
    `case=idle_skipped_by_ready provider=1 backend=1` /
    `case=timeout_wait provider=1 backend=1` /
    `case=unregister_queries provider=1 backend=1` /
    `case=reentrancy provider=1 backend=1` /
    `case=stop_hooks provider=1 backend=1` /
    `case=wakeup_hooks provider=1 backend=1` /
    `case=fd_leak provider=0 backend=0`
  - `LOOP_HOOKS_PASS case=prepare_check_order provider=3 backend=3`（同组
    10 个 case 在 io_uring 上输出 `provider=3 backend=3`）
  - `LOOP_HOOKS_SKIP io_uring fallback_errno=38` 与
    `LOOP_HOOKS_BACKEND provider=3 actual=1 fallback_errno=38`
    （`ANIO_IO_URING_DISABLE=1` fallback 路径）
  - `default/epoll sanitizer check: ASan/LSan clean`
  - `default/uring sanitizer check: ASan/LSan clean`
  - `uring_disabled/epoll sanitizer check: ASan/LSan clean`
  - `uring_disabled/uring sanitizer check: ASan/LSan clean`
  - `LOOP_HOOKS_OK`
  - `anio loop hooks smoke ok`
  - interpreter 与 native 输出逐行一致（`default output (interpreter ==
    native)` / `ANIO_IO_URING_DISABLE=1 output (interpreter == native)`）。
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无 idle/prepare/check hook
  回调路径；Windows native codegen 未跑）.

### 12. UDP IPv4 multicast join/leave and loopback I/O

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `063d9926a3b059d27d2f8afb808386a019bdb6fc` (2026-12-22, on main
  baseline above `075e09e2bc7a9612caad7406f983700273e9efd6`)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make udp-multicast-test`
  （本轮用 `timeout 300` 包裹）
- 退出码: `0`
- 原始输出摘要:
  - `UDP_MULTICAST_PASS case=join_leave`
  - `UDP_MULTICAST_PASS case=ttl_loop_readback`
  - `UDP_MULTICAST_PASS case=loopback_send_recv`
  - `UDP_MULTICAST_PASS case=negative_validation`
  - `UDP_MULTICAST_PASS case=fd_leak`
  - `UDP_MULTICAST_PASS case=interpreter_native_parity`
  - `UDP_MULTICAST_PASS case=sanitizer`
  - `UDP_MULTICAST_OK`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 的 multicast path 未跑；真实
  多主机/跨网段 multicast 未测，仅本机 loopback group 与 negative cases）.

### 13. Unconnected UDP sendto/recvfrom

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `a8c24198f67acd72f74fc03d8058862701bba718` (2026-12-22; current
  main baseline `063d9926a3b059d27d2f8afb808386a019bdb6fc` replaces the
  earlier multicast-boundary SKIP with real join/leave/loopback passes)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make udp-unconnected-test`
  （本轮用 `timeout 300` 包裹）
- 退出码: `0`
- 原始输出摘要:
  - `UDP_UNCONN_PASS case=connected_regression`
  - `UDP_UNCONN_PASS case=unconnected_sendto_recvfrom`
  - `UDP_UNCONN_PASS case=recvfrom_source_addr`
  - `UDP_UNCONN_PASS case=multiple_destinations`
  - `UDP_UNCONN_PASS case=negative_invalid_fd` /
    `UDP_UNCONN_PASS case=negative_unbound` /
    `UDP_UNCONN_PASS case=negative_bad_addr`
  - `UDP_UNCONN_PASS case=multicast_join_leave` /
    `UDP_UNCONN_PASS case=multicast_loopback`
  - `UDP_UNCONN_PASS case=fd_leak`
  - `UDP_UNCONN_PASS case=interpreter_native_parity`
  - `UDP_UNCONN_PASS case=sanitizer`
  - `UDP_UNCONN_OK`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无 unconnected UDP path；
  跨主机路由/丢包/大包未测）.

### 14. io_uring registered fixed-file reuse

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `65c05c56f262eb7ef14420d71c8374926611fa31` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-file-fixed-test`
  （本轮用 `timeout 300` 包裹）
- 退出码: `0`
- 原始输出摘要:
  - `URING_FILE_FIXED_CAP name=probe supported=true rc=0 errno=0 slots=64`
  - `URING_FILE_FIXED_CAP name=slots slots=64`
  - `URING_FILE_FIXED_PASS case=capability`
  - `URING_FILE_FIXED_PASS case=fixed_read_write`
  - `URING_FILE_FIXED_PASS case=slots_full_fallback`
  - `URING_FILE_FIXED_PASS case=file_disable`
  - `URING_FILE_FIXED_PASS case=ring_disable`
  - `URING_FILE_FIXED_PASS case=fixed_unsupported`
  - `URING_FILE_FIXED_PASS case=fd_leak`
  - `URING_FILE_FIXED_PASS case=interpreter_native_parity`
  - `sanitizer check: LSan/ASan preload`
  - `anio uring file fixed smoke ok (interpreter + native parity, raw URING_FILE_FIXED_CAP/URING_FILE_FIXED_PASS markers)`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无 registered fixed-file path；
  真实旧内核不支持 `IORING_REGISTER_FILES` 的独立主机未跑，只有本地诊断
  disable/unsupported fallback 路径）.

### 15. Negative-case and error-code matrix

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `71da311d0189b5b253ed83d5e2b95bbb40276d74` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make negative-matrix-test`
  （本轮用 `timeout 300` 包裹）
- 退出码: `0`
- 原始输出摘要:
  - `NEG_CASE ok=loop.backend_invalid_zero errno=0` /
    `NEG_CASE ok=loop.new_with_backend_invalid errno=22` /
    `NEG_CASE ok=timer.start_invalid_loop errno=0` /
    `NEG_CASE ok=worker.shutdown_pending errno=0`（共 104 个 `NEG_CASE`）
  - `NEG_MATRIX_OK cases=104`
  - `matrix output (interpreter == native):`
  - `sanitizer check: LSan/ASan preload`
  - `anio negative matrix smoke ok (interpreter + native, cases=104)`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 的 negative/error-code matrix
  未跑；Windows native codegen 未跑）.

### 16. Deterministic op-model parity fuzz

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `7521fc7ef867d5b6ea7f50919e7beb70996431d3` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make parity-fuzz-test`
  （本轮用 `timeout 300` 包裹）
- 退出码: `0`
- 原始输出摘要:
  - `PARITY_BACKEND requested=3 actual=3 fallback_errno=0`
  - `PARITY_SEED seed=1 steps=104 mismatches=0` ... `seed=16 steps=104 mismatches=0`
  - `PARITY_FUZZ seeds=16 steps=1664 mismatches=0`
  - `PARITY_SEED seed=1 steps=12 mismatches=0` ... `seed=4 steps=12 mismatches=0`
  - `PARITY_FUZZ seeds=4 steps=48 mismatches=0`
  - `fallback output: requested=3 actual=1 fallback_errno=38`
  - `interpreter/native parity ok (4 seeds x 12 steps)`
  - `anio parity fuzz smoke ok (interpreter + native, full 16x104, backend=io_uring, epoll fallback verified)`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 未跑；fuzz 为固定 seed 确定性
  corpus，不是无限随机搜索，也未覆盖 cross-backend kqueue/IOCP parity）.

### 17. io_uring batch submit/harvest coalescing

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `5922b27521c13f6d5200233f31e15d92ae93d779` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-batch-test`
- 退出码: `0`
- 原始输出摘要:
  - `functional output (interpreter == native):`
  - `URING_BATCH_PASS case=high_batch` / `URING_BATCH_PASS case=high_retry` /
    `URING_BATCH_PASS case=raw_batch` / `URING_BATCH_PASS case=raw_partial_retry` /
    `URING_BATCH_PASS case=linked_chain_batch`
  - `epoll parity ok` / `uring-batch fallback parity ok` /
    `URING_BATCH_PASS case=epoll_fallback_parity` /
    `URING_BATCH_PASS case=boundaries_negatives` /
    `URING_BATCH_PASS case=fd_leak`
  - `URING_BATCH_OK`
  - `ANIO_IO_URING_DISABLE=1 output (interpreter == native):`
  - `URING_BATCH_SKIP case=high_batch errno=38` /
    `URING_BATCH_SKIP case=high_retry errno=38` /
    `URING_BATCH_SKIP case=raw_batch errno=38` /
    `URING_BATCH_SKIP case=raw_partial_retry errno=38` /
    `URING_BATCH_SKIP case=linked_chain_batch errno=38`
  - `sanitizer check: LSan/ASan preload`
  - `anio uring batch smoke ok`
  - raw log: `docs/evidence/linux-uring-batch.log`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无 batch submit/harvest coalescing
  path；真实旧内核缺少批量提交/partial-submit 路径的独立主机未跑，仅本地
  force-errno/partial/fallback 诊断路径）.

### 18. Cancellation semantics (timer/op/TCP/UDP/pipe/io_uring)

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `823c301738392506de6fa13b8abed56ad0ddfbe9` (2026-12-22, merged
  into baseline `dcbfc5444ae8901cc8297a103c515f10735eaf5f` together with the
  interpreter chunk-sizing test fix `dcbfc5444ae8901cc8297a103c515f10735eaf5f`)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make cancel-semantics-test`
- 退出码: `0`
- 原始输出摘要:
  - `scenario epoll: backend=1 fallback_errno=0 cases=41 chunks=4 interpreter==native`
  - `scenario uring: backend=3 fallback_errno=0 cases=41 chunks=11 interpreter==native`
  - `scenario disabled: backend=1 fallback_errno=38 cases=41 chunks=4 interpreter==native`
  - `CANCEL_BACKEND actual=3 fallback_errno=0`
  - `CANCEL_PASS case=timer.cancel_pending errno=0` /
    `CANCEL_PASS case=timer.cancel_twice errno=2` /
    `CANCEL_PASS case=op.cancel_pending errno=0` /
    `CANCEL_PASS case=read.cancel_pending errno=0` /
    `CANCEL_PASS case=tcp.close_pending errno=0` /
    `CANCEL_PASS case=udp.close_pending errno=0` /
    `CANCEL_PASS case=pipe.close_pending errno=0` /
    `CANCEL_PASS case=loop.shutdown_pending errno=0` /
    `CANCEL_PASS case=uring_read.cancel_pending errno=0` /
    `CANCEL_PASS case=uring_timeout.cancel_pending errno=0` (41 `CANCEL_PASS`
    cases total)
  - `CANCEL_SEMANTICS_OK cases=41`
  - `sanitizer check: LSan/ASan preload`
  - `anio cancel semantics smoke ok (interpreter + native, scenarios=3, cases=41)`
  - raw log: `docs/evidence/linux-cancel-semantics.log`
- 复现: `ANLANG_ROOT=/home/zwy/AnLangCode make cancel-semantics-test`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无对应取消语义验证路径；
  真实旧内核/受限容器上的 io_uring 取消 fallback 路径未跑，仅本地
  epoll/io_uring/`ANIO_IO_URING_DISABLE=1` 三场景）.

### 19. Fire-and-forget `IOSQE_CQE_SKIP_SUCCESS`

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `98aa81c380fcc0e5340c439e2c7fd9fe716e9a51` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-cqe-skip-test`
- 退出码: `0`
- 原始输出摘要:
  - `functional output (interpreter == native):`
  - `URING_CQE_SKIP_PASS case=opt_in_switch` /
    `URING_CQE_SKIP_PASS case=nop_marker` /
    `URING_CQE_SKIP_PASS case=write_fire_and_forget` /
    `URING_CQE_SKIP_PASS case=close_fire_and_forget` /
    `URING_CQE_SKIP_PASS case=kernel_rejection_degrade` /
    `URING_CQE_SKIP_PASS case=epoll_fallback_parity` /
    `URING_CQE_SKIP_PASS case=boundaries_negatives` /
    `URING_CQE_SKIP_PASS case=fd_leak`
  - `parity ok epoll` / `parity ok fallback` / `parity ok fallback-direct` /
    `uring-cqe-skip fallback parity ok`
  - `URING_CQE_SKIP_OK`
  - `ANIO_IO_URING_DISABLE=1 output (interpreter == native):` with
    `URING_CQE_SKIP_SKIP target=io_uring_nop errno=38` (and switch/write/
    close/reject/boundaries skip lines) and `URING_CQE_SKIP_OK`
  - `sanitizer check: LSan/ASan preload`
  - `anio uring cqe skip smoke ok`
  - raw log: `docs/evidence/linux-uring-cqe-skip.log`
- 复现: `ANLANG_ROOT=/home/zwy/AnLangCode make uring-cqe-skip-test`
- 未验证（macOS/BSD kqueue 与 Windows IOCP 无对应 fire-and-forget/skip-success
  path；真实旧内核异步拒绝该 SQE flag 的独立主机未跑，仅本地诊断
  force-errno、`ANIO_IO_URING_CQE_SKIP_DISABLE=1` 与 fallback 路径）.

### 20. Pure-AnLang SIMD scan/copy (`anio.simd`)

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `18b06e963a55ac6ae8805cdc070905d426122f24` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make simd-scan-test`
- 退出码: `0`
- 原始输出摘要:
  - `default output (interpreter == native):`
  - `SIMD_SCAN_CAPS features=7 path=1 width=32`
  - `SIMD_SCAN_PASS case=capabilities` / `SIMD_SCAN_PASS case=find_scan` /
    `SIMD_SCAN_PASS case=classify` / `SIMD_SCAN_PASS case=header_newline` /
    `SIMD_SCAN_PASS case=utf8` / `SIMD_SCAN_PASS case=copy_fill` /
    `SIMD_SCAN_PASS case=checksum` / `SIMD_SCAN_PASS case=fd_leak`
  - `SIMD_SCAN_DIGEST fnv=3133840051263642973 adler=2861118793`
  - `SIMD_SCAN_OK`
  - `ANIO_SIMD_DISABLE=1 output (interpreter == native):` with
    `SIMD_SCAN_CAPS features=1 path=0 width=0`, identical digest and
    `SIMD_SCAN_OK`
  - `sanitizer check: LSan/ASan preload`
  - `native --cpu native output matched baseline`
  - `anio simd scan smoke ok (interpreter + native, default path=1 features=7, disabled path=0 features=1)`
  - raw log: `docs/evidence/linux-simd-scan.log`
- 复现: `ANLANG_ROOT=/home/zwy/AnLangCode make simd-scan-test`
- 未验证（无 anio-specific before/after SIMD benchmark 数字与 Phase 2 增益声明；
  未做 host CPUID 探测，macOS/BSD kqueue 与 Windows 路径未跑）.

### 21. Benchmark workload expansion

- 证据标记: 本地实测（命令 + 原始输出摘要）
- Commit: `754ba802e656c78acb4c804c7bb2fedd2ef9dd09` (2026-12-22)
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode make bench-workloads-test`
- 退出码: `0`
- 原始输出摘要:
  - `positional file API ok (interpreter + native)`
  - `quick harness ok (2026-12-22-zwy-unbuntu26.json, rows=66)`
  - `new driver interpreter/native parity ok (timer_repeat, pipeline, file read/write, dns_cache)`
  - `anio bench workloads smoke ok`
  - raw log: `docs/evidence/linux-bench-workloads.log`
- 复现: `ANLANG_ROOT=/home/zwy/AnLangCode make bench-workloads-test`
- 未验证（Unix-domain socket 与 non-loopback workloads 未跑；新 workload
  classes 仍缺 quiet-host/CPU 隔离的完整矩阵复跑，本轮 smoke 不构成
  Phase 1 PASS 或 Phase 2 声明）.

## Capability matrix

Status vocabulary: `本地实测` (local command + raw output above),
`失败`, `未验证`. `本地实测` always names a command/artifact in this
evidence set; `未验证` means no real platform/path run exists.

| Capability | Linux epoll | Linux io_uring | macOS/BSD kqueue | Windows 10 IOCP |
| --- | --- | --- | --- | --- |
| Loop create/free/backend id, wakeup, stop | 本地实测（interpreter + native） | 本地实测（`uring-test` interpreter + native, real kernel） | 未验证（无 kqueue backend/host） | 本地实测（旧 VM 归档，interpreter 重叠子集） |
| One-shot/repeating/cancelled timers, ordering, poll timeout | 本地实测（interpreter + native） | 本地实测（`uring-test`/`uring-sqpoll-test`） | 未验证（无 kqueue backend/host） | 本地实测（旧 VM 归档，interpreter） |
| Op ids, completion queue, deadlines, cancel/reject rules | 本地实测（interpreter + native；`cancel-semantics-test` 41 cases epoll/disabled） | 本地实测（`uring-test`/`uring-stress-test`；`cancel-semantics-test` io_uring 41 cases） | 未验证（无 kqueue backend/host） | 本地实测（旧 VM 归档，interpreter） |
| TCP loopback accept/connect/send/recv echo | 本地实测（interpreter + native） | 本地实测（`uring-test`/`uring-multishot-test`） | 未验证（无 kqueue backend/host） | 本地实测（旧 VM 归档，overlapped `submit_*` 子集） |
| `anio.tcp` readiness API and `anio.op_tcp` helpers | 本地实测（interpreter + native） | 本地实测（`uring-test` + `net-advanced-test`） | 未验证（无 kqueue backend/host） | 未验证（readiness API 未映射到 IOCP） |
| Connected UDP datagrams | 本地实测（interpreter + native） | 本地实测（`uring-test`/dual-backend smoke） | 未验证（无 kqueue backend/host） | 未验证（无 overlapped UDP） |
| Unconnected UDP `sendto`/`recvfrom` | 本地实测（`udp-unconnected-test`, interpreter + native） | 本地实测（`udp-unconnected-test` fallback/io_uring coverage） | 未验证（无 kqueue backend/host） | 未验证（无 overlapped UDP） |
| UDP IPv4 multicast join/leave + loopback | 本地实测（`udp-multicast-test`, interpreter + native） | 本地实测（`udp-multicast-test` loopback） | 未验证（无 kqueue backend/host） | 未验证（无 overlapped UDP/multicast） |
| Loop idle/prepare/check hooks + `run`/`run_once` | 本地实测（`loop-hooks-test`, interpreter + native, epoll/io_uring/forced fallback） | 本地实测（`loop-hooks-test` io_uring parity + fallback） | 未验证（无 kqueue backend/host） | 未验证（无 IOCP hook callback path） |
| Anonymous pipes | 本地实测（interpreter + native） | 本地实测（`uring-test`/`uring-sqpoll-test`） | 未验证（无 kqueue backend/host） | 未验证（无 anio pipe path 实测） |
| DNS wire codec, cache, resolver config, async UDP query | 本地实测（`dns-cache-test`, interpreter + native, backend 1） | 本地实测（`dns-cache-test`, interpreter + native, backend 3） | 未验证（无 kqueue backend/host） | 未验证（DNS transport 未在 IOCP 映射） |
| Async file I/O | 本地实测（`file-test`, worker pool, interpreter + native + ASan + FIFO） | 本地实测（`uring-file-fixed-test` 64-slot fixed-file reuse + fallback；直接 io_uring file path 既有 `uring-file-test`） | 未验证（无 kqueue backend/host） | 未验证（无 overlapped 文件 I/O） |
| io_uring registered fixed-file reuse (64 slots) | 本地实测（`uring-file-fixed-test` disable/fallback paths） | 本地实测（`uring-file-fixed-test`, interpreter + native + ASan/LSan） | 未验证（无 kqueue backend/host） | 未验证（无对应 IOCP path） |
| Negative-case / error-code matrix | 本地实测（`negative-matrix-test`, interpreter + native） | 本地实测（`negative-matrix-test` epoll/io_uring probes） | 未验证（无 kqueue backend/host） | 未验证（无 IOCP negative matrix run） |
| Deterministic op-model parity fuzz | 本地实测（`parity-fuzz-test` epoll vs fallback） | 本地实测（`parity-fuzz-test` epoll vs io_uring, 16x104 mismatches=0) | 未验证（无 kqueue backend/host） | 未验证（无 IOCP fuzz run） |
| TLS transport hook | 本地实测（`tls-transport-test`, interpreter + native, loopback TLS） | 未验证（TLS transport 当前限 Linux epoll） | 未验证（无 kqueue backend/host） | 未验证（无 TLS transport IOCP path） |
| POSIX signal wakeup / cross-thread post | 本地实测（`signal-wakeup-test` + `net-advanced-test`） | 本地实测（`signal-wakeup-test` io_uring parity + `net-advanced-test`） | 未验证（无 kqueue backend/host） | 未验证（POSIX signal self-pipe 不适用；IOCP 仅 ready-post） |
| io_uring multishot / provided buffers / IO_LINK / CQE_SKIP_SUCCESS | 本地实测（`uring-link-test` + `uring-multishot-test` + `uring-cqe-skip-test` epoll/fallback 路径） | 本地实测（`uring-multishot-test`, `uring-link-test`, `uring-cqe-skip-test` 含 ASan/LSan） | 未验证（无 kqueue backend/host） | 未验证（无对应 IOCP path） |
| io_uring SQPOLL / SINGLE_ISSUER / deferred taskrun / busy-poll | 本地实测（epoll fallback 一致性路径） | 本地实测（`uring-sqpoll-test`, `uring-busypoll-test`） | 未验证（无 kqueue backend/host） | 未验证（无对应 IOCP path） |
| io_uring batch submit/harvest coalescing | 本地实测（`uring-batch-test` epoll/fallback parity, interpreter + native） | 本地实测（`uring-batch-test`, interpreter + native + ASan/LSan） | 未验证（无 kqueue backend/host） | 未验证（无对应 IOCP path） |
| Pure-AnLang SIMD scan/copy (`anio.simd`) | 本地实测（`simd-scan-test`，interpreter + native + `--cpu native` + `ANIO_SIMD_DISABLE=1` scalar parity） | 本地实测（`simd-scan-test`，纯 AnLang u8x32 路径语义与 epoll 相同） | 未验证（无 kqueue backend/host；无 anio-specific SIMD 性能声明） | 未验证（无 Windows native codegen/实测；无 SIMD 性能声明） |
| Expanded benchmark workload drivers (timer_repeat/pipeline/file/large TCP/dns_cache) | 本地实测（`bench-workloads-test`，quick harness rows=66 + positional file API + driver parity） | 本地实测（`bench-workloads-test` driver parity；新 classes 的 quiet-host 完整矩阵未跑） | 未验证（无 host） | 未验证（无 Windows benchmark） |
| Cross-backend behavior consistency probe | 本地实测（epoll backend 1，interpreter + native） | 本地实测（io_uring backend 3，interpreter + native） | 未验证（无 kqueue backend/host） | 本地实测（旧 VM 归档，IOCP backend 2 的 common 11 checks） |
| Native binary mode on the platform | 本地实测（Linux native） | 本地实测（Linux native） | 未验证（无 host） | 未验证（无 Windows native codegen） |
| Sanitizer (ASan/UBSan/TSan) gate | 部分本地实测（link/busypoll/file/signal smoke 的 LSan/ASan preload）；TSan/UBSan 未验证 | 部分本地实测（上述 native ASan/LSan pass）；TSan/UBSan 未验证 | 未验证（无 host） | 未验证（无 Windows sanitizer run） |
| libuv/Asio Phase 1 benchmark gate | 失败（2026-12-22 矩阵 Phase 1 gate FAIL：DNS burst cell 0.0742x；Phase 2 NOT_MET；见上） | 未验证（io_uring vs epoll harness 归档 gate FAIL，非 libuv/Asio 矩阵） | 未验证（无 host） | 未验证（无 Windows benchmark） |

Backend-level summary:

| Backend | Status | Why |
| --- | --- | --- |
| Linux epoll + eventfd | 本地实测 | `linux-epoll.log`: baseline probe interpreter + native, backend id 1; refreshed slice smoke results above add DNS cache, signal, net-advanced, TLS, file, loop hooks, UDP unconnected/multicast, negative matrix, parity fuzz, `uring-batch-test`, `cancel-semantics-test` and `uring-cqe-skip-test` epoll/fallback paths plus `simd-scan-test` and `bench-workloads-test`. The attempt-3 `dns-cache-test` run passes on epoll (raw log `linux-dns-cache.log`). |
| Linux io_uring | 本地实测 | `uring-test`, `uring-opt-test`, `uring-multishot-test`, `uring-link-test`, `uring-cqe-skip-test`, `uring-sqpoll-test`, `uring-busypoll-test`, `uring-batch-test`, `uring-file-fixed-test`, `loop-hooks-test`, `udp-unconnected-test`, `udp-multicast-test`, `negative-matrix-test`, `parity-fuzz-test` and `cancel-semantics-test` on real kernel in interpreter + native; attempt-3 `dns-cache-test` passes with backend run `3` (`linux-dns-cache.log`); `simd-scan-test` local parity and `bench-workloads-test` local smoke also recorded; older `linux-epoll.log` predates the backend and is historical. |
| macOS/BSD kqueue | 未验证 | No kqueue backend or macOS/BSD host was available; no result is claimed. |
| Windows 10 IOCP | 本地实测（仅 interpreter 重叠子集） | `win10-iocp.log` + screenshot: backend id 2, timers/wake/op model/TCP overlapped echo/deadline/cancel, existing IOCP smoke. Native Windows codegen, UDP/file overlapped I/O, TLS/DNS/signal paths and portable readiness are not verified. |

## Behavioral consistency (epoll vs IOCP)

One generated AnLang probe (`tests/anio_evidence_smoke.py`, pure AnLang) ran on
both platforms and emits identical markers. The Linux run selected backend 1
(epoll); the Windows VM run selected backend 2 (IOCP). Both logs contain:

```text
CHECK backend_selected=pass
CHECK wake=pass
CHECK timer_one_shot=pass
CHECK timer_repeat=pass
CHECK timer_cancel=pass
CHECK poll_timeout=pass
CHECK loop_stop=pass
CHECK op_model=pass
CHECK op_cancel=pass
CHECK op_deadline=pass
CHECK tcp_echo=pass
ANIO_EVIDENCE_PROBE_OK
```

The Windows run additionally proves IOCP-only behavior:

```text
CHECK iocp_overlapped_timeout=pass
CHECK iocp_overlapped_cancel=pass
```

The probe covers loop wake/stop, one-shot/repeating/cancelled timers, poll
timeout, op ids/completions/deadlines/cancellation, invalid-handle rejection,
TCP loopback echo (`ping`/`pong`), and IOCP `AcceptEx`/`ConnectEx`/`WSASend`/
`WSARecv` completions with timeout and in-flight cancel. Linux also asserts that
the IOCP-only `submit_*` helpers return `-1` on epoll without leaking pending
ops.

A Windows-specific observation is recorded rather than hidden: the interpreter
`clock_gettime` granularity in this VM makes a 25 ms timer occasionally require
a second `poll` even though the wait timeout was requested in milliseconds.
The evidence probe and the existing IOCP smoke use an 80 ms timer and bounded
poll retries; this does not weaken the assertion that the timer fires with the
correct token/event/result, and no engine change was made for it.

## Benchmark reruns and gates

Two independent full runs were archived (same host, same compilers, same
`-O2 -DNDEBUG` reference flags, native anio):

| Run | Command | Result JSON | Markdown | Raw log | Gate |
| --- | --- | --- | --- | --- | --- |
| 1 | `./bench/run.sh --full --reps 5` | `docs/evidence/bench-2026-12-22-reps5.json` | `docs/evidence/bench-2026-12-22-reps5.md` | [bench-2026-12-22.log](bench-2026-12-22.log) | **FAIL** |
| 2 | `./bench/run.sh --full --reps 9` | `docs/evidence/bench-2026-12-22-reps9.json` | `docs/evidence/bench-2026-12-22-reps9.md` | [bench-2026-12-22-reps9.log](bench-2026-12-22-reps9.log) | **FAIL** |

Phase 1 criteria (from `docs/BENCHMARKS.md`): each cell needs throughput
>= 0.97x and p50/p99 <= 1.05x of the better reference, with geometric mean
throughput >= 1.00x. Phase 2 (+30–50%) is **not claimed**.

Measured gate values:

| Run | Geomean throughput ratio | Geomean p99 ratio | Failing cell(s) |
| --- | ---: | ---: | --- |
| 1 (5 reps) | 1.1349x | 0.9492x | TCP 1 conn x 64 B: p99 ratio 2.5277x |
| 2 (9 reps) | 1.1700x | 0.8612x | TCP 1 conn x 4096 B: p99 ratio 1.1655x |

The per-cell tables and every raw repetition are in the result JSON/Markdown
and raw logs. Both runs are reported; the failing cells differ between runs,
which points at host/VM tail-latency noise rather than a stable throughput
regression. The 2026-12-21 baseline in `docs/BENCHMARKS.md` passed with 9
repetitions; the reruns do not reproduce that PASS on this loaded host. No
result was cherry-picked and no Phase 1 PASS is claimed for 2026-12-22.

The expanded matrix (`make bench-matrix-test`, `bench/run.sh --matrix --reps 5`)
now measures 100k timer storm, 10k timer cancellation, TCP echo, UDP echo, 1k
DNS burst and RSS per 1k timers/connections against libuv/Asio; its 2026-12-22
result (`bench/results/2026-12-22-zwy-unbuntu26.json`) records Phase 1 gate
FAIL on the 1k concurrent DNS burst (0.0742x throughput, 65.1 MiB RSS,
16.72x p99); all timer/cancellation/TCP/UDP/RSS cells pass in that run, and
Phase 2 is NOT_MET (+2.6% throughput uplift, +10.9% p99 reduction).
Known benchmark gaps remain: the expanded workload classes (repeating timers,
pipelined request/response, file I/O, 4096-connection/64 KiB payload cells,
DNS warm-cache comparison) are implemented and smoke-validated by
`make bench-workloads-test`, but a quiet-host full-matrix acceptance run and a
sanitizer gate have not been run, so no new Phase 1/Phase 2 claim is made.

The Linux io_uring vs epoll harness (`bench/run_uring.sh --full --reps 5`,
archived at `bench/results/linux-2026-12-22-zwy-unbuntu26.json`) reports timer
~1.02x and op ~1.03x throughput versus epoll but a FAIL on the TCP cells
(0.73-0.80x throughput, p99 1.06-1.32x), geomean throughput 0.8476x; the Phase
2 +30-50% target is not met. The multishot slice sample
(`bench/results/linux-uring-multishot-2026-12-22-zwy-unbuntu26.json`) reports
accept 2.168x and recv 14.677x throughput ratios (geomean 5.640x) on two
workload classes only; full Phase 2 still requires three workloads and
libuv/Asio comparison, so no full Phase 2 claim is made. The opt-in sample
(`bench/results/linux-uring-opt-2026-12-22-zwy-unbuntu26.json`) reports
lenient-gate PASS with no Phase 2 claim; a later local `uring-opt-test` run
recorded parity gate values near 0.95x throughput / 1.06x p50 on the sampled
op cell, so no Phase 2 claim is made there either.

### anio.simd scalar-vs-SIMD benchmark

- 证据标记: 本地实测（命令 + 原始输出摘要）
- 命令: `ANLANG_ROOT=/home/zwy/AnLangCode python3 bench/simd_runner.py
  --mode full --reps 5 --cpus baseline,native --results-dir bench/results
  --tag zwy-unbuntu26` (default `min_throughput_ratio=0.97`) and
  `ANLANG_ROOT=/home/zwy/AnLangCode make simd-bench-test`
- 退出码: `0` for both
- 原始输出摘要:
  - `Parity: **pass** (digest 3480736796330590685, rows 24)`
  - `Gate: **PASS** (min throughput ratio 0.97; ... failed cells: none)`
  - `GATE status=PASS min_throughput_ratio=0.97 failed_cells=0 parity=ok`
  - every gate cell has `throughput_pass=true`; native/baseline
    `find_header_end` ratios are 3.483x / 3.645x after the inlined SIMD
    newline scan in `find_header_end`; `fnv1a64`/`adler32` are
    1.002x/1.047x native and 1.022x/1.028x baseline; all 24 cells pass 0.97
  - `SIMD_BENCH_GATE positive source=default min_throughput_ratio=0.97
    status=PASS failed_cells=0`
  - `SIMD_BENCH_GATE negative source=explicit min_throughput_ratio=999999.0
    status=FAIL failed_cells=12`
  - artifacts: `bench/results/2026-12-22-simd-zwy-unbuntu26.json` and
    `bench/results/2026-12-22-simd-zwy-unbuntu26.md`
- 未验证（非 x86_64 平台的 `anio.simd` 实测；本 artifact 只覆盖 Linux
  x86_64 `baseline`/`native` CPU profiles）.

## Unverified checklist

The following items are explicitly **未验证（unverified；unverified does not
mean pass）** and must not be cited as local-measured:

- 未验证（macOS/BSD kqueue 真实路径：无 kqueue backend、无 macOS/BSD host；
  epoll/io_uring 的 DNS/TLS/file/signal/net-advanced/loop-hooks/
  udp-unconnected/udp-multicast/uring-file-fixed/negative-matrix/
  parity-fuzz/benchmark/cancel-semantics/cqe-skip/simd-scan/bench-workloads
  结果不能外推到 kqueue）.
- 未验证（Windows IOCP 真实路径：新 slice 的 DNS cache、TLS transport、
  多线程 worker/cross-thread cancel/stop、POSIX signal、loop idle/prepare/
  check hooks、unconnected UDP、UDP multicast、io_uring generated fixed-file
  reuse、io_uring batch submit/harvest coalescing、io_uring CQE_SKIP_SUCCESS
  取消语义、negative matrix、parity fuzz、SIMD scan/copy 与 expanded
  bench workloads 均无 IOCP 实现/实测；Windows native codegen 未跑，只有旧
  VM interpreter overlapped 子集证据）.
- 未验证（Linux 上 TLS transport 的 io_uring loop 路径、async file 的真实
  io_uring 直接文件完成路径、真实旧内核缺少 `IORING_REGISTER_FILES`/
  multishot/PBUF_RING/CQE_SKIP_SUCCESS 的 fallback 路径、io_uring batch
  partial-submit/retry 在旧内核或受限容器上的真实拒绝路径、多主机/跨网段
  UDP multicast，以及 SIMD 的 anio-specific 性能增益）.
- 未验证（TSan/UBSan 全量门禁、Windows sanitizer、quiet-host/隔离 CPU
  多次中位数 benchmark，以及 expanded workload classes 的完整矩阵验收）.
- 未验证（真实公网 DNS/证书链与第三方服务；DNS/TLS 本地证据只覆盖本机
  mock resolver 与 loopback TLS server）.
- 未验证（非 x86_64 平台的 `anio.simd` 实测；2026-12-22 artifact 只覆盖
  Linux x86_64 `baseline`/`native` CPU profiles）.

## Known gaps

- **io_uring**: remaining gaps are real old-kernel multishot/PBUF_RING/
  CQE_SKIP_SUCCESS fallback (only forced legacy/per-op/force-errno fallback
  paths were run locally), direct io_uring file-completion path, real
  old-kernel batch partial-submit rejection paths, and parity of the newer
  slices on restricted kernels. The base backend and all 2026-12-22
  opt-in/multishot/link/cqe-skip/SQPOLL/busy-poll/batch-coalescing slices are
  locally measured on this host (outputs above); no macOS/BSD/Windows
  io_uring claim exists.
- **kqueue**: no backend and no macOS/BSD host, so every kqueue cell is
  unverified.
- **Windows native codegen**: `anlangc build` on the VM is not ported; all
  IOCP evidence is interpreter mode. Windows native interpreter/native parity
  is unverified.
- **IOCP coverage**: one in-flight submission per fd, copy-based send/recv,
  bounded 64 registration/pending slots, no overlapped file or UDP operations,
  no zero-copy caller-buffer ops, no per-request `CancelIoEx` target, and no
  portable readiness wrapper for `anio.tcp`/`anio.op_tcp`; the DNS/TLS/file/
  signal/net-advanced slices have no IOCP path verified.
- **Windows toolchain pairing**: newer AnLangCode stdlib syntax does not parse
  in the available Windows interpreter binary; the evidence pins
  `win-port`/`038ac3d` and records both hashes. A rebuilt Windows toolchain
  should replace this workaround.
- **Benchmark host noise**: the host also runs the QEMU Windows VM and desktop
  load; p99 cells move between runs. Quiet-host/isolated-CPU runs and repeated
  medians are required before any Phase 1/2 conclusion.
- **Sanitizers**: no full ASan/UBSan/TSan job was run for this evidence set;
  only the native smoke scripts' LSan/ASan preload passes are recorded.
- **DNS/UDP/file/TLS on Windows**: not implemented/verified; see the matrix.
- **DNS cache baseline history (resolved)**: the attempt-2 snapshot
  (`063d9926a3b059d27d2f8afb808386a019bdb6fc`) `make dns-cache-test` failed in
  the io_uring/interpreter path with `E_CONTROL_FLOW [EVAL]` and was recorded
  as `未验证（失败）`. The root cause was the poll expiry-vs-harvest race fixed
  in `2262d84bef9d35404e64f6b8bf1d0e428f8ae9f1` and documented in
  `2789fa4c7e3a6e90e6e9dd1df1fd06682c4cd59d`. On baseline
  `5922b27521c13f6d5200233f31e15d92ae93d779` the full target passes locally
  (`anio dns cache smoke ok (interpreter + native, backends=[1, 3], mock
  queries=88, dropped=12, silent queries=8)`, raw log
  `docs/evidence/linux-dns-cache.log`); no current-baseline failure remains.
- **Test timing sensitivity**: `dns-cache-test` (mock resolver timing) and
  `tls-transport-test` (loopback backpressure partial-write counters) have
  timing-sensitive assertions on this fast host; the exit-0 runs above are
  recorded without weakening any test or changing engine behavior. The
  `063d992` DNS failure was diagnosed as the expiry-vs-harvest race fixed in
  `2262d84`, not the timing-margin note, and the current baseline target
  passes; widening margins / making the peer deterministic remains follow-up
  test work.

## Next tasks

1. Add a kqueue backend and run the slice smoke tests on macOS/BSD CI or
   hardware; publish raw logs before changing any kqueue cell from `未验证`.
2. Run the refreshed slices on a restricted kernel/container (real SQPOLL
   denial, old kernel without multishot/PBUF_RING) and record real fallback
   outputs instead of relying only on diagnostic force switches.
3. Rebuild the Windows AnLang toolchain from the current tree, verify
   interpreter/native parity, implement the missing IOCP paths for the new
   slices (file/DNS/TLS/signal/workers) or explicitly keep them unverified.
4. Run the expanded benchmark workload classes (repeating timers, pipelined
   request/response, file I/O, larger TCP cells, DNS warm-cache) on a quiet,
   CPU-isolated host with sanitizers green, and add an anio-specific SIMD
   before/after benchmark; only then evaluate Phase 1 and Phase 2 gates.
5. Re-run the local IO/POSIX `--vm` evidence capture after replacing the pinned
   `win-port` stdlib workaround, and keep the VM agent loop alive for
   unattended runs.
6. The `dns-cache-test` `E_CONTROL_FLOW [EVAL]` regression is resolved by
   `2262d84`/`2789fa4` and re-verified locally in attempt 3; harden the
   timing-sensitive DNS-cache/TLS-transport smoke assertions as follow-up
   while keeping their existing coverage and assertions intact.

## Reproduce the evidence checks

```sh
cd /home/zwy/dev/anio-wt/anio-evidence-refresh-4
ANLANG_ROOT=/home/zwy/AnLangCode make test
ANLANG_ROOT=/home/zwy/AnLangCode make cancel-semantics-test
ANLANG_ROOT=/home/zwy/AnLangCode make uring-cqe-skip-test
ANLANG_ROOT=/home/zwy/AnLangCode make simd-scan-test
ANLANG_ROOT=/home/zwy/AnLangCode make bench-workloads-test
ANLANG_ROOT=/home/zwy/AnLangCode make uring-batch-test
ANLANG_ROOT=/home/zwy/AnLangCode make dns-cache-test
ANLANG_ROOT=/home/zwy/AnLangCode make evidence-test
```

`make evidence-test` fails if any referenced raw log, benchmark JSON/Markdown,
screenshot or key marker is missing, if a claimed `本地实测` artifact is not
present, if a cited Makefile target is missing, if a cited commit SHA is not in
`git log`, if a slice entry lacks its raw markers or explicit
local-measured/unverified labels, or if the unverified checklist is
empty/ambiguous. It also re-runs the local epoll probe in both AnLang modes
and prints `ANIO_EVIDENCE_REFRESH_OK` plus the refreshed evidence summary line
after the checks pass.
