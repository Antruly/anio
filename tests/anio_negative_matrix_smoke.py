#!/usr/bin/env python3
"""Negative-case and error-code matrix smoke test for the anio public API.

Runs a table-driven generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes and requires identical
line-by-line output. Every case asserts stable sentinel return values and
errno codes plus per-case invariants (fd count does not increase; pending ops,
pending timers and queued completions return to zero), and emits:

    NEG_CASE ok=<api>.<case> errno=<n>
    NEG_MATRIX_OK cases=<N>

Coverage:
  - loop: invalid, negative, forged and freed handles; invalid provider and
    ANIO_BACKEND selection; stopped-loop rejection;
  - timer: invalid loops, invalid/unknown/cancelled/fired ids, repeat cancel;
  - op model: unknown/negative/zero/cross-loop/freed ids, cancelled and
    completed terminals, bad deadlines, out-of-range aux;
  - fd registration: duplicate add (EEXIST), zero token/mask, negative and
    out-of-range/closed fd (EBADF), unknown/double remove (ENOENT);
  - io_uring: ENOSYS on epoll backend for submit/setup/register/busy-poll,
    EINVAL for invalid masks/features/backends, freed-loop EBADF, and
    ANIO_IO_URING_DISABLE=1 probe/loop fallback with epoll semantics;
  - signal watches: invalid signals (EINVAL), invalid/freed loops, non-signal
    ids and duplicate unregister;
  - DNS: invalid hostnames/qtypes, resolver bounds, invalid loop/resolver,
    negative timeout, invalid nameserver completion (EINVAL) and deadline
    timeout expiry (err_timeout = 110);
  - UDP/TCP: invalid addresses and ports (EINVAL), invalid fds (EBADF);
  - worker: invalid/freed/stopped loops, zero poll budget, shutdown cleanup.

The test also runs an AddressSanitizer/LeakSanitizer native pass when libasan
is available on the host.

Run from the repository root:
    python3 tests/anio_negative_matrix_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"
ANIO = REPO / "src" / "anio.anl"
ANIO_URING = REPO / "src" / "anio_uring.anl"
ANIO_WORKER = REPO / "src" / "anio_worker.anl"
ANIO_SIGNAL = REPO / "src" / "anio_signal.anl"
ANIO_DNS = REPO / "src" / "anio_dns.anl"
ANIO_UDP = REPO / "src" / "anio_udp.anl"
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if isinstance(extra, str):
        extra = extra.encode("utf-8")
    if extra:
        sys.stderr.buffer.write(extra)
        if not extra.endswith(b"\n"):
            print(file=sys.stderr)
    sys.exit(1)


def check_clean(stage, proc):
    if proc.returncode != 0:
        fail(f"{stage} failed rc={proc.returncode}", proc.stdout + proc.stderr)
    combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    low = combined.lower()
    if "warning" in low or "error" in low:
        fail(f"{stage} emitted diagnostics:\n{combined}")


def check_no_sanitizer(stage, proc):
    text = proc.stderr.decode("utf-8", "replace")
    for needle in ("AddressSanitizer", "LeakSanitizer",
                   "SUMMARY: AddressSanitizer", "runtime error:"):
        if needle in text:
            fail(f"{stage}: sanitizer report: {needle}", proc.stderr)


def normalize_interp(stdout):
    out = stdout
    if out.endswith(b"\n0\n"):
        out = out[:-2]
    elif out == b"0\n":
        out = b""
    return out


# ---------------------------------------------------------------------------
# Negative-case table. Each entry is (case_name, expected_errno, body).
# `expected_errno` is the stable error code asserted and printed for the case:
# 0 when validation returns a sentinel without touching errno, otherwise the
# POSIX errno / completion error code. `body` is an AnLang function body that
# receives `loop` (an explicit epoll loop) and returns the asserted i64 code.
# ---------------------------------------------------------------------------
CASE_SPECS = []


def case(name, errno, body):
    CASE_SPECS.append((name, errno, textwrap.dedent(body).strip("\n")))


# --- loop invalid / freed handles -----------------------------------------

case("loop.backend_invalid_zero", 0, """
    (call reset_errno)
    (let b0 (call loop_backend (const i64 0)))
    (let st0 (call loop_stopped (const i64 0)))
    (let e (call errno))
    (assert_eq_u32 b0 (const u32 0))
    (assert_false st0)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("loop.backend_negative", 0, """
    (call reset_errno)
    (let b1 (call loop_backend (const i64 -5)))
    (let b2 (call loop_backend (const i64 9223372036854775807)))
    (let e (call errno))
    (assert_eq_u32 b1 (const u32 0))
    (assert_eq_u32 b2 (const u32 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("loop.backend_forged", 0, """
    (let fake (bytes.new (const u64 256)))
    (assert_true (gt fake (const i64 0)))
    (assert_true (bytes.set_len fake (const u64 256)))
    (let tagged (cast wrap i64 (bor (cast wrap u64 fake)
                                    (shl (const u64 1) (const u64 48)))))
    (call reset_errno)
    (let b0 (call loop_backend fake))
    (let b1 (call loop_backend tagged))
    (let ts (call timer_start fake (const u64 1) (const u64 0)))
    (let ob (call op_begin fake (const u32 1) (const u64 1) (const i64 0)))
    (let po (call poll fake (const i64 0)))
    (call loop_free tagged)
    (let e (call errno))
    (assert_eq_u32 b0 (const u32 0))
    (assert_eq_u32 b1 (const u32 0))
    (assert_eq_i64 ts (const i64 0))
    (assert_eq_i64 ob (const i64 -1))
    (assert_eq_i64 po (const i64 0))
    (assert_true (bytes.is_live fake))
    (assert_eq_i64 e (const i64 0))
    (bytes.free fake)
    (return e)
""")

case("loop.freed_handles", 0, """
    (let lf (call loop_new_with_backend (const u32 1)))
    (assert_true (gt lf (const i64 0)))
    (call loop_free lf)
    (call reset_errno)
    (let b (call loop_backend lf))
    (let s0 (call loop_stopped lf))
    (let p (call poll lf (const i64 0)))
    (let ts (call timer_start lf (const u64 1) (const u64 0)))
    (let tst (call timer_stop lf (const i64 1)))
    (let tc (call timer_count lf))
    (let af (call add_fd lf (const i64 1) (call event_read) (const u64 1)))
    (let rf (call remove_fd lf (const i64 1)))
    (let ob (call op_begin lf (const u32 1) (const u64 1) (const i64 0)))
    (let of (call op_finish lf (const i64 1) (const i64 0) (const i64 0)))
    (let oc (call op_cancel lf (const i64 1)))
    (let os (call op_state lf (const i64 1)))
    (let ot (call op_token lf (const i64 1)))
    (let ok (call op_kind lf (const i64 1)))
    (let orr (call op_result lf (const i64 1)))
    (let oe (call op_error lf (const i64 1)))
    (let opc (call op_pending_count lf))
    (let cc (call completion_count lf))
    (let cl (call clear_completions lf))
    (let rc (call ready_count lf))
    (let fe (call loop_fallback_error lf))
    (let pr (call loop_provider_requested lf))
    (let lp (call loop_post lf (const u64 1) (call event_read)))
    (let lpc (call loop_post_cancel lf (const i64 1)))
    (let lps (call loop_post_stop lf))
    (let sd (call loop_shutdown lf))
    (assert_eq_u32 b (const u32 0))
    (assert_false s0)
    (assert_eq_i64 p (const i64 0))
    (assert_eq_i64 ts (const i64 0))
    (assert_false tst)
    (assert_eq_i64 tc (const i64 0))
    (assert_false af)
    (assert_false rf)
    (assert_eq_i64 ob (const i64 -1))
    (assert_false of)
    (assert_false oc)
    (assert_eq_u32 os (const u32 0))
    (assert_eq_u64 ot (const u64 0))
    (assert_eq_u32 ok (const u32 0))
    (assert_eq_i64 orr (const i64 0))
    (assert_eq_i64 oe (const i64 0))
    (assert_eq_u64 opc (const u64 0))
    (assert_eq_u64 cc (const u64 0))
    (assert_eq_u64 cl (const u64 0))
    (assert_eq_i64 rc (const i64 0))
    (assert_eq_i64 fe (const i64 0))
    (assert_eq_u32 pr (const u32 0))
    (assert_false lp)
    (assert_false lpc)
    (assert_false lps)
    (assert_eq_u64 sd (const u64 0))
    (call loop_wake lf)
    (call loop_stop lf)
    (call loop_free lf)
    (let e (call errno))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("loop.new_with_backend_invalid", 22, """
    (call reset_errno)
    (let bad (call loop_new_with_backend (const u32 99)))
    (let e (call errno))
    (assert_eq_i64 bad (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("loop.new_env_invalid", 22, """
    (let s (call env_set "ANIO_BACKEND" "bogus"))
    (assert_true s)
    (call reset_errno)
    (let bad (call loop_new))
    (let e (call errno))
    (let u (call env_unset "ANIO_BACKEND"))
    (assert_true u)
    (assert_eq_i64 bad (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("loop.stopped_rejects", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (call loop_stop l)
    (assert_true (call loop_stopped l))
    (call reset_errno)
    (let ts (call timer_start l (const u64 5) (const u64 0)))
    (let tst (call timer_stop l (const i64 1)))
    (let ob (call op_begin l (const u32 1) (const u64 1) (const i64 0)))
    (let lp (call loop_post l (const u64 1) (call event_read)))
    (let lpc (call loop_post_cancel l (const i64 1)))
    (let lps (call loop_post_stop l))
    (let p (call poll l (const i64 0)))
    (let sd (call loop_shutdown l))
    (let e (call errno))
    (assert_eq_i64 ts (const i64 0))
    (assert_false tst)
    (assert_eq_i64 ob (const i64 -1))
    (assert_false lp)
    (assert_false lpc)
    (assert_false lps)
    (assert_eq_i64 p (const i64 0))
    (assert_eq_u64 sd (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (call loop_free l)
    (return e)
""")

# --- timer invalid params and cancelled/fired operations ------------------

case("timer.start_invalid_loop", 0, """
    (call reset_errno)
    (let t0 (call timer_start (const i64 0) (const u64 1) (const u64 0)))
    (let t1 (call timer_start (const i64 -5) (const u64 1) (const u64 0)))
    (let s0 (call timer_stop (const i64 0) (const i64 1)))
    (let c0 (call timer_count (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 t0 (const i64 0))
    (assert_eq_i64 t1 (const i64 0))
    (assert_false s0)
    (assert_eq_i64 c0 (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("timer.stop_invalid_ids", 0, """
    (call reset_errno)
    (let s0 (call timer_stop loop (const i64 0)))
    (let s1 (call timer_stop loop (const i64 -1)))
    (let s2 (call timer_stop loop (const i64 999999)))
    (let e (call errno))
    (assert_false s0)
    (assert_false s1)
    (assert_false s2)
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("timer.start_stopped_loop", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (call loop_stop l)
    (call reset_errno)
    (let tid (call timer_start l (const u64 1) (const u64 0)))
    (let e (call errno))
    (assert_eq_i64 tid (const i64 0))
    (assert_eq_i64 (call timer_count l) (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (call loop_free l)
    (return e)
""")

case("timer.cancel_then_stop", 0, """
    (call reset_errno)
    (let tid (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_true (call timer_stop loop tid))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (call reset_errno)
    (let again (call timer_stop loop tid))
    (let e (call errno))
    (assert_false again)
    (assert_eq_i64 e (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (return e)
""")

case("timer.fire_then_stop", 0, """
    (call reset_errno)
    (let tid (call timer_start loop (const u64 0) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let fired (call poll loop (const i64 20)))
    (assert_true (ge fired (const i64 1)))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (call reset_errno)
    (let again (call timer_stop loop tid))
    (let e (call errno))
    (assert_false again)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("timer.repeat_stop", 0, """
    (call reset_errno)
    (let tid (call timer_start loop (const u64 0) (const u64 10)))
    (assert_true (gt tid (const i64 0)))
    (let fired (call poll loop (const i64 20)))
    (assert_true (ge fired (const i64 1)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_true (call timer_stop loop tid))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (call reset_errno)
    (let again (call timer_stop loop tid))
    (let e (call errno))
    (assert_false again)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

# --- op model unknown / cancelled / terminal ids ---------------------------

case("op.unknown_id", 0, """
    (call reset_errno)
    (let st (call op_state loop (const i64 999999)))
    (let tk (call op_token loop (const i64 999999)))
    (let kd (call op_kind loop (const i64 999999)))
    (let rs (call op_result loop (const i64 999999)))
    (let er (call op_error loop (const i64 999999)))
    (let ax (call op_aux loop (const i64 999999) (const u64 0)))
    (let fi (call op_finish loop (const i64 999999) (const i64 0) (const i64 0)))
    (let ca (call op_cancel loop (const i64 999999)))
    (let e (call errno))
    (assert_eq_u32 st (const u32 0))
    (assert_eq_u64 tk (const u64 0))
    (assert_eq_u32 kd (const u32 0))
    (assert_eq_i64 rs (const i64 0))
    (assert_eq_i64 er (const i64 0))
    (assert_eq_u64 ax (const u64 0))
    (assert_false fi)
    (assert_false ca)
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("op.negative_zero_id", 0, """
    (call reset_errno)
    (let s1 (call op_state loop (const i64 -7)))
    (let s2 (call op_state loop (const i64 0)))
    (let f1 (call op_finish loop (const i64 -7) (const i64 0) (const i64 0)))
    (let f2 (call op_finish loop (const i64 0) (const i64 0) (const i64 0)))
    (let c1 (call op_cancel loop (const i64 0)))
    (let c2 (call op_cancel loop (const i64 -1)))
    (let e (call errno))
    (assert_eq_u32 s1 (const u32 0))
    (assert_eq_u32 s2 (const u32 0))
    (assert_false f1)
    (assert_false f2)
    (assert_false c1)
    (assert_false c2)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("op.cancelled_terminal", 0, """
    (call reset_errno)
    (let oid (call op_begin loop (const u32 3) (const u64 55) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_true (call op_cancel loop oid))
    (let s1 (call op_state loop oid))
    (let p1 (call op_pending_count loop))
    (let c1 (call completion_count loop))
    (let fi (call op_finish loop oid (const i64 1) (const i64 0)))
    (let ca (call op_cancel loop oid))
    (let s2 (call op_state loop oid))
    (let c2 (call completion_count loop))
    (let e (call errno))
    (assert_eq_u32 s1 (const u32 3))
    (assert_eq_u64 p1 (const u64 0))
    (assert_eq_u64 c1 (const u64 0))
    (assert_false fi)
    (assert_false ca)
    (assert_eq_u32 s2 (const u32 3))
    (assert_eq_u64 c2 (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("op.completed_terminal", 0, """
    (call reset_errno)
    (let oid (call op_begin loop (const u32 7) (const u64 123) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_true (call op_finish loop oid (const i64 42) (const i64 7)))
    (let st (call op_state loop oid))
    (let rs (call op_result loop oid))
    (let er (call op_error loop oid))
    (let pc (call op_pending_count loop))
    (let cc (call completion_count loop))
    (let co (call completion_op loop (const u64 0)))
    (let ct (call completion_token loop (const u64 0)))
    (let ck (call completion_kind loop (const u64 0)))
    (let cr (call completion_result loop (const u64 0)))
    (let ce (call completion_error loop (const u64 0)))
    (let fi (call op_finish loop oid (const i64 1) (const i64 0)))
    (let ca (call op_cancel loop oid))
    (let st2 (call op_state loop oid))
    (let e (call errno))
    (assert_eq_u32 st (const u32 2))
    (assert_eq_i64 rs (const i64 42))
    (assert_eq_i64 er (const i64 7))
    (assert_eq_u64 pc (const u64 0))
    (assert_eq_u64 cc (const u64 1))
    (assert_eq_i64 co oid)
    (assert_eq_u64 ct (const u64 123))
    (assert_eq_u32 ck (const u32 7))
    (assert_eq_i64 cr (const i64 42))
    (assert_eq_i64 ce (const i64 7))
    (assert_false fi)
    (assert_false ca)
    (assert_eq_u32 st2 (const u32 2))
    (assert_eq_i64 e (const i64 0))
    (let cleared (call clear_completions loop))
    (assert_eq_u64 cleared (const u64 1))
    (return e)
""")

case("op.bad_deadline_negative", 0, """
    (call reset_errno)
    (let oid (call op_begin loop (const u32 1) (const u64 1) (const i64 -1)))
    (let e (call errno))
    (assert_eq_i64 oid (const i64 -1))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("op.bad_deadline_overflow", 0, """
    (call reset_errno)
    (let oid (call op_begin loop (const u32 1) (const u64 1)
                         (const i64 9223372036854775807)))
    (let e (call errno))
    (assert_eq_i64 oid (const i64 -1))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("op.cross_loop", 0, """
    (let l2 (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l2 (const i64 0)))
    (call reset_errno)
    (let oid (call op_begin l2 (const u32 2) (const u64 77) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (let st (call op_state loop oid))
    (let tk (call op_token loop oid))
    (let fi (call op_finish loop oid (const i64 1) (const i64 0)))
    (let ca (call op_cancel loop oid))
    (let p1 (call op_pending_count loop))
    (let s2 (call op_state l2 oid))
    (let p2 (call op_pending_count l2))
    (let ca2 (call op_cancel l2 oid))
    (let p3 (call op_pending_count l2))
    (let e (call errno))
    (assert_eq_u32 st (const u32 0))
    (assert_eq_u64 tk (const u64 0))
    (assert_false fi)
    (assert_false ca)
    (assert_eq_u64 p1 (const u64 0))
    (assert_eq_u32 s2 (const u32 1))
    (assert_eq_u64 p2 (const u64 1))
    (assert_true ca2)
    (assert_eq_u64 p3 (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (call loop_free l2)
    (return e)
""")

case("op.aux_out_of_range", 0, """
    (call reset_errno)
    (let oid (call op_begin loop (const u32 5) (const u64 9) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (let a4 (call op_aux loop oid (const u64 4)))
    (let am (call op_aux loop oid (const u64 18446744073709551615)))
    (let ca (call op_cancel loop oid))
    (let e (call errno))
    (assert_eq_u64 a4 (const u64 0))
    (assert_eq_u64 am (const u64 0))
    (assert_true ca)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("op.freed_owner", 0, """
    (let l3 (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l3 (const i64 0)))
    (let oid (call op_begin l3 (const u32 2) (const u64 33) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (call loop_free l3)
    (call reset_errno)
    (let st (call op_state l3 oid))
    (let tk (call op_token l3 oid))
    (let kd (call op_kind l3 oid))
    (let rs (call op_result l3 oid))
    (let er (call op_error l3 oid))
    (let fi (call op_finish l3 oid (const i64 1) (const i64 0)))
    (let ca (call op_cancel l3 oid))
    (let nb (call op_begin l3 (const u32 1) (const u64 1) (const i64 0)))
    (let pc (call op_pending_count l3))
    (let cc (call completion_count l3))
    (let cl (call clear_completions l3))
    (let e (call errno))
    (assert_eq_u32 st (const u32 0))
    (assert_eq_u64 tk (const u64 0))
    (assert_eq_u32 kd (const u32 0))
    (assert_eq_i64 rs (const i64 0))
    (assert_eq_i64 er (const i64 0))
    (assert_false fi)
    (assert_false ca)
    (assert_eq_i64 nb (const i64 -1))
    (assert_eq_u64 pc (const u64 0))
    (assert_eq_u64 cc (const u64 0))
    (assert_eq_u64 cl (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

# --- fd registration / unregistration / out-of-range ----------------------

case("fd.add_duplicate", 17, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (gt wfd (const i64 0)))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 1)))
    (let before (call count_fds))
    (call reset_errno)
    (let dup (call add_fd loop rfd (call event_read) (const u64 2)))
    (let e (call errno))
    (let after (call count_fds))
    (assert_false dup)
    (assert_eq_i64 e (call eexist))
    (assert_eq_u64 after before)
    (assert_true (call remove_fd loop rfd))
    (call close_fds rfd wfd)
    (return e)
""")

case("fd.add_negative", 0, """
    (call reset_errno)
    (let ok (call add_fd loop (const i64 -1) (call event_read) (const u64 1)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("fd.add_out_of_range", 9, """
    (call reset_errno)
    (let ok (call add_fd loop (const i64 2147483647) (call event_read)
                          (const u64 1)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

case("fd.add_closed", 9, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (gt wfd (const i64 0)))
    (let closed (call fd_close rfd))
    (assert_true closed)
    (call reset_errno)
    (let ok (call add_fd loop rfd (call event_read) (const u64 1)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call ebadf))
    (call close_fds (const i64 -1) wfd)
    (return e)
""")

case("fd.add_zero_token", 0, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let ok (call add_fd loop rfd (call event_read) (const u64 0)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (const i64 0))
    (call close_fds rfd wfd)
    (return e)
""")

case("fd.add_zero_mask", 0, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let ok (call add_fd loop rfd (const u32 0) (const u64 1)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (const i64 0))
    (call close_fds rfd wfd)
    (return e)
""")

case("fd.invalid_loop", 0, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let a (call add_fd (const i64 0) rfd (call event_read) (const u64 5)))
    (let r (call remove_fd (const i64 0) rfd))
    (let a2 (call add_fd (const i64 -3) rfd (call event_read) (const u64 5)))
    (let r2 (call remove_fd (const i64 -3) rfd))
    (let e (call errno))
    (assert_false a)
    (assert_false r)
    (assert_false a2)
    (assert_false r2)
    (assert_eq_i64 e (const i64 0))
    (call close_fds rfd wfd)
    (return e)
""")

case("fd.remove_unknown", 2, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let ok (call remove_fd loop rfd))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call enoent))
    (call close_fds rfd wfd)
    (return e)
""")

case("fd.remove_twice", 2, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 1)))
    (assert_true (call remove_fd loop rfd))
    (call reset_errno)
    (let again (call remove_fd loop rfd))
    (let e (call errno))
    (assert_false again)
    (assert_eq_i64 e (call enoent))
    (call close_fds rfd wfd)
    (return e)
""")

case("fd.remove_negative", 0, """
    (call reset_errno)
    (let ok (call remove_fd loop (const i64 -1)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

# --- io_uring on epoll backend (ENOSYS/EINVAL) and env fallback ------------

case("uring.epoll_submit_read_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (let buf (bytes.new (const u64 8)))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (gt buf (const i64 0)))
    (assert_true (bytes.set_len buf (const u64 8)))
    (call reset_errno)
    (let op (call submit_read loop rfd buf (const u64 8) (const u64 0)
                             (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (bytes.free buf)
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_submit_write_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (let buf (bytes.new (const u64 8)))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (gt buf (const i64 0)))
    (assert_true (bytes.set_len buf (const u64 8)))
    (call reset_errno)
    (let op (call submit_write loop rfd buf (const u64 8) (const u64 0)
                              (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (bytes.free buf)
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_submit_poll_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let op (call submit_poll loop rfd (const u32 1) (const u64 1)
                             (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_submit_close_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let op (call submit_close loop rfd (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (let still_open (call fd_get_cloexec rfd))
    (assert_true (ge still_open (const i64 0)))
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_submit_timeout_enosys", 38, """
    (call reset_errno)
    (let op (call submit_timeout loop (const u64 10) (const u64 1)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (return e)
""")

case("uring.epoll_submit_nop_enosys", 38, """
    (call reset_errno)
    (let op (call submit_nop loop (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (return e)
""")

case("uring.epoll_setup_buf_ring_enosys", 38, """
    (call reset_errno)
    (let ok (call uring_setup_buf_ring loop (const u32 0) (const u32 1)
                                     (const u64 16)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call enosys))
    (return e)
""")

case("uring.epoll_accept_multi_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let op (call submit_accept_multi loop rfd (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_recv_multi_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let op (call submit_recv_multi loop rfd (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call enosys))
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_register_file_enosys", 38, """
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (call reset_errno)
    (let ok (call uring_register_file loop (const u32 0) rfd))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call enosys))
    (call close_fds rfd wfd)
    (return e)
""")

case("uring.epoll_register_buffers_enosys", 38, """
    (call reset_errno)
    (let ok (call uring_register_buffers loop (const u32 1) (const u64 16)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call enosys))
    (return e)
""")

case("uring.epoll_busy_poll_enosys", 38, """
    (call reset_errno)
    (let ok (call uring_set_busy_poll loop (const i64 100)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call enosys))
    (assert_eq_u32 (call uring_busy_poll_window loop) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested loop) (const u32 0))
    (assert_eq_u64 (call uring_busy_poll_spins loop) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_hits loop) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_misses loop) (const u64 0))
    (return e)
""")

case("uring.facade_busy_poll_enosys", 38, """
    (call reset_errno)
    (let ok (call facade_set_busy_poll loop (const i64 100)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call enosys))
    (return e)
""")

case("uring.backend_invalid_einval", 22, """
    (call reset_errno)
    (let l (call facade_loop_new_with_backend (const u32 9)))
    (let e (call errno))
    (assert_eq_i64 l (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("uring.opts_invalid_mask_einval", 22, """
    (call reset_errno)
    (let l (call loop_new_uring_opts (const u32 256) (const u32 8)))
    (let e (call errno))
    (assert_eq_i64 l (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("uring.capability_invalid_feature_einval", 22, """
    (call reset_errno)
    (let ret (call io_uring_opt_capability_error (const u32 0)))
    (let e (call errno))
    (assert_eq_i64 ret (call einval))
    (assert_eq_i64 e (const i64 0))
    (return ret)
""")

case("uring.capability_multi_feature_einval", 22, """
    (call reset_errno)
    (let ret (call io_uring_opt_capability_error (const u32 3)))
    (let e (call errno))
    (assert_eq_i64 ret (call einval))
    (assert_eq_i64 e (const i64 0))
    (return ret)
""")

case("uring.env_disable_fallback", 38, """
    (let s (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (assert_true s)
    (call reset_errno)
    (let pr (call io_uring_probe_raw))
    (let pf (call io_uring_probe))
    (let lf (call loop_new_uring_opts (const u32 3) (const u32 8)))
    (let u (call env_unset "ANIO_IO_URING_DISABLE"))
    (assert_true u)
    (assert_eq_i64 pr (call enosys))
    (assert_eq_i64 pf (call enosys))
    (assert_true (gt lf (const i64 0)))
    (assert_eq_u32 (call loop_backend lf) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lf) (const u32 3))
    (let fe (call loop_fallback_error lf))
    (assert_eq_i64 fe (call enosys))
    (assert_eq_u32 (call loop_fallback_reason lf) (const u32 1))
    (let tid (call timer_start lf (const u64 0) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let fired (call poll lf (const i64 20)))
    (assert_true (ge fired (const i64 1)))
    (assert_eq_i64 (call timer_count lf) (const i64 0))
    (call reset_errno)
    (let op (call submit_read lf (const i64 -1) (const i64 0)
                              (const u64 0) (const u64 0)
                              (const u64 1) (const i64 0)))
    (let sube (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 sube (call enosys))
    (call loop_free lf)
    (return fe)
""")

case("uring.freed_setter_ebadf", 9, """
    (let lf (call loop_new_with_backend (const u32 1)))
    (assert_true (gt lf (const i64 0)))
    (call loop_free lf)
    (call reset_errno)
    (let ok (call uring_set_busy_poll lf (const i64 10)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call ebadf))
    (assert_eq_u32 (call uring_busy_poll_window lf) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested lf) (const u32 0))
    (return e)
""")

case("uring.freed_submit_ebadf", 9, """
    (let lf (call loop_new_with_backend (const u32 1)))
    (assert_true (gt lf (const i64 0)))
    (call loop_free lf)
    (call reset_errno)
    (let op (call submit_read lf (const i64 -1) (const i64 0)
                              (const u64 0) (const u64 0)
                              (const u64 1) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

# --- signal watches: invalid signal and duplicate unregister ---------------

case("signal.invalid_zero", 22, """
    (call reset_errno)
    (let w (call signal_start loop (const i64 0) (const u64 10) (const u64 0)))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_eq_i64 e (call einval))
    (assert_eq_u64 (call signal_count loop) (const u64 0))
    (return e)
""")

case("signal.invalid_negative", 22, """
    (call reset_errno)
    (let w (call signal_start loop (const i64 -1) (const u64 10) (const u64 0)))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("signal.invalid_high", 22, """
    (call reset_errno)
    (let w (call signal_start loop (const i64 65) (const u64 10) (const u64 0)))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("signal.invalid_kill", 22, """
    (call reset_errno)
    (let w (call signal_start loop (const i64 9) (const u64 10) (const u64 0)))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("signal.invalid_stop", 22, """
    (call reset_errno)
    (let w (call signal_start loop (const i64 19) (const u64 10) (const u64 0)))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("signal.invalid_loop", 0, """
    (call reset_errno)
    (let w (call signal_start (const i64 0) (const i64 10) (const u64 10)
                              (const u64 0)))
    (let s (call signal_stop (const i64 0) (const i64 1)))
    (let c (call signal_count (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_false s)
    (assert_eq_u64 c (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("signal.freed_loop", 0, """
    (let lf (call loop_new_with_backend (const u32 1)))
    (assert_true (gt lf (const i64 0)))
    (call loop_free lf)
    (call reset_errno)
    (let w (call signal_start lf (const i64 10) (const u64 10) (const u64 0)))
    (let s (call signal_stop lf (const i64 1)))
    (let c (call signal_count lf))
    (let e (call errno))
    (assert_eq_i64 w (const i64 0))
    (assert_false s)
    (assert_eq_u64 c (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("signal.stop_non_signal_id", 0, """
    (call reset_errno)
    (let oid (call op_begin loop (const u32 77) (const u64 12) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (let s (call signal_stop loop oid))
    (let ca (call op_cancel loop oid))
    (let e (call errno))
    (assert_false s)
    (assert_true ca)
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("signal.duplicate_unregister", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (call reset_errno)
    (let w1 (call signal_start l (const i64 10) (const u64 101) (const u64 1)))
    (let w2 (call signal_start l (const i64 10) (const u64 102) (const u64 2)))
    (assert_true (gt w1 (const i64 0)))
    (assert_true (gt w2 (const i64 0)))
    (assert_true (ne w1 w2))
    (assert_eq_u64 (call signal_count l) (const u64 2))
    (assert_eq_u32 (call op_state l w1) (const u32 1))
    (assert_eq_u32 (call op_state l w2) (const u32 1))
    (assert_true (call signal_stop l w1))
    (assert_eq_u64 (call signal_count l) (const u64 1))
    (call reset_errno)
    (let d1 (call signal_stop l w1))
    (let e (call errno))
    (assert_false d1)
    (assert_eq_i64 e (const i64 0))
    (assert_true (call signal_stop l w2))
    (assert_eq_u64 (call signal_count l) (const u64 0))
    (let d2 (call signal_stop l w2))
    (let e2 (call errno))
    (assert_false d2)
    (assert_eq_i64 e2 (const i64 0))
    (assert_eq_u32 (call op_state l w1) (const u32 3))
    (assert_eq_u32 (call op_state l w2) (const u32 3))
    (assert_eq_u64 (call op_pending_count l) (const u64 0))
    (assert_eq_i64 (call timer_count l) (const i64 0))
    (assert_eq_u64 (call completion_count l) (const u64 0))
    (call loop_free l)
    (return e)
""")

# --- DNS invalid hostname / resolver bounds / timeout ----------------------

case("dns.build_query_empty_host", 0, """
    (call reset_errno)
    (let q (call build_query (const u16 1) "" (call qtype_a)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.build_query_dot", 0, """
    (call reset_errno)
    (let q (call build_query (const u16 1) "." (call qtype_a)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.build_query_double_dot", 0, """
    (call reset_errno)
    (let q (call build_query (const u16 1) "a..b" (call qtype_a)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.build_query_bad_byte", 0, """
    (call reset_errno)
    (let q (call build_query (const u16 1) "bad host" (call qtype_a)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.build_query_label_too_long", 0, """
    (call reset_errno)
    (let q (call build_query (const u16 1)
             "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
             (call qtype_a)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.build_query_host_too_long", 0, """
    (call reset_errno)
    (let long (call repeat "a." (const u64 130)))
    (let q (call build_query (const u16 1) long (call qtype_a)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.build_query_bad_qtype", 0, """
    (call reset_errno)
    (let q (call build_query (const u16 1) "example.com" (const u16 99)))
    (let e (call errno))
    (assert_eq_u64 (str.len q) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.resolver_invalid_ip", 0, """
    (call reset_errno)
    (let r1 (call resolver_new "" (const u32 53)))
    (let r2 (call resolver_new "999.1.1.1" (const u32 53)))
    (let r3 (call resolver_new "1.2.3" (const u32 53)))
    (let e (call errno))
    (assert_eq_i64 r1 (const i64 0))
    (assert_eq_i64 r2 (const i64 0))
    (assert_eq_i64 r3 (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.resolver_invalid_port", 0, """
    (call reset_errno)
    (let r (call resolver_new "127.0.0.1" (const u32 70000)))
    (let e (call errno))
    (assert_eq_i64 r (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.resolver_attempts_bounds", 0, """
    (let r (call resolver_new "127.0.0.1" (const u32 53)))
    (assert_true (gt r (const i64 0)))
    (call reset_errno)
    (let a0 (call resolver_set_attempts r (const u64 0)))
    (let a9 (call resolver_set_attempts r (const u64 9)))
    (let a8 (call resolver_set_attempts r (const u64 8)))
    (let e (call errno))
    (assert_false a0)
    (assert_false a9)
    (assert_true a8)
    (assert_eq_i64 e (const i64 0))
    (call resolver_free r)
    (return e)
""")

case("dns.resolver_timeout_bounds", 0, """
    (let r (call resolver_new "127.0.0.1" (const u32 53)))
    (assert_true (gt r (const i64 0)))
    (call reset_errno)
    (let tneg (call resolver_set_timeout_ms r (const i64 -1)))
    (let tbig (call resolver_set_timeout_ms r (const i64 600001)))
    (let tok (call resolver_set_timeout_ms r (const i64 600000)))
    (let e (call errno))
    (assert_false tneg)
    (assert_false tbig)
    (assert_true tok)
    (assert_eq_i64 e (const i64 0))
    (call resolver_free r)
    (return e)
""")

case("dns.resolver_add_invalid_dup", 0, """
    (let r (call resolver_new "127.0.0.1" (const u32 53)))
    (assert_true (gt r (const i64 0)))
    (call reset_errno)
    (let bad (call resolver_add_nameserver r "999.1.1.1" (const u32 53)))
    (let dup (call resolver_add_nameserver r "127.0.0.1" (const u32 53)))
    (let good (call resolver_add_nameserver r "127.0.0.1" (const u32 54)))
    (let e (call errno))
    (assert_false bad)
    (assert_false dup)
    (assert_true good)
    (assert_eq_i64 e (const i64 0))
    (call resolver_free r)
    (return e)
""")

case("dns.submit_invalid_host", 0, """
    (let before (call count_fds))
    (call reset_errno)
    (let op (call submit_query loop "127.0.0.1" (const u32 53) ""
                             (call qtype_a) (const u64 700) (const i64 100)))
    (let e (call errno))
    (let after (call count_fds))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 after before)
    (return e)
""")

case("dns.submit_negative_timeout", 0, """
    (call reset_errno)
    (let op (call submit_query loop "127.0.0.1" (const u32 53) "a.test"
                             (call qtype_a) (const u64 701) (const i64 -1)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (return e)
""")

case("dns.submit_invalid_loop", 0, """
    (call reset_errno)
    (let op (call submit_query (const i64 0) "127.0.0.1" (const u32 53)
                             "a.test" (call qtype_a) (const u64 702)
                             (const i64 100)))
    (let e (call errno))
    (assert_eq_i64 op (const i64 -1))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("dns.submit_with_invalid_resolver", 0, """
    (let r (call resolver_new "127.0.0.1" (const u32 53)))
    (assert_true (gt r (const i64 0)))
    (call reset_errno)
    (let o1 (call submit_query_with loop (const i64 0) "a.test"
                                   (call qtype_a) (const u64 703)
                                   (const i64 100)))
    (let o2 (call submit_query_with_index loop r (const u64 5) "a.test"
                                         (call qtype_a) (const u64 704)
                                         (const i64 100)))
    (let o3 (call submit_query_with_index loop (const i64 0) (const u64 0)
                                         "a.test" (call qtype_a)
                                         (const u64 705) (const i64 100)))
    (let e (call errno))
    (assert_eq_i64 o1 (const i64 -1))
    (assert_eq_i64 o2 (const i64 -1))
    (assert_eq_i64 o3 (const i64 -1))
    (assert_eq_i64 e (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call resolver_free r)
    (return e)
""")

case("dns.bad_nameserver_completion", 22, """
    (call reset_errno)
    (let op (call submit_query loop "999.1.1.1" (const u32 53) "a.test"
                             (call qtype_a) (const u64 706) (const i64 100)))
    (assert_true (gt op (const i64 0)))
    (let done (call wait_op loop op))
    (assert_true done)
    (assert_eq_u32 (call op_state loop op) (const u32 2))
    (assert_eq_i64 (call op_result loop op) (const i64 -1))
    (let oe (call op_error loop op))
    (assert_eq_i64 oe (call einval))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (let cleared (call clear_completions loop))
    (assert_eq_u64 cleared (const u64 1))
    (return oe)
""")

case("dns.timeout_expiry", 110, """
    (let usock (call u_listen "127.0.0.1" (const u32 0)))
    (assert_true (gt usock (const i64 0)))
    (let porti (call u_lport usock))
    (assert_true (gt porti (const i64 0)))
    (call reset_errno)
    (let op (call submit_query loop "127.0.0.1" (cast wrap u32 porti)
                             "slow.test" (call qtype_a) (const u64 707)
                             (const i64 25)))
    (assert_true (gt op (const i64 0)))
    (let done (call wait_op loop op))
    (assert_true done)
    (assert_eq_u32 (call op_state loop op) (const u32 2))
    (assert_eq_i64 (call op_result loop op) (const i64 0))
    (let oe (call op_error loop op))
    (assert_eq_i64 oe (call err_timeout))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0))
                         (call err_timeout))
    (let cleared (call clear_completions loop))
    (assert_eq_u64 cleared (const u64 1))
    (call u_close usock)
    (return oe)
""")

# --- UDP invalid address / port / fd ---------------------------------------

case("udp.listen_bad_address", 22, """
    (call reset_errno)
    (let fd (call u_listen "not-an-ip" (const u32 0)))
    (let e (call errno))
    (assert_eq_i64 fd (const i64 -1))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("udp.listen_bad_port", 22, """
    (call reset_errno)
    (let fd (call u_listen "127.0.0.1" (const u32 70000)))
    (let e (call errno))
    (assert_eq_i64 fd (const i64 -1))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("udp.bind_bad_address", 22, """
    (let s (call u_socket))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (let ok (call u_bind s "not-an-ip" (const u32 0)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call einval))
    (call u_close s)
    (return e)
""")

case("udp.bind_bad_port", 22, """
    (let s (call u_socket))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (let ok (call u_bind s "127.0.0.1" (const u32 70000)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call einval))
    (call u_close s)
    (return e)
""")

case("udp.connect_bad_address", 22, """
    (let s (call u_socket))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (let ok (call u_connect s "bad" (const u32 0)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call einval))
    (call u_close s)
    (return e)
""")

case("udp.connect_bad_port", 22, """
    (let s (call u_socket))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (let ok (call u_connect s "127.0.0.1" (const u32 70000)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call einval))
    (call u_close s)
    (return e)
""")

case("udp.local_port_invalid_fd", 9, """
    (call reset_errno)
    (let p (call u_lport (const i64 -1)))
    (let e (call errno))
    (assert_eq_i64 p (const i64 -1))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

case("udp.send_invalid_fd", 9, """
    (call reset_errno)
    (let n (call u_send (const i64 -1) "x"))
    (let e (call errno))
    (assert_eq_i64 n (const i64 -1))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

# --- TCP invalid address / port / fd ---------------------------------------

case("tcp.listen_bad_address", 22, """
    (call reset_errno)
    (let fd (call t_listen "not-an-ip" (const u32 0) (const u32 8)))
    (let e (call errno))
    (assert_eq_i64 fd (const i64 -1))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("tcp.listen_bad_port", 22, """
    (call reset_errno)
    (let fd (call t_listen "127.0.0.1" (const u32 70000) (const u32 8)))
    (let e (call errno))
    (assert_eq_i64 fd (const i64 -1))
    (assert_eq_i64 e (call einval))
    (return e)
""")

case("tcp.connect_bad_address", 22, """
    (let s (call t_socket))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (let ok (call t_connect s "bad" (const u32 0)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call einval))
    (call t_close s)
    (return e)
""")

case("tcp.connect_bad_port", 22, """
    (let s (call t_socket))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (let ok (call t_connect s "127.0.0.1" (const u32 70000)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call einval))
    (call t_close s)
    (return e)
""")

case("tcp.local_port_invalid_fd", 9, """
    (call reset_errno)
    (let p (call t_lport (const i64 -1)))
    (let e (call errno))
    (assert_eq_i64 p (const i64 -1))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

case("tcp.accept_invalid_fd", 9, """
    (call reset_errno)
    (let fd (call t_accept (const i64 -1)))
    (let e (call errno))
    (assert_eq_i64 fd (const i64 -1))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

case("tcp.send_invalid_fd", 9, """
    (call reset_errno)
    (let n (call t_send (const i64 -1) "x"))
    (let e (call errno))
    (assert_eq_i64 n (const i64 -1))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

case("tcp.recv_invalid_fd", 9, """
    (call reset_errno)
    (let s (call t_recv (const i64 -1) (const u64 8)))
    (let e (call errno))
    (assert_eq_u64 (str.len s) (const u64 0))
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

case("tcp.shutdown_write_invalid_fd", 9, """
    (call reset_errno)
    (let ok (call t_shut (const i64 -1)))
    (let e (call errno))
    (assert_false ok)
    (assert_eq_i64 e (call ebadf))
    (return e)
""")

# --- worker invalid parameters / loop handles ------------------------------

case("worker.run_invalid_loop", 0, """
    (call reset_errno)
    (let r0 (call w_run (const i64 0) (const i64 5)))
    (let r1 (call w_run (const i64 -7) (const i64 5)))
    (let e (call errno))
    (assert_eq_i64 r0 (const i64 -1))
    (assert_eq_i64 r1 (const i64 -1))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("worker.poll_invalid_loop", 0, """
    (call reset_errno)
    (let p0 (call w_poll (const i64 12345) (const u64 2) (const i64 0)))
    (let p1 (call w_poll (const i64 0) (const u64 2) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 p0 (const i64 -1))
    (assert_eq_i64 p1 (const i64 -1))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("worker.poll_zero_budget", 0, """
    (call reset_errno)
    (let p (call w_poll loop (const u64 0) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 p (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("worker.shutdown_invalid", 0, """
    (call reset_errno)
    (let s0 (call w_shutdown (const i64 0)))
    (let s1 (call w_shutdown (const i64 -7)))
    (let e (call errno))
    (assert_eq_u64 s0 (const u64 0))
    (assert_eq_u64 s1 (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("worker.run_stopped_loop", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (call loop_stop l)
    (call reset_errno)
    (let r (call w_run l (const i64 5)))
    (let e (call errno))
    (assert_eq_i64 r (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (call loop_free l)
    (return e)
""")

case("worker.poll_stopped_loop", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (call loop_stop l)
    (call reset_errno)
    (let p (call w_poll l (const u64 3) (const i64 0)))
    (let e (call errno))
    (assert_eq_i64 p (const i64 0))
    (assert_eq_i64 e (const i64 0))
    (call loop_free l)
    (return e)
""")

case("worker.freed_loop", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (call loop_free l)
    (call reset_errno)
    (let r (call w_run l (const i64 5)))
    (let p (call w_poll l (const u64 2) (const i64 0)))
    (let s (call w_shutdown l))
    (let e (call errno))
    (assert_eq_i64 r (const i64 -1))
    (assert_eq_i64 p (const i64 -1))
    (assert_eq_u64 s (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (return e)
""")

case("worker.shutdown_pending", 0, """
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (let oid (call op_begin l (const u32 1) (const u64 9) (const i64 0)))
    (let tid (call timer_start l (const u64 5000) (const u64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_true (gt tid (const i64 0)))
    (call reset_errno)
    (let cancelled (call w_shutdown l))
    (let e (call errno))
    (assert_eq_u64 cancelled (const u64 1))
    (assert_true (call loop_stopped l))
    (assert_eq_i64 (call timer_count l) (const i64 0))
    (assert_eq_u64 (call op_pending_count l) (const u64 0))
    (assert_eq_i64 e (const i64 0))
    (call loop_free l)
    (return e)
""")


def make_source():
    n = len(CASE_SPECS)
    funcs = []
    for idx, (_name, _errno, body) in enumerate(CASE_SPECS):
        indented = "\n".join("    " + line if line else ""
                             for line in body.splitlines())
        funcs.append(
            f"  (fn c_{idx}\n"
            f"    (params (loop i64))\n"
            f"    (ret i64)\n"
            f"    (effects io alloc abort)\n"
            f"{indented})\n"
        )

    # AnLang array literals are capped at 64 elements; emit table chunks.
    chunks = [list(range(start, min(start + 64, n)))
              for start in range(0, n, 64)]
    chunk_blocks = []
    for ci, idxs in enumerate(chunks):
        cname = "\n".join(f'      "{CASE_SPECS[j][0]}"' for j in idxs)
        cerr = "\n".join(f"      (const i64 {CASE_SPECS[j][1]})" for j in idxs)
        cfn = "\n".join(f"      (fnref c_{j})" for j in idxs)
        m = len(idxs)
        chunk_blocks.append(f'''    (let names_{ci} (array string
{cname}))
    (let errs_{ci} (array i64
{cerr}))
    (let runners_{ci} (array (fn (params i64) (ret i64) (effects io alloc abort))
{cfn}))
    (let count_{ci} (const u64 {m}))
    (let i_{ci} (const u64 0))
    (while (lt i_{ci} count_{ci}) (do
      (let name_{ci} (with-slice names_{ci} 0 {m} s1_{ci}
        (with-index s1_{ci} i_{ci} r1_{ci} (deref r1_{ci}) "")))
      (let expected_{ci} (with-slice errs_{ci} 0 {m} s2_{ci}
        (with-index s2_{ci} i_{ci} r2_{ci} (deref r2_{ci}) (const i64 0))))
      (let fds0_{ci} (call count_fds))
      (let got_{ci} (with-slice runners_{ci} 0 {m} s3_{ci}
        (with-index s3_{ci} i_{ci} r3_{ci}
          (call.fn (deref r3_{ci}) loop)
          (const i64 0))))
      (assert_eq_i64 got_{ci} expected_{ci})
      (assert_eq_u64 (call count_fds) fds0_{ci})
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (assert_eq_i64 (call timer_count loop) (const i64 0))
      (assert_eq_u64 (call completion_count loop) (const u64 0))
      (call println_string
        (call concat "NEG_CASE ok="
          (call concat name_{ci}
            (call concat " errno=" (str.from_i64 got_{ci})))))
      (set passed (add passed (const u64 1)))
      (set i_{ci} (add i_{ci} (const u64 1)))))
''')
    table_blocks = "\n".join(chunk_blocks)

    source = f'''(anl 1
  (module anio_negative_matrix_smoke)
  (import "{ANIO}"
    (only loop_new loop_new_with_backend loop_free loop_backend loop_stop
          loop_stopped loop_wake loop_post loop_post_cancel loop_post_stop
          loop_shutdown loop_fallback_error loop_fallback_reason
          loop_provider_requested ready_count poll
          timer_start timer_stop timer_count
          add_fd remove_fd event_read event_write event_timer
          op_begin op_finish op_cancel op_state op_token op_kind op_result
          op_error op_aux op_pending_count completion_count completion_op
          completion_token completion_kind completion_result completion_error
          clear_completions err_timeout
          signal_start signal_stop signal_count
          submit_read submit_write submit_poll submit_close submit_timeout
          submit_nop submit_accept_multi submit_recv_multi
          uring_setup_buf_ring uring_register_file uring_register_buffers
          uring_set_busy_poll uring_busy_poll_window
          uring_busy_poll_requested uring_busy_poll_spins
          uring_busy_poll_hits uring_busy_poll_misses
          loop_new_uring_opts io_uring_opt_capability_error
          io_uring_probe io_uring_probe_raw))
  (import "{ANIO_URING}"
    (only (set_busy_poll facade_set_busy_poll)
          (loop_new_with_backend facade_loop_new_with_backend)))
  (import "{ANIO_WORKER}"
    (only (run_until_stopped w_run)
          (poll_bounded w_poll)
          (shutdown w_shutdown)))
  (import "{ANIO_DNS}"
    (only build_query submit_query submit_query_with
          submit_query_with_index resolver_new resolver_set_attempts
          resolver_set_timeout_ms resolver_add_nameserver resolver_free
          qtype_a))
  (import "{ANIO_UDP}"
    (only (socket_v4 u_socket) (bind_v4 u_bind) (connect_peer u_connect)
          (local_port u_lport) (listen_new_v4 u_listen) (send u_send)
          (close u_close)))
  (import "{ANIO_TCP}"
    (only (socket_v4 t_socket) (listen_v4 t_listen) (connect_start t_connect)
          (local_port t_lport) (accept t_accept) (send t_send)
          (recv t_recv) (shutdown_write t_shut) (close t_close)))
  (import "std/os.anl"
    (only errno set_errno pipe pipe_write fd_close fd_get_cloexec))
  (import "std/errno.anl"
    (only enosys einval ebadf eexist enoent ebusy))
  (import "std/env.anl" (only (set env_set) (unset env_unset)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only concat line_count println_string repeat))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32))

  (fn reset_errno
    (params) (ret unit) (effects io)
    (let prev (call set_errno (const i64 0)))
    (return (const unit)))

  (fn count_fds
    (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn close_fds
    (params (a i64) (b i64)) (ret unit) (effects io)
    (if (ge a (const i64 0))
      (do (let ca (call fd_close a)))
      (do))
    (if (ge b (const i64 0))
      (do (let cb (call fd_close b)))
      (do))
    (return (const unit)))

  (fn wait_op
    (params (loop i64) (op i64)) (ret bool) (effects io alloc)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (return (ne (call op_state loop op) (const u32 1))))

{chr(10).join(funcs)}
  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let loop (call loop_new_with_backend (const u32 1)))
    (assert_true (gt loop (const i64 0)))
    (assert_eq_u32 (call loop_backend loop) (const u32 1))
    (let total (const u64 {n}))
    (let passed (const u64 0))
{table_blocks}
    (assert_eq_u64 passed total)
    (call loop_free loop)
    (call println_string
      (call concat "NEG_MATRIX_OK cases=" (str.from_i64 (cast wrap i64 total))))
    (return (const u32 0))))
'''
    return source.replace("(assert_", "(call assert_")


def expected_output():
    lines = [f"NEG_CASE ok={name} errno={errno}"
             for name, errno, _body in CASE_SPECS]
    lines.append(f"NEG_MATRIX_OK cases={len(CASE_SPECS)}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def base_env():
    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    for key in ("ANIO_BACKEND", "ANIO_IO_URING_DISABLE",
                "ANIO_IO_URING_OPT_DISABLE"):
        env.pop(key, None)
    return env


def check_output(stage, out, expected):
    if out != expected:
        fail(f"{stage} output mismatch", out)
    text = out.decode("utf-8")
    for line in text.splitlines():
        if line.startswith("NEG_CASE "):
            parts = line.split()
            if len(parts) != 3 or not parts[1].startswith("ok=") \
                    or not parts[2].startswith("errno="):
                fail(f"{stage}: malformed NEG_CASE line: {line!r}", out)
            if "." not in parts[1][3:]:
                fail(f"{stage}: malformed case name: {line!r}", out)
            int(parts[2][6:])
        elif not line.startswith("NEG_MATRIX_OK cases="):
            fail(f"{stage}: unexpected output line: {line!r}", out)


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_URING, ANIO_WORKER, ANIO_SIGNAL, ANIO_DNS,
                 ANIO_UDP, ANIO_TCP, ANIO_PIPE):
        if not path.exists():
            fail(f"anio module missing at {path}")

    env = base_env()
    expected = expected_output()

    with tempfile.TemporaryDirectory(prefix="anio-neg-matrix-") as td:
        src = Path(td) / "anio_negative_matrix_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        iout = normalize_interp(interp.stdout)
        check_output("interpreter", iout, expected)

        exe = Path(td) / "anio_negative_matrix_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        native = subprocess.run(
            [str(exe)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native run", native)
        nout = native.stdout
        check_output("native", nout, expected)
        if nout != iout:
            fail("interpreter/native output mismatch",
                 f"interpreter:\n{iout.decode('utf-8', 'replace')}\n"
                 f"native:\n{nout.decode('utf-8', 'replace')}")

        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            san_env = dict(env)
            san_env["LD_PRELOAD"] = libasan
            san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=0"
            san = subprocess.run(
                [str(exe)],
                cwd=str(REPO), env=san_env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if san.stdout != nout:
                fail("sanitizer run output mismatch", san.stdout)
        print("sanitizer check:",
              "LSan/ASan preload" if libasan else "libasan not found (skipped)")

        print("matrix output (interpreter == native):")
        sys.stdout.write(iout.decode("utf-8"))

    print(f"anio negative matrix smoke ok (interpreter + native, "
          f"cases={len(CASE_SPECS)})")


if __name__ == "__main__":
    main()
