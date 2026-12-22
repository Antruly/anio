#!/usr/bin/env python3
"""Validate the refreshed 2026-12-22 anio evidence document.

Checks (pure documentation/evidence validation; no engine execution):
  - required sections and markers exist in docs/evidence/ANIO_EVIDENCE.md;
  - every `make <target>` referenced by the evidence document exists as a real
    target parsed from the repository Makefile;
  - every 40-hex commit SHA cited by the evidence document is present in
    `git log --all`;
  - each refreshed slice entry names its Makefile target, commit SHA and raw
    output marker, and carries an explicit local-measured or unverified label;
  - the unverified checklist is non-empty and uses explicit wording covering
    macOS/BSD kqueue, Windows IOCP and other unrun paths;
  - no scratch/temporary directory paths appear in the evidence document;
  - attempt-3 state: `dns-cache-test` is local-measured (not a failed slice),
    its raw pass line and log are present, and the `uring-batch-test` slice
    exposes its raw log and markers;
  - attempt-4 state: baseline `dcbfc5444ae8901cc8297a103c515f10735eaf5f` is
    recorded, cancellation semantics (`CANCEL_SEMANTICS_OK`), CQE_SKIP_SUCCESS
    (`URING_CQE_SKIP_OK`), SIMD scan/copy (`SIMD_SCAN_CAPS`) and benchmark
    workload (`anio bench workloads smoke ok`) slices expose raw logs/markers,
    and no merged slice is counted as failed;
  - prints ANIO_EVIDENCE_REFRESH_OK and an evidence summary line on success.

Run from the repository root:
    python3 tests/anio_evidence_refresh_smoke.py
"""
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOC = REPO / "docs" / "evidence" / "ANIO_EVIDENCE.md"
MAKEFILE = REPO / "Makefile"

SNAPSHOT = "4d98c0abc7b40a09df78175767d9dbd0d061d9e9"

REQUIRED_SECTIONS = (
    "# anio cross-platform and performance evidence",
    "## Provenance and environment",
    "## Commands",
    "## 2026-12-22 slice evidence refresh",
    "## Capability matrix",
    "## Behavioral consistency (epoll vs IOCP)",
    "## Benchmark reruns and gates",
    "## Unverified checklist",
    "## Known gaps",
    "## Next tasks",
    "## Reproduce the evidence checks",
)

REQUIRED_ARTIFACT_MARKERS = (
    "docs/evidence/linux-epoll.log",
    "docs/evidence/win10-iocp.log",
    "docs/evidence/win10-iocp-desktop.png",
    "docs/evidence/bench-2026-12-22.log",
    "bench/results/2026-12-22-zwy-unbuntu26.json",
    "docs/evidence/linux-uring-batch.log",
    "docs/evidence/linux-dns-cache.log",
    "docs/evidence/linux-cancel-semantics.log",
    "docs/evidence/linux-uring-cqe-skip.log",
    "docs/evidence/linux-simd-scan.log",
    "docs/evidence/linux-bench-workloads.log",
)

# (slice label, slice commit, Makefile target, raw marker(s))
REQUIRED_SLICES = (
    ("io_uring multishot/provided buffers",
     "c8cbadcab57bea92314daae4e2d684f9b107b641",
     "uring-multishot-test",
     ("anio uring multishot smoke ok", "MS_PBUF mode=1", "MS_LEGACY_PBUF mode=2")),
    ("IO_LINK + CQE_SKIP_SUCCESS",
     "4f6bf33249119007f8f6540f66bdd41f20b1f99c",
     "uring-link-test",
     ("anio uring link smoke ok", "cqe skip ok io_uring", "LINK_PROBE rc=0 caps=3")),
    ("SQPOLL/SINGLE_ISSUER/deferred taskrun",
     "d414783b8b78efe6535fa9ecefb924928da8efbf",
     "uring-sqpoll-test",
     ("anio uring sqpoll smoke ok", "SQPOLL_PASS case=sqpoll",
      "SQPOLL_PASS case=single_issuer", "SQPOLL_PASS case=defer_taskrun")),
    ("adaptive busy-poll",
     "4d98c0abc7b40a09df78175767d9dbd0d061d9e9",
     "uring-busypoll-test",
     ("anio uring busypoll smoke ok", "busy_poll hit ok", "busy_poll miss ok")),
    ("DNS cache/resolver fallback",
     "d20ab6485078f9b7c9e06adabbd2824bab7fa700",
     "dns-cache-test",
     ("anio dns cache smoke ok", "backends=[1, 3]")),
    ("POSIX signal wakeup/cross-thread wakeup",
     "52c4cffeaab307a0ecbbbd9aef9985bf5608163b",
     "signal-wakeup-test",
     ("anio signal wakeup smoke ok",)),
    ("net-advanced workers/post/shutdown",
     "2fc4ba1c13889a04849eb6cb4b66d20bca3c0a1a",
     "net-advanced-test",
     ("anio net advanced smoke ok",)),
    ("async TLS transport",
     "6a35b2b07eea197d79165dc1ff5605729747a15c",
     "tls-transport-test",
     ("anio tls transport smoke ok",)),
    ("async file I/O",
     "2f5a00b655ea1c007184da7dc1965beba1d25c8d",
     "file-test",
     ("anio file smoke ok",)),
    ("bench-matrix Phase 1 FAIL / Phase 2 NOT_MET",
     "1c08ff8bfdf62507dea31e37c09864731082b80f",
     "bench-matrix-test",
     ("Phase 1", "FAIL", "NOT_MET", "Geomean throughput ratio: 1.0261")),
    ("loop idle/prepare/check hooks and run/run_once",
     "3603c6a568749652691bc633d4deb6c3b35845b6",
     "loop-hooks-test",
     ("LOOP_HOOKS_OK", "LOOP_HOOKS_BACKEND provider=1",
      "LOOP_HOOKS_PASS case=prepare_check_order")),
    ("UDP IPv4 multicast join/leave and loopback I/O",
     "063d9926a3b059d27d2f8afb808386a019bdb6fc",
     "udp-multicast-test",
     ("UDP_MULTICAST_OK", "UDP_MULTICAST_PASS case=join_leave",
      "UDP_MULTICAST_PASS case=loopback_send_recv")),
    ("unconnected UDP sendto/recvfrom",
     "a8c24198f67acd72f74fc03d8058862701bba718",
     "udp-unconnected-test",
     ("UDP_UNCONN_OK", "UDP_UNCONN_PASS case=unconnected_sendto_recvfrom")),
    ("io_uring registered fixed-file reuse",
     "65c05c56f262eb7ef14420d71c8374926611fa31",
     "uring-file-fixed-test",
     ("anio uring file fixed smoke ok",
      "URING_FILE_FIXED_CAP name=slots slots=64",
      "URING_FILE_FIXED_PASS case=fixed_read_write")),
    ("negative-case and error-code matrix",
     "71da311d0189b5b253ed83d5e2b95bbb40276d74",
     "negative-matrix-test",
     ("NEG_MATRIX_OK cases=", "anio negative matrix smoke ok")),
    ("deterministic op-model parity fuzz",
     "7521fc7ef867d5b6ea7f50919e7beb70996431d3",
     "parity-fuzz-test",
     ("PARITY_FUZZ seeds=", "mismatches=0", "anio parity fuzz smoke ok")),
    ("io_uring batch submit/harvest coalescing",
     "5922b27521c13f6d5200233f31e15d92ae93d779",
     "uring-batch-test",
     ("URING_BATCH_PASS case=high_batch",
      "URING_BATCH_PASS case=raw_partial_retry",
      "URING_BATCH_PASS case=linked_chain_batch",
      "URING_BATCH_PASS case=epoll_fallback_parity",
      "URING_BATCH_OK")),
    ("cancellation semantics",
     "823c301738392506de6fa13b8abed56ad0ddfbe9",
     "cancel-semantics-test",
     ("CANCEL_SEMANTICS_OK cases=41",
      "CANCEL_PASS case=timer.cancel_pending errno=0",
      "CANCEL_PASS case=uring_read.cancel_pending errno=0",
      "anio cancel semantics smoke ok")),
    ("fire-and-forget CQE_SKIP_SUCCESS",
     "98aa81c380fcc0e5340c439e2c7fd9fe716e9a51",
     "uring-cqe-skip-test",
     ("URING_CQE_SKIP_OK",
      "URING_CQE_SKIP_PASS case=nop_marker",
      "URING_CQE_SKIP_PASS case=epoll_fallback_parity",
      "anio uring cqe skip smoke ok")),
    ("pure-AnLang SIMD scan/copy",
     "18b06e963a55ac6ae8805cdc070905d426122f24",
     "simd-scan-test",
     ("SIMD_SCAN_CAPS features=7 path=1 width=32",
      "SIMD_SCAN_CAPS features=1 path=0 width=0",
      "SIMD_SCAN_OK",
      "anio simd scan smoke ok")),
    ("benchmark workload expansion",
     "754ba802e656c78acb4c804c7bb2fedd2ef9dd09",
     "bench-workloads-test",
     ("anio bench workloads smoke ok",
      "quick harness ok (2026-12-22-zwy-unbuntu26.json, rows=66)",
      "new driver interpreter/native parity ok")),
)

# Slices whose latest local run failed at the current baseline. Attempt 3
# re-ran dns-cache-test after the 2262d84 expiry-vs-harvest fix and it passes,
# so no required slice is counted as failed any more; the historical failure
# markers stay mandatory in the document for traceability.
FAILED_SLICE_TARGETS = set()

REQUIRED_FAILURE_MARKERS = (
    "未验证（失败",
    "E_CONTROL_FLOW [EVAL]",
)

REFRESH2_SNAPSHOT = "063d9926a3b059d27d2f8afb808386a019bdb6fc"
REFRESH3_SNAPSHOT = "5922b27521c13f6d5200233f31e15d92ae93d779"
REFRESH4_SNAPSHOT = "dcbfc5444ae8901cc8297a103c515f10735eaf5f"
MERGED_SLICE_COMMITS = (
    "18b06e963a55ac6ae8805cdc070905d426122f24",
    "754ba802e656c78acb4c804c7bb2fedd2ef9dd09",
    "98aa81c380fcc0e5340c439e2c7fd9fe716e9a51",
    "124cf4be6385ae718186a6c7ef3bb6f6d39bac94",
    "59c76ae5990dd3ccefb9cf66a0baad6ec3ae711a",
)
DNS_CACHE_PASS_MARKER = (
    "anio dns cache smoke ok (interpreter + native, backends=[1, 3], "
    "mock queries=88, dropped=12, silent queries=8)"
)
EVAL_ABORT_PASS_MARKER = (
    "anio uring eval abort smoke ok (interpreter + native, backends=[1, 3], "
    "backend runs=[1, 1, 3, 3], mock queries=4, silent queries=4)"
)
REQUIRED_SLICE_LOGS = {
    "uring-batch-test": "docs/evidence/linux-uring-batch.log",
    "dns-cache-test": "docs/evidence/linux-dns-cache.log",
    "cancel-semantics-test": "docs/evidence/linux-cancel-semantics.log",
    "uring-cqe-skip-test": "docs/evidence/linux-uring-cqe-skip.log",
    "simd-scan-test": "docs/evidence/linux-simd-scan.log",
    "bench-workloads-test": "docs/evidence/linux-bench-workloads.log",
}

REQUIRED_LOG_MARKERS = {
    "cancel-semantics-test": (
        "CANCEL_SEMANTICS_OK cases=41",
        "CANCEL_PASS case=timer.cancel_pending errno=0",
        "CANCEL_PASS case=uring_read.cancel_pending errno=0",
        "anio cancel semantics smoke ok",
        "rc=0",
    ),
    "uring-cqe-skip-test": (
        "URING_CQE_SKIP_OK",
        "URING_CQE_SKIP_PASS case=nop_marker",
        "URING_CQE_SKIP_PASS case=epoll_fallback_parity",
        "anio uring cqe skip smoke ok",
        "rc=0",
    ),
    "simd-scan-test": (
        "SIMD_SCAN_CAPS features=7 path=1 width=32",
        "SIMD_SCAN_CAPS features=1 path=0 width=0",
        "SIMD_SCAN_OK",
        "anio simd scan smoke ok",
        "rc=0",
    ),
    "bench-workloads-test": (
        "positional file API ok (interpreter + native)",
        "quick harness ok (2026-12-22-zwy-unbuntu26.json, rows=66)",
        "new driver interpreter/native parity ok",
        "anio bench workloads smoke ok",
        "rc=0",
    ),
}

REQUIRED_TARGETS = {
    "test",
    "uring-multishot-test",
    "uring-link-test",
    "uring-sqpoll-test",
    "uring-busypoll-test",
    "dns-cache-test",
    "signal-wakeup-test",
    "net-advanced-test",
    "tls-transport-test",
    "file-test",
    "bench-matrix-test",
    "loop-hooks-test",
    "udp-multicast-test",
    "udp-unconnected-test",
    "uring-file-fixed-test",
    "negative-matrix-test",
    "parity-fuzz-test",
    "uring-batch-test",
    "cancel-semantics-test",
    "uring-cqe-skip-test",
    "simd-scan-test",
    "bench-workloads-test",
    "evidence-test",
}

LOCAL_LABEL = "本地实测（命令 + 原始输出摘要）"
UNVERIFIED_LABEL = "未验证（"


def fail(message, extra=""):
    print(message, file=sys.stderr)
    if extra:
        sys.stderr.write(extra)
        if not extra.endswith("\n"):
            print(file=sys.stderr)
    sys.exit(1)


def parse_makefile_targets(path):
    if not path.is_file():
        fail(f"missing Makefile: {path}")
    targets = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)[ \t]*:(?!=)", line)
        if match:
            targets.add(match.group(1))
    return targets


def extract_make_references(text):
    refs = []
    pattern = re.compile(
        r"\bmake[ \t]+("
        r"[A-Za-z0-9][A-Za-z0-9_.-]*"
        r"(?:[ \t]+[A-Za-z0-9][A-Za-z0-9_.-]*)*"
        r")"
    )
    for match in pattern.finditer(text):
        for token in re.split(r"[ \t]+", match.group(1).strip()):
            if token:
                refs.append(token)
    return refs


def extract_commit_shas(text):
    pattern = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")
    return sorted(set(pattern.findall(text)))


def git_log_commits():
    proc = subprocess.run(
        ["git", "-C", str(REPO), "log", "--all", "--format=%H"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        fail("git log failed while validating cited commit SHAs",
             proc.stderr.decode("utf-8", "replace"))
    return set(proc.stdout.decode("utf-8", "replace").split())


def parse_unverified_section(text):
    match = re.search(r"^## Unverified checklist[ \t]*\n(.*?)(?=^## )",
                      text, flags=re.M | re.S)
    return match.group(1) if match else None


def main():
    if not DOC.is_file():
        fail(f"missing evidence document: {DOC}")
    doc_text = DOC.read_text(encoding="utf-8")
    low = doc_text.lower()

    # 1. Required sections and core markers.
    for marker in REQUIRED_SECTIONS:
        if marker not in doc_text:
            fail(f"{DOC} missing required section/marker: {marker}")
    for marker in REQUIRED_ARTIFACT_MARKERS:
        if marker not in doc_text:
            fail(f"{DOC} missing required artifact marker: {marker}")
    if SNAPSHOT not in doc_text:
        fail(f"{DOC} missing snapshot commit {SNAPSHOT}")
    if REFRESH2_SNAPSHOT not in doc_text:
        fail(f"{DOC} missing refresh-2 baseline commit {REFRESH2_SNAPSHOT}")
    if REFRESH3_SNAPSHOT not in doc_text:
        fail(f"{DOC} missing refresh-3 baseline commit {REFRESH3_SNAPSHOT}")
    if REFRESH4_SNAPSHOT not in doc_text:
        fail(f"{DOC} missing refresh-4 baseline commit {REFRESH4_SNAPSHOT}")
    for commit in MERGED_SLICE_COMMITS:
        if commit not in doc_text:
            fail(f"{DOC} missing merged slice commit {commit}")
    for marker in REQUIRED_FAILURE_MARKERS:
        if marker not in doc_text:
            fail(f"{DOC} missing required failure marker: {marker}")
    if "dns-cache-test" in FAILED_SLICE_TARGETS:
        fail("attempt-3 state: dns-cache-test must no longer be counted "
             "as a failed slice")
    for marker in (DNS_CACHE_PASS_MARKER, EVAL_ABORT_PASS_MARKER):
        if marker not in doc_text:
            fail(f"{DOC} missing raw attempt-3 pass marker: {marker!r}")
    for target, rel_log in REQUIRED_SLICE_LOGS.items():
        log_path = REPO / rel_log
        if not log_path.is_file():
            fail(f"missing slice raw log for {target}: {rel_log}")
        log_text = log_path.read_text(encoding="utf-8")
        if target == "uring-batch-test":
            for marker in ("URING_BATCH_OK", "URING_BATCH_PASS case=high_batch",
                           "URING_BATCH_PASS case=linked_chain_batch",
                           "anio uring batch smoke ok"):
                if marker not in log_text:
                    fail(f"{rel_log} missing marker: {marker!r}")
        elif target == "dns-cache-test":
            for marker in (DNS_CACHE_PASS_MARKER, EVAL_ABORT_PASS_MARKER,
                           "rc=0"):
                if marker not in log_text:
                    fail(f"{rel_log} missing marker: {marker!r}")
        for marker in REQUIRED_LOG_MARKERS.get(target, ()):
            if marker not in log_text:
                fail(f"{rel_log} missing marker: {marker!r}")
    if "2026-12-22" not in doc_text:
        fail(f"{DOC} missing 2026-12-22 date marker")
    for required in ("本地实测", "未验证", "unverified", "Phase 1", "Phase 2"):
        if required not in doc_text:
            fail(f"{DOC} missing status vocabulary marker: {required}")

    # 2. Every Makefile target referenced by the document must exist.
    make_targets = parse_makefile_targets(MAKEFILE)
    missing_required_targets = sorted(REQUIRED_TARGETS - make_targets)
    if missing_required_targets:
        fail("Makefile missing required targets: "
             + ", ".join(missing_required_targets))
    referenced = extract_make_references(doc_text)
    if not referenced:
        fail(f"{DOC} cites no `make <target>` command")
    unknown = sorted({t for t in referenced if t not in make_targets})
    if unknown:
        fail(f"{DOC} cites missing Makefile target(s): " + ", ".join(unknown))
    for target in sorted(REQUIRED_TARGETS):
        if target not in referenced:
            fail(f"{DOC} does not cite required make target: {target}")

    # 3. Every cited 40-hex commit SHA must be present in git log.
    shas = extract_commit_shas(doc_text)
    if not shas:
        fail(f"{DOC} cites no commit SHA")
    known = git_log_commits()
    missing_shas = [sha for sha in shas if sha not in known]
    if missing_shas:
        fail(f"{DOC} cites commit SHA(s) not in git log --all: "
             + ", ".join(missing_shas))

    # 4. Required slice entries: target, commit, markers, and labels.
    expected_local = [s for s in REQUIRED_SLICES
                      if s[2] not in FAILED_SLICE_TARGETS]
    local_label_count = doc_text.count(LOCAL_LABEL)
    if local_label_count < len(expected_local):
        fail(f"{DOC} has too few `{LOCAL_LABEL}` labels: "
             f"{local_label_count} < {len(expected_local)}")
    unverified_count = doc_text.count(UNVERIFIED_LABEL)
    if unverified_count < len(REQUIRED_SLICES):
        fail(f"{DOC} has too few explicit `{UNVERIFIED_LABEL}...）` labels: "
             f"{unverified_count} < {len(REQUIRED_SLICES)}")
    slice_blocks = re.split(r"(?m)^### ", doc_text)[1:]
    for label, commit, target, markers in REQUIRED_SLICES:
        if commit not in doc_text:
            fail(f"{DOC} missing commit {commit} for slice: {label}")
        if f"make {target}" not in doc_text:
            fail(f"{DOC} missing command `make {target}` for slice: {label}")
        for marker in markers:
            if marker not in doc_text:
                fail(f"{DOC} missing raw marker {marker!r} for slice: {label}")
        blocks = [block for block in slice_blocks
                  if commit in block and f"make {target}" in block]
        if not blocks:
            fail(f"{DOC} missing per-slice evidence block for: {label}")
        failed = target in FAILED_SLICE_TARGETS
        status_label = (f"证据标记: {UNVERIFIED_LABEL}" if failed
                        else f"证据标记: {LOCAL_LABEL}")
        for block in blocks:
            for needed in (
                status_label,
                f"make {target}",
                "退出码:",
                UNVERIFIED_LABEL,
            ):
                if needed not in block:
                    fail(f"{DOC} slice block {label!r} missing {needed!r}")
            if failed:
                for marker in REQUIRED_FAILURE_MARKERS:
                    if marker not in block:
                        fail(f"{DOC} failed slice block {label!r} "
                             f"missing raw failure marker {marker!r}")
                if LOCAL_LABEL in block:
                    fail(f"{DOC} failed slice block {label!r} must not "
                         f"claim {LOCAL_LABEL!r}")

    # 5. Unverified checklist non-empty and explicit.
    checklist = parse_unverified_section(doc_text)
    if checklist is None:
        fail(f"{DOC} missing `## Unverified checklist` section")
    checklist_lines = [ln.strip() for ln in checklist.splitlines()
                       if ln.strip().startswith("- ")]
    if not checklist_lines:
        fail(f"{DOC} Unverified checklist is empty")
    for line in checklist_lines:
        if UNVERIFIED_LABEL not in line:
            fail(f"{DOC} unverified checklist item lacks explicit "
                 f"`{UNVERIFIED_LABEL}...）` wording: {line}")
    checklist_low = checklist.lower()
    for word in ("macos", "bsd", "kqueue", "windows", "iocp", "unverified"):
        if word not in checklist_low:
            fail(f"{DOC} unverified checklist missing platform/status term: "
                 f"{word}")
    if "PASS" in checklist:
        fail(f"{DOC} unverified checklist must not label an item PASS")

    # 6. No scratch/temporary directory paths in the evidence document.
    forbidden = ("/tmp/", "/var/tmp/", "scratch/", "scratch ", "tempfile")
    for marker in forbidden:
        if marker in low:
            fail(f"{DOC} contains forbidden scratch/temp path marker: {marker!r}")

    print("anio evidence refresh smoke ok")
    print(f"evidence summary: slices={len(REQUIRED_SLICES)} "
          f"failed_slices={len(FAILED_SLICE_TARGETS)} "
          f"local_measured_labels={local_label_count} "
          f"make_targets_checked={len(set(referenced))} "
          f"commits_checked={len(shas)} "
          f"unverified_items={len(checklist_lines)}")
    print(f"  doc={DOC.relative_to(REPO)} snapshot={SNAPSHOT[:12]} "
          f"baseline={REFRESH2_SNAPSHOT[:12]} "
          f"refresh3={REFRESH3_SNAPSHOT[:12]} "
          f"refresh4={REFRESH4_SNAPSHOT[:12]}")
    print("ANIO_EVIDENCE_REFRESH_OK")


if __name__ == "__main__":
    main()
