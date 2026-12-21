#!/usr/bin/env python3
"""Smoke-test operation-submitting TCP helpers on the anio op model.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes, plus an AddressSanitizer
pass when libasan is available.

Run from the repository root:
    python3 tests/anio_op_tcp_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import os
import subprocess
import sys
import tempfile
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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_OP_TCP = REPO / "src" / "anio_op_tcp.anl"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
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
    for needle in ("AddressSanitizer", "runtime error:", "SUMMARY: AddressSanitizer"):
        if needle in text:
            fail(f"{stage}: sanitizer report: {needle}", proc.stderr)


def make_source():
    anio = str(ANIO)
    anio_tcp = str(ANIO_TCP)
    op_tcp = str(ANIO_OP_TCP)
    source = f'''(anl 1
  (module anio_op_tcp_smoke)
  (import "{anio}" (only loop_new loop_free poll ready_count ready_token
                          ready_events err_timeout
                          op_finish op_cancel op_state op_token op_kind
                          op_result op_error op_pending_count
                          completion_count completion_op completion_token
                          completion_kind completion_result completion_error
                          clear_completions))
  (import "{anio_tcp}" (only socket_v4 listen_v4 local_port close))
  (import "{op_tcp}" (only submit_connect submit_accept submit_recv
                            submit_send op_data
                            kind_connect kind_accept kind_recv kind_send))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only println_string))

  (fn wait_completions
    (params (loop i64) (target u64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) target)
                (lt tries (const u64 400))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (assert_true (lt tries (const u64 400)))
    (assert_eq_u64 (call completion_count loop) target)
    (return (const unit)))

  (fn find_token
    (params (loop i64) (tok u64)) (ret u64) (effects io alloc abort)
    (let cc (call completion_count loop))
    (let i (const u64 0))
    (let found (const u64 18446744073709551615))
    (while (and (lt i cc) (eq found (const u64 18446744073709551615))) (do
      (if (eq (call completion_token loop i) tok)
        (do (set found i))
        (do))
      (set i (add i (const u64 1)))))
    (assert_true (ne found (const u64 18446744073709551615)))
    (return found))

  (fn case_connect_accept
    (params (loop i64) (listener i64) (client i64) (port u32))
    (ret i64) (effects io alloc abort)
    (let op_acc (call submit_accept loop listener (const u64 1001) (const i64 5000)))
    (assert_true (gt op_acc (const i64 0)))
    (let op_conn (call submit_connect loop client "127.0.0.1" port
                                    (const u64 1002) (const i64 5000)))
    (assert_true (gt op_conn (const i64 0)))
    (assert_true (ne op_acc op_conn))
    (assert_eq_u64 (call op_pending_count loop) (const u64 2))
    (assert_eq_u64 (call op_token loop op_conn) (const u64 1002))
    (assert_eq_u32 (call op_kind loop op_conn) (call kind_connect))
    (assert_eq_u64 (call op_token loop op_acc) (const u64 1001))
    (assert_eq_u32 (call op_kind loop op_acc) (call kind_accept))
    (assert_eq_u32 (call op_state loop op_acc) (const u32 1))
    (assert_eq_u32 (call op_state loop op_conn) (const u32 1))
    (let tries (const u64 0))
    (let saw_ready (const bool false))
    (while (and (lt (call completion_count loop) (const u64 2))
                (lt tries (const u64 400))) (do
      (let p (call poll loop (const i64 10)))
      (let rc (call ready_count loop))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 rc)) (do
        (let rt (call ready_token loop ri))
        (if (or (eq rt (cast wrap u64 op_acc))
                (eq rt (cast wrap u64 op_conn)))
          (do
            (assert_true (ne (band (cast wrap u64 (call ready_events loop ri))
                                   (const u64 3)) (const u64 0)))
            (set saw_ready (const bool true)))
          (do))
        (set ri (add ri (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (assert_true (lt tries (const u64 400)))
    (assert_true saw_ready)
    (assert_eq_u64 (call completion_count loop) (const u64 2))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (let ic (call find_token loop (const u64 1002)))
    (assert_eq_i64 (call completion_op loop ic) op_conn)
    (assert_eq_u32 (call completion_kind loop ic) (call kind_connect))
    (assert_eq_i64 (call completion_result loop ic) (const i64 0))
    (assert_eq_i64 (call completion_error loop ic) (const i64 0))
    (assert_eq_u32 (call op_state loop op_conn) (const u32 2))
    (assert_eq_i64 (call op_result loop op_conn) (const i64 0))
    (assert_eq_i64 (call op_error loop op_conn) (const i64 0))
    (let ia (call find_token loop (const u64 1001)))
    (assert_eq_i64 (call completion_op loop ia) op_acc)
    (assert_eq_u32 (call completion_kind loop ia) (call kind_accept))
    (assert_eq_i64 (call completion_error loop ia) (const i64 0))
    (let server (call completion_result loop ia))
    (assert_true (gt server (const i64 0)))
    (assert_eq_i64 (call op_result loop op_acc) server)
    (assert_eq_i64 (call op_error loop op_acc) (const i64 0))
    (assert_eq_u32 (call op_state loop op_acc) (const u32 2))
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (return server))

  (fn case_stream_roundtrip
    (params (loop i64) (client i64) (server i64)) (ret unit)
    (effects io alloc abort)
    (let os1 (call submit_send loop client "first;" (const u64 2001) (const i64 5000)))
    (let or1 (call submit_recv loop server (const u64 64) (const u64 2002) (const i64 5000)))
    (assert_true (gt os1 (const i64 0)))
    (assert_true (gt or1 (const i64 0)))
    (assert_eq_u64 (call op_token loop os1) (const u64 2001))
    (assert_eq_u32 (call op_kind loop os1) (call kind_send))
    (assert_eq_u32 (call op_kind loop or1) (call kind_recv))
    (call wait_completions loop (const u64 2))
    (let i_s1 (call find_token loop (const u64 2001)))
    (let i_r1 (call find_token loop (const u64 2002)))
    (assert_eq_i64 (call completion_op loop i_s1) os1)
    (assert_eq_u32 (call completion_kind loop i_s1) (call kind_send))
    (assert_eq_i64 (call completion_result loop i_s1) (const i64 6))
    (assert_eq_i64 (call completion_error loop i_s1) (const i64 0))
    (assert_eq_i64 (call completion_op loop i_r1) or1)
    (assert_eq_u32 (call completion_kind loop i_r1) (call kind_recv))
    (assert_eq_i64 (call completion_result loop i_r1) (const i64 6))
    (assert_eq_i64 (call completion_error loop i_r1) (const i64 0))
    (assert_eq_string (call op_data loop or1) "first;")
    (assert_eq_u32 (call op_state loop or1) (const u32 2))
    (assert_eq_i64 (call op_result loop or1) (const i64 6))
    (assert_eq_i64 (call op_error loop or1) (const i64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (let os2 (call submit_send loop client "second" (const u64 2003) (const i64 5000)))
    (let or2 (call submit_recv loop server (const u64 64) (const u64 2004) (const i64 5000)))
    (assert_true (gt os2 (const i64 0)))
    (assert_true (gt or2 (const i64 0)))
    (call wait_completions loop (const u64 2))
    (let i_s2 (call find_token loop (const u64 2003)))
    (let i_r2 (call find_token loop (const u64 2004)))
    (assert_eq_i64 (call completion_result loop i_s2) (const i64 6))
    (assert_eq_i64 (call completion_error loop i_r2) (const i64 0))
    (assert_eq_string (call op_data loop or2) "second")
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (let os3 (call submit_send loop server "echo-ok" (const u64 2005) (const i64 5000)))
    (let or3 (call submit_recv loop client (const u64 64) (const u64 2006) (const i64 5000)))
    (assert_true (gt os3 (const i64 0)))
    (assert_true (gt or3 (const i64 0)))
    (call wait_completions loop (const u64 2))
    (let i_s3 (call find_token loop (const u64 2005)))
    (let i_r3 (call find_token loop (const u64 2006)))
    (assert_eq_i64 (call completion_result loop i_s3) (const i64 7))
    (assert_eq_i64 (call completion_result loop i_r3) (const i64 7))
    (assert_eq_i64 (call completion_error loop i_r3) (const i64 0))
    (assert_eq_string (call op_data loop or3) "echo-ok")
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (let oempty (call submit_send loop client "" (const u64 2007) (const i64 0)))
    (assert_true (gt oempty (const i64 0)))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_u32 (call op_state loop oempty) (const u32 2))
    (assert_eq_i64 (call op_result loop oempty) (const i64 0))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_send))
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 2007))
    (let oempty_r (call submit_recv loop server (const u64 0) (const u64 2008) (const i64 0)))
    (assert_true (gt oempty_r (const i64 0)))
    (assert_eq_u64 (call completion_count loop) (const u64 2))
    (assert_eq_u32 (call completion_kind loop (const u64 1)) (call kind_recv))
    (assert_eq_i64 (call completion_result loop (const u64 1)) (const i64 0))
    (assert_eq_string (call op_data loop oempty_r) "")
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (return (const unit)))

  (fn case_deadline
    (params (loop i64) (client i64) (server i64)) (ret unit)
    (effects io alloc abort)
    (let op_to (call submit_recv loop client (const u64 64) (const u64 3001) (const i64 30)))
    (assert_true (gt op_to (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let t0 (call monotonic_ns))
    (call wait_completions loop (const u64 1))
    (let t1 (call monotonic_ns))
    (assert_true (lt (sub t1 t0) (const u64 2000000000)))
    (assert_eq_i64 (call completion_op loop (const u64 0)) op_to)
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 3001))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_recv))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 110))
    (assert_eq_u32 (call op_state loop op_to) (const u32 2))
    (assert_eq_i64 (call op_result loop op_to) (const i64 0))
    (assert_eq_i64 (call op_error loop op_to) (call err_timeout))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_string (call op_data loop op_to) "")
    (assert_false (call op_finish loop op_to (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop op_to))
    (assert_eq_u32 (call op_state loop op_to) (const u32 2))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let os_after (call submit_send loop server "after-timeout" (const u64 3002) (const i64 5000)))
    (let or_after (call submit_recv loop client (const u64 64) (const u64 3003) (const i64 5000)))
    (assert_true (gt os_after (const i64 0)))
    (assert_true (gt or_after (const i64 0)))
    (call wait_completions loop (const u64 2))
    (let idx_after (call find_token loop (const u64 3003)))
    (assert_eq_i64 (call completion_result loop idx_after) (const i64 13))
    (assert_eq_string (call op_data loop or_after) "after-timeout")
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (return (const unit)))

  (fn case_cancel
    (params (loop i64) (client i64) (server i64)) (ret unit)
    (effects io alloc abort)
    (let op_cx (call submit_recv loop client (const u64 64) (const u64 4001) (const i64 0)))
    (assert_true (gt op_cx (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_string (call op_data loop op_cx) "")
    (assert_true (call op_cancel loop op_cx))
    (assert_eq_u32 (call op_state loop op_cx) (const u32 3))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_false (call op_cancel loop op_cx))
    (assert_false (call op_finish loop op_cx (const i64 1) (const i64 0)))
    (assert_eq_string (call op_data loop op_cx) "")
    (let p_after_cancel (call poll loop (const i64 20)))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop op_cx) (const u32 3))
    (let os_after (call submit_send loop server "after-cancel" (const u64 4002) (const i64 5000)))
    (let or_after (call submit_recv loop client (const u64 64) (const u64 4003) (const i64 5000)))
    (assert_true (gt os_after (const i64 0)))
    (assert_true (gt or_after (const i64 0)))
    (call wait_completions loop (const u64 2))
    (let idx_after (call find_token loop (const u64 4003)))
    (assert_eq_i64 (call completion_result loop idx_after) (const i64 12))
    (assert_eq_string (call op_data loop or_after) "after-cancel")
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (return (const unit)))

  (fn case_reject
    (params (loop i64) (client i64)) (ret unit) (effects io alloc abort)
    (let oa (call submit_send loop client "" (const u64 5001) (const i64 0)))
    (assert_true (gt oa (const i64 0)))
    (assert_eq_u32 (call op_state loop oa) (const u32 2))
    (let ob (call submit_send loop client "" (const u64 5002) (const i64 0)))
    (assert_true (gt ob (const i64 0)))
    (assert_true (ne oa ob))
    (assert_eq_u32 (call op_state loop oa) (const u32 0))
    (assert_false (call op_finish loop oa (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop oa))
    (assert_eq_string (call op_data loop oa) "")
    (assert_eq_i64 (call completion_op loop (const u64 0)) oa)
    (assert_eq_i64 (call completion_op loop (const u64 1)) ob)
    (assert_eq_i64 (call completion_result loop (const u64 1)) (const i64 0))
    (assert_eq_u32 (call op_state loop ob) (const u32 2))
    (assert_false (call op_finish loop ob (const i64 9) (const i64 0)))
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (assert_eq_u32 (call op_state loop (const i64 999999)) (const u32 0))
    (assert_false (call op_finish loop (const i64 999999) (const i64 0) (const i64 0)))
    (assert_false (call op_cancel loop (const i64 999999)))
    (assert_eq_string (call op_data loop (const i64 999999)) "")
    (assert_false (call op_finish loop (const i64 -7) (const i64 0) (const i64 0)))
    (assert_eq_u32 (call op_state loop (const i64 0)) (const u32 0))
    (let loop2 (call loop_new))
    (assert_true (gt loop2 (const i64 0)))
    (assert_eq_u32 (call op_state loop2 ob) (const u32 0))
    (assert_false (call op_finish loop2 ob (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop2 ob))
    (assert_eq_u64 (call clear_completions loop2) (const u64 0))
    (call loop_free loop2)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_i64 (call completion_op loop (const u64 0)) (const i64 0))
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 0))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 0))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_op loop (const u64 18446744073709551615)) (const i64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))
    (return (const unit)))

  (fn case_queue_bounds
    (params (loop i64) (client i64)) (ret unit) (effects io alloc abort)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_i64 (call completion_op loop (const u64 0)) (const i64 0))
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 0))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 0))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_op loop (const u64 18446744073709551615)) (const i64 0))
    (assert_eq_u64 (call completion_token loop (const u64 18446744073709551615)) (const u64 0))
    (assert_eq_u32 (call completion_kind loop (const u64 18446744073709551615)) (const u32 0))
    (assert_eq_i64 (call completion_result loop (const u64 18446744073709551615)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 18446744073709551615)) (const i64 0))
    (let op_c1 (call submit_send loop client "" (const u64 6001) (const i64 0)))
    (let op_c2 (call submit_send loop client "" (const u64 6002) (const i64 0)))
    (assert_true (gt op_c1 (const i64 0)))
    (assert_true (gt op_c2 (const i64 0)))
    (assert_eq_u64 (call completion_count loop) (const u64 2))
    (assert_eq_i64 (call completion_op loop (const u64 0)) op_c1)
    (assert_eq_i64 (call completion_op loop (const u64 1)) op_c2)
    (assert_eq_i64 (call completion_op loop (const u64 2)) (const i64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let listener (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt listener (const i64 0)))
    (let port_i (call local_port listener))
    (assert_true (gt port_i (const i64 0)))
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let client (call socket_v4))
    (assert_true (gt client (const i64 0)))
    (let server (call case_connect_accept loop listener client (cast wrap u32 port_i)))
    (call case_stream_roundtrip loop client server)
    (call case_deadline loop client server)
    (call case_cancel loop client server)
    (call case_reject loop client)
    (call case_queue_bounds loop client)
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call loop_free loop)
    (call close server)
    (call close client)
    (call close listener)
    (call println_string "anio op tcp smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path, label in ((ANIO, "anio module"), (ANIO_TCP, "anio tcp module"),
                        (ANIO_OP_TCP, "anio op tcp module")):
        if not path.exists():
            fail(f"{label} missing at {path}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-op-tcp-") as td:
        src = Path(td) / "anio_op_tcp_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio op tcp smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_op_tcp_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        native = subprocess.run(
            [str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("native run", native)
        if b"anio op tcp smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            san_env = env.copy()
            san_env["LD_PRELOAD"] = libasan
            san_env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
            san = subprocess.run(
                [str(exe)],
                cwd=str(REPO),
                env=san_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if b"anio op tcp smoke ok" not in san.stdout:
                fail("asan output missing marker", san.stdout + san.stderr)

    print("anio op tcp smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
