# anio cross-platform and performance evidence

Status: **partial, evidence-backed**. This document records what was actually
run on this machine and in the local Windows 10 VM, what passed, what failed,
and what remains unverified. A backend or capability is `passed` only when a
raw log, benchmark result or screenshot in this directory backs it. Platforms
without a run are `unverified`, not `passed`.

Evidence was collected on 2026-12-22 from branch `feat/anio-evidence` at anio
engine commit `b39852f92b27fcf8e05e834b19e4261a61d4123a`
(`src/anio.anl` SHA-256 `a9c524bac5b9384b9761d27c8b92287bdc715e15f588e09751cf2ea076a10e50`).
The evidence commit itself adds docs, evidence artifacts, the probe/validator
tests and Makefile targets; it does not change the engine source measured here.

## Provenance and environment

| Item | Value |
| --- | --- |
| anio engine commit | `b39852f92b27fcf8e05e834b19e4261a61d4123a` |
| anio `src/anio.anl` SHA-256 | `a9c524bac5b9384b9761d27c8b92287bdc715e15f588e09751cf2ea076a10e50` |
| Linux host / kernel / arch | `zwy-unbuntu26`; `Linux 7.3.0-15-generic #15-Ubuntu SMP PREEMPT_DYNAMIC Mon Nov 30 18:49:54 UTC 2026`; `x86_64` |
| CPU | Intel(R) Core(TM) i7-14700K, 28 logical CPUs; benchmark pinned to CPU 0 |
| Linux AnLang compiler | `/home/zwy/AnLangCode/build/anlangc`, `anlangc 0.1.0`, SHA-256 `4ca94a27a39e9bfd57e2652bfb8cbd9a0830dfe43dd60eb46b80da46cafcf47d` |
| AnLangCode checkout at Linux collection | HEAD `3238b0333ed1f6424c65d85df4b36ed0a6e46816` when the log was written (the shared worktree moved during the session; the binary SHA-256 above is authoritative) |
| Reference compilers | Ubuntu clang version 22.1.8 (`clang`, `clang++`) |
| libuv | 1.51.0, tag `v1.51.0`, commit `5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b` |
| Asio | standalone `asio-1-30-2`, commit `12e0ce9e0500bf0f247dbd1ae894272656456079` |
| Windows guest | Microsoft Windows `10.0.19045.2965` (Windows 10 22H2 x64), QEMU VM |
| Windows interpreter | `anlangc.exe` `anlangc 0.1.0`, SHA-256 `e1c19c6c2356eace8bbc9e67f0136cb57c852e264e09729eac558b259737357f` |
| Windows toolchain provenance | AnLangCode `win-port` commit `011353e28fa69df561979e2be8fcb40710bc7fd5`; stdlib submodule `038ac3d4a028523e2c1c49dc46e3896ceb230598`; `std/os.anl` SHA-256 `9669dd0f7ae2dde1467e5aa53d42cc5cd422e0ce886f609b847a10c97d99a3bf` |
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
`bench/results/2026-12-22-zwy-unbuntu26.json`,
`bench/results/2026-12-22-zwy-unbuntu26.md` (the latter two now hold the
2026-12-22 expanded matrix result; the earlier reps9 run is archived under
`docs/evidence/`).

- [linux-epoll.log](linux-epoll.log) — command, `uname`, kernel, commit,
  compiler and AnLang binary hashes, probe output for interpreter and native,
  and raw output of every existing smoke target.
- [win10-iocp.log](win10-iocp.log) — Windows version, `certutil` hash of the
  guest binary, stdlib provenance, probe and IOCP smoke output, guest rc.
- [win10-iocp-desktop.png](win10-iocp-desktop.png) — VNC screenshot of the
  guest console showing the same run (`backend 2`, all `CHECK ...=pass`,
  `PROBE_RC=0`, `IOCP_SMOKE_RC=0`).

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
make evidence-test
```

`make evidence-test` validates the committed logs/JSON/PNG markers and runs
the same pure-AnLang probe locally in interpreter and native modes. It does
not contact the VM or the network.

## Capability matrix

Status vocabulary: `passed`, `failed`, `unverified`. “passed” always has a raw
artifact in this directory; “unverified” means no run exists in this evidence
set (usually because the backend is not implemented yet).

| Capability | Linux epoll | Linux io_uring | macOS/BSD kqueue | Windows 10 IOCP |
| --- | --- | --- | --- | --- |
| Loop create/free/backend id, wakeup, stop | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | passed (interpreter, VM) |
| One-shot/repeating/cancelled timers, ordering, poll timeout | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | passed (interpreter, VM) |
| Op ids, completion queue, deadlines, cancel/reject rules | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | passed (interpreter, VM) |
| TCP loopback accept/connect/send/recv echo | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | passed for overlapped `submit_*` subset (interpreter, VM) |
| `anio.tcp` readiness API and `anio.op_tcp` helpers | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | unverified (readiness API not mapped to IOCP) |
| Connected UDP datagrams | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | unverified (no overlapped UDP) |
| Anonymous pipes | passed (interpreter + native) | unverified (no backend) | unverified (no backend) | unverified (no anio path exercised) |
| DNS wire codec, cache, resolver config, async UDP query | passed (interpreter + native, mock server) | unverified (no backend) | unverified (no backend) | unverified (DNS transport depends on epoll readiness) |
| Async file I/O | unverified (no async file module in this tree) | unverified (no backend) | unverified (no backend) | unverified (no overlapped file I/O) |
| TLS transport hook | unverified (no implementation/evidence) | unverified (no backend) | unverified (no backend) | unverified (no implementation/evidence) |
| Cross-backend behavior consistency probe | passed (epoll backend 1) | unverified (no backend) | unverified (no backend) | passed (IOCP backend 2) for the common 11 checks |
| Native binary mode on the platform | passed (Linux native) | unverified (no backend) | unverified (no host) | unverified (no Windows native codegen) |
| Sanitizer (ASan/UBSan/TSan) gate | unverified (not run here) | unverified | unverified | unverified |
| libuv/Asio Phase 1 benchmark gate | failed on one TCP cell in both 2026-12-22 reruns; expanded matrix also fails DNS burst (2026-12-22); see below | unverified | unverified | unverified |

Backend-level summary:

| Backend | Status | Why |
| --- | --- | --- |
| Linux epoll + eventfd | passed | `linux-epoll.log`: probe interpreter + native, all existing smoke targets, backend id 1. |
| Linux io_uring | unverified | `src/anio.anl` has no io_uring backend and no io_uring selection/fallback path; AnLangCode low-level primitives exist but are unused by anio. No result is claimed. |
| macOS/BSD kqueue | unverified | No kqueue backend or macOS/BSD host was available; no result is claimed. |
| Windows 10 IOCP | passed for the implemented overlapped subset, interpreter only | `win10-iocp.log` + screenshot: backend id 2, timers/wake/op model/TCP overlapped echo/deadline/cancel, existing IOCP smoke. Native Windows codegen, UDP/file overlapped I/O and portable readiness are not implemented. |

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
FAIL on the 1k concurrent DNS burst (0.074x throughput, 65.1 MiB RSS); all
timer/cancellation/TCP/UDP/RSS cells pass in that run, and Phase 2 is NOT_MET
(+2.6% throughput uplift, +10.9% p99 reduction).
Known benchmark gaps remain: repeating timers, pipelined request/response, file
I/O, 4096-connection and 64 KiB payload cells, DNS warm-cache comparison, and a
sanitizer gate are not implemented/run by the harness.

## Known gaps

- **io_uring**: no anio backend, no backend selection and no epoll→io_uring
  fallback test. The capability is unverified; the roadmap item remains open.
- **kqueue**: no backend and no macOS/BSD host, so every kqueue cell is
  unverified.
- **Windows native codegen**: `anlangc build` on the VM is not ported; all
  IOCP evidence is interpreter mode. Windows native interpreter/native parity
  is unverified.
- **IOCP coverage**: one in-flight submission per fd, copy-based send/recv,
  bounded 64 registration/pending slots, no overlapped file or UDP operations,
  no zero-copy caller-buffer ops, no per-request `CancelIoEx` target, and no
  portable readiness wrapper for `anio.tcp`/`anio.op_tcp`.
- **Windows toolchain pairing**: newer AnLangCode stdlib syntax does not parse
  in the available Windows interpreter binary; the evidence pins
  `win-port`/`038ac3d` and records both hashes. A rebuilt Windows toolchain
  should replace this workaround.
- **Benchmark host noise**: the host also runs the QEMU Windows VM and desktop
  load; p99 cells move between runs. Quiet-host/isolated-CPU runs and repeated
  medians are required before any Phase 1/2 conclusion.
- **Sanitizers**: no ASan/UBSan/TSan job was run for this evidence set.
- **DNS/UDP/file/TLS on Windows**: not implemented/verified; see the matrix.

## Next tasks

1. Implement a Linux io_uring backend in pure AnLang with explicit
   epoll fallback, then run the same probe and the epoll-vs-io_uring parity
   matrix; keep io_uring `unverified` until that log exists.
2. Add a kqueue backend and run it on macOS/BSD CI or hardware; publish raw
   logs before changing any kqueue cell from `unverified`.
3. Rebuild the Windows AnLang toolchain from the current tree, verify
   interpreter/native parity, and replace the pinned `win-port` stdlib
   workaround with a same-commit toolchain.
4. Extend IOCP parity: `ReadFile`/`WriteFile` overlapped file I/O,
   `WSARecvFrom`/`WSASendTo`, zero-copy `recv_into`/`send_from`, per-request
   cancel, pre-posted `AcceptEx`, and a portable completion wrapper for
   `anio.tcp`/`anio.op_tcp`.
5. Expand the benchmark harness to the missing workload classes and run it on
   a quiet, CPU-isolated host with sanitizers green; only then evaluate Phase 1
   and Phase 2 gates.
6. Keep the VM agent loop alive for unattended runs, or standardize the
   HMP/VNC fallback used here, so screenshots and raw guest output remain
   reproducible.

## Reproduce the evidence checks

```sh
cd /home/zwy/dev/anio-wt/anio-evidence
ANLANG_ROOT=/home/zwy/AnLangCode make test
ANLANG_ROOT=/home/zwy/AnLangCode make evidence-test
```

`make evidence-test` fails if any referenced raw log, benchmark JSON/Markdown,
screenshot or key marker is missing, or if a claimed `passed` artifact is not
present. It also re-runs the local epoll probe in both AnLang modes.
