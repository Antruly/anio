#!/usr/bin/env python3
"""Specification smoke test for docs/LOOP_STATE.md.

This is a pure file/glob/string check: it does not start anlangc and does not
run any make target. It verifies that the loop state-block specification
exists with its required sections, has no temporary paths or broken relative
links, that the Makefile wires this check, and that the public docs point to
the specification.

Run from the repository root:
    python3 tests/anio_loop_state_spec_smoke.py
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOC = REPO / "docs" / "LOOP_STATE.md"
MAKEFILE = REPO / "Makefile"

REQUIRED_HEADINGS = [
    "## 现状与根因分析",
    "## loop 状态块字段布局与不透明句柄设计",
    "## 多 loop 句柄表与容量上限",
    "## timer wheel / 到期扫描与 epoll/io_uring 双后端一致性",
    "## pending op 与 completion 生命周期",
    "## dns-cache-test io_uring abort：已知现象、代码位置推测与修复方案",
    "## 迁移阶段拆分与回归门禁",
    "## 风险与非目标",
]

# Temporary/local-only path fragments that must never appear in the spec.
FORBIDDEN_FRAGMENTS = [
    "/" + "tmp",
    "~/.her" + "mes",
    "cache/" + "scratch",
]

REQUIRED_LOOP_TESTS = [
    "tests/anio_timer_smoke.py",
    "tests/anio_mem_smoke.py",
    "tests/anio_op_smoke.py",
    "tests/anio_op_tcp_smoke.py",
    "tests/anio_dns_cache_smoke.py",
    "tests/anio_uring_smoke.py",
    "tests/anio_uring_opt_smoke.py",
    "tests/anio_uring_file_fixed_smoke.py",
    "tests/anio_parity_fuzz_smoke.py",
    "tests/anio_signal_wakeup_smoke.py",
    "tests/anio_negative_matrix_smoke.py",
]

checks = 0


def fail(item):
    print(f"LOOP_STATE_SPEC_FAIL {item}")
    sys.exit(1)


def ok():
    global checks
    checks += 1


def read_text(path, item):
    if not path.is_file():
        fail(item)
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        fail(item)


def main():
    if not DOC.is_file():
        fail("docs/LOOP_STATE.md exists")
    doc = read_text(DOC, "docs/LOOP_STATE.md readable")
    ok()

    lines = set(line.strip() for line in doc.splitlines())
    for heading in REQUIRED_HEADINGS:
        if heading not in lines:
            fail(f"heading: {heading}")
        ok()

    for fragment in FORBIDDEN_FRAGMENTS:
        if fragment in doc:
            fail("no temporary paths in docs/LOOP_STATE.md")
        ok()

    # Relative markdown links must resolve inside the repository; external
    # links and in-document anchors are skipped.
    link_re = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
    for target in link_re.findall(doc):
        raw = target.strip()
        if raw.startswith(("http://", "https://", "mailto:", "#")):
            continue
        clean = raw.split("#", 1)[0]
        if not clean:
            continue
        if clean.startswith("/"):
            fail(f"relative link only: {raw}")
        resolved = (DOC.parent / clean).resolve()
        try:
            resolved.relative_to(REPO.resolve())
        except ValueError:
            fail(f"link escapes repository: {raw}")
        if not resolved.exists():
            fail(f"link target exists: {raw}")
        ok()

    # ffi/unsafe boundary statement must be present.
    low = doc.lower()
    if "ffi" not in low:
        fail("ffi boundary mentioned")
    ok()
    if "unsafe" not in low:
        fail("unsafe boundary mentioned")
    ok()

    # The DNS abort note must explicitly say it was not rerun in this slice.
    if "未重跑" not in doc or "E_CONTROL_FLOW [EVAL] at 96167:11" not in doc:
        fail("dns-cache abort known symptom recorded as not rerun")
    ok()

    # Makefile target, .PHONY registration and command.
    makefile = read_text(MAKEFILE, "Makefile readable")
    if not re.search(r"^loop-state-spec-test\s*:", makefile, re.MULTILINE):
        fail("Makefile target loop-state-spec-test")
    ok()
    phony_lines = [line for line in makefile.splitlines() if line.startswith(".PHONY:")]
    if not any("loop-state-spec-test" in line.split() for line in phony_lines):
        fail("loop-state-spec-test in .PHONY")
    ok()
    target_block = re.search(
        r"^loop-state-spec-test\s*:\s*\n((?:[ \t]+.*\n?)+)", makefile, re.MULTILINE
    )
    if not target_block or "python3 tests/anio_loop_state_spec_smoke.py" not in target_block.group(1):
        fail("loop-state-spec-test invokes python3 tests/anio_loop_state_spec_smoke.py")
    ok()

    # Documentation pointers.
    for rel in ("README.md", "docs/ROADMAP.md"):
        text = read_text(REPO / rel, f"{rel} readable")
        if "docs/LOOP_STATE.md" not in text and "LOOP_STATE.md" not in text:
            fail(f"{rel} points to LOOP_STATE.md")
        ok()
    for rel in ("docs/API.md", "docs/STABLE_API.md", "CHANGELOG.md"):
        text = read_text(REPO / rel, f"{rel} readable")
        if "LOOP_STATE.md" not in text:
            fail(f"{rel} points to LOOP_STATE.md")
        ok()

    # Existing loop-related test files exist (glob + per-file existence).
    smoke_files = {p.relative_to(REPO).as_posix() for p in REPO.glob("tests/anio_*_smoke.py")}
    for rel in REQUIRED_LOOP_TESTS:
        if rel not in smoke_files or not (REPO / rel).is_file():
            fail(f"loop test exists: {rel}")
        ok()

    # Specification references current engine anchors so drift is reviewable.
    for needle in ("src/anio.anl", "loop_encode", "valid_loop", "fire_due", "uring_req_alloc"):
        if needle not in doc:
            fail(f"spec references {needle}")
        ok()

    print(f"LOOP_STATE_SPEC_OK checks={checks}")


if __name__ == "__main__":
    main()
