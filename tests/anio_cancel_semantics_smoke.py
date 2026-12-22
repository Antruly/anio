#!/usr/bin/env python3
"""Cancellation-semantics smoke test for the anio engine.

Builds and runs a table-driven generated pure-AnLang program in interpreter
(`anlangc run`) and native (`anlangc build`) modes across three loop scenarios:

  - explicit epoll backend (`loop_new_with_backend(1)`)
  - requested io_uring backend (`loop_new_with_backend(3)`), which may fall
    back to epoll with a recorded ENOSYS when unavailable
  - `ANIO_IO_URING_DISABLE=1` explicit epoll fallback

Every table case exercises in-flight cancellation and deterministic
close-while-pending semantics for timers, the generic op model, TCP
read/write/connect/accept operations, UDP registrations, pipe operations and
the low-level io_uring submission kinds. Each case asserts the stable
cancellation errno, that no completion/ready event is produced for a cancelled
op, op-table/pending/completion/timer counters return to zero, and that the
`/proc/self/fd` count returns to the case baseline (no fd leak). Duplicate
cancel and cancel-after-completed/expired negative cases assert stable
rejection codes. The program prints:

    CANCEL_BACKEND actual=<n> fallback_errno=<n>
    CANCEL_PASS case=<op>.<phase> errno=<n>
    CANCEL_SEMANTICS_OK cases=<N>

Interpreter and native stdout must match line by line in every scenario, and
the non-io_uring-specific case lines must match across backends. A native
AddressSanitizer/LeakSanitizer pass runs when libasan is available.

Run from the repository root:
    python3 tests/anio_cancel_semantics_smoke.py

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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_UDP = REPO / "src" / "anio_udp.anl"
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"
ANIO_OP_TCP = REPO / "src" / "anio_op_tcp.anl"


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
# Table-driven case specs: (name, epoll_errno, uring_errno, body).
# The body receives `loop` and must return the stable i64 errno it asserts.
# epoll/uring_errno are the expected return values on backend 1 and backend 3.
# ---------------------------------------------------------------------------
CASE_SPECS = []


def case(name, ep_errno, ur_errno, body):
    CASE_SPECS.append((name, ep_errno, ur_errno,
                       textwrap.dedent(body).strip("\n")))


# --- timer cancellation ----------------------------------------------------

case("timer.cancel_pending", 0, 0, """
    (let tid (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (let rc (call timer_cancel loop tid))
    (assert_eq_i64 rc (const i64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_false (call timer_stop loop tid))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (return rc)
""")

case("timer.cancel_twice", 2, 2, """
    (let tid (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call timer_cancel loop tid) (const i64 0))
    (let rc (call timer_cancel loop tid))
    (assert_eq_i64 rc (call enoent))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (return rc)
""")

case("timer.cancel_fired", 2, 2, """
    (let tid (call timer_start loop (const u64 0) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let fired (call poll loop (const i64 20)))
    (assert_true (ge fired (const i64 1)))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (let rc (call timer_cancel loop tid))
    (assert_eq_i64 rc (call enoent))
    (let p (call poll loop (const i64 0)))
    (return rc)
""")

case("timer.cancel_invalid_id", 22, 22, """
    (let r0 (call timer_cancel loop (const i64 0)))
    (let r1 (call timer_cancel loop (const i64 -7)))
    (assert_eq_i64 r0 (call einval))
    (assert_eq_i64 r1 (call einval))
    (return r0)
""")

case("timer.cancel_invalid_loop", 9, 9, """
    (let r0 (call timer_cancel (const i64 0) (const i64 1)))
    (let ltmp (call loop_new_with_backend (const u32 1)))
    (assert_true (gt ltmp (const i64 0)))
    (call loop_free ltmp)
    (let r1 (call timer_cancel ltmp (const i64 1)))
    (assert_eq_i64 r0 (call ebadf))
    (assert_eq_i64 r1 (call ebadf))
    (return r0)
""")

# --- generic op-model cancellation -----------------------------------------

case("op.cancel_pending", 0, 0, """
    (let oid (call op_begin loop (const u32 77) (const u64 501) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (assert_false (call op_finish loop oid (const i64 9) (const i64 0)))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call assert_no_completion_for loop oid)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop oid) (const u32 3))
    (return rc)
""")

case("op.cancel_twice", 125, 125, """
    (let oid (call op_begin loop (const u32 78) (const u64 502) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_i64 (call op_cancel_ex loop oid) (const i64 0))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (call ecanceled))
    (assert_eq_i64 rc (call err_cancelled))
    (assert_eq_u32 (call op_state loop oid) (const u32 3))
    (assert_eq_i64 (call op_result loop oid) (const i64 -1))
    (assert_eq_i64 (call op_error loop oid) (const i64 125))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (return rc)
""")

case("op.cancel_completed", 114, 114, """
    (let oid (call op_begin loop (const u32 79) (const u64 503) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_true (call op_finish loop oid (const i64 42) (const i64 7)))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (call ealready))
    (assert_eq_u32 (call op_state loop oid) (const u32 2))
    (assert_eq_i64 (call op_result loop oid) (const i64 42))
    (assert_eq_i64 (call op_error loop oid) (const i64 7))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (let clr (call clear_completions loop))
    (return rc)
""")

case("op.cancel_expired", 114, 114, """
    (let oid (call op_begin loop (const u32 80) (const u64 504) (const i64 10)))
    (assert_true (gt oid (const i64 0)))
    (call wait_op_done loop oid)
    (assert_eq_u32 (call op_state loop oid) (const u32 2))
    (assert_eq_i64 (call op_error loop oid) (call err_timeout))
    (assert_eq_i64 (call op_result loop oid) (const i64 0))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (call ealready))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (return rc)
""")

case("op.cancel_unknown", 2, 2, """
    (let rc (call op_cancel_ex loop (const i64 999999)))
    (assert_eq_i64 rc (call enoent))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (return rc)
""")

case("op.cancel_invalid_id", 22, 22, """
    (let r0 (call op_cancel_ex loop (const i64 0)))
    (let r1 (call op_cancel_ex loop (const i64 -1)))
    (assert_eq_i64 r0 (call einval))
    (assert_eq_i64 r1 (call einval))
    (return r0)
""")

case("op.cancel_invalid_loop", 9, 9, """
    (let r0 (call op_cancel_ex (const i64 0) (const i64 1)))
    (let ltmp (call loop_new_with_backend (const u32 1)))
    (assert_true (gt ltmp (const i64 0)))
    (call loop_free ltmp)
    (let r1 (call op_cancel_ex ltmp (const i64 1)))
    (assert_eq_i64 r0 (call ebadf))
    (assert_eq_i64 r1 (call ebadf))
    (return r0)
""")

# --- TCP read cancellation -------------------------------------------------

case("read.cancel_pending", 0, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1101)))
    (let oid (call submit_recv loop srv (const u64 64) (const u64 1102) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (assert_eq_string (call op_data loop oid) "")
    (let ss (call tcp_send cfd "after-cancel"))
    (assert_eq_i64 ss (const i64 12))
    (let p1 (call poll loop (const i64 5)))
    (let p2 (call poll loop (const i64 0)))
    (call assert_no_completion_for loop oid)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (let oid2 (call submit_recv loop srv (const u64 64) (const u64 1103) (const i64 5000)))
    (assert_true (gt oid2 (const i64 0)))
    (call wait_op_done loop oid2)
    (assert_eq_i64 (call op_error loop oid2) (const i64 0))
    (assert_eq_i64 (call op_result loop oid2) (const i64 12))
    (assert_eq_string (call op_data loop oid2) "after-cancel")
    (let clr (call clear_completions loop))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

case("read.cancel_twice", 125, 125, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1111)))
    (let oid (call submit_recv loop srv (const u64 64) (const u64 1112) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_i64 (call op_cancel_ex loop oid) (const i64 0))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (call ecanceled))
    (call assert_cancelled_fields loop oid)
    (let p (call poll loop (const i64 0)))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

case("read.cancel_completed", 114, 114, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1121)))
    (let os1 (call submit_send loop cfd "r1" (const u64 1122) (const i64 5000)))
    (let or1 (call submit_recv loop srv (const u64 8) (const u64 1123) (const i64 5000)))
    (assert_true (gt os1 (const i64 0)))
    (assert_true (gt or1 (const i64 0)))
    (call wait_op_done loop os1)
    (call wait_op_done loop or1)
    (assert_eq_i64 (call op_result loop or1) (const i64 2))
    (let clr (call clear_completions loop))
    (let rc (call op_cancel_ex loop or1))
    (assert_eq_i64 rc (call ealready))
    (assert_eq_u32 (call op_state loop or1) (const u32 2))
    (assert_eq_i64 (call op_result loop or1) (const i64 2))
    (assert_eq_i64 (call op_error loop or1) (const i64 0))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

# --- TCP write cancellation ------------------------------------------------

case("write.cancel_pending", 0, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1201)))
    (let oid (call submit_send loop srv "pending-write" (const u64 1202) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (let p1 (call poll loop (const i64 5)))
    (call assert_no_completion_for loop oid)
    (let os2 (call submit_send loop srv "ok" (const u64 1203) (const i64 5000)))
    (let or2 (call submit_recv loop cfd (const u64 16) (const u64 1204) (const i64 5000)))
    (assert_true (gt os2 (const i64 0)))
    (assert_true (gt or2 (const i64 0)))
    (call wait_op_done loop os2)
    (call wait_op_done loop or2)
    (assert_eq_i64 (call op_result loop os2) (const i64 2))
    (assert_eq_i64 (call op_result loop or2) (const i64 2))
    (assert_eq_string (call op_data loop or2) "ok")
    (let clr (call clear_completions loop))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

case("write.cancel_completed", 114, 114, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1211)))
    (let os1 (call submit_send loop cfd "w1" (const u64 1212) (const i64 5000)))
    (let or1 (call submit_recv loop srv (const u64 8) (const u64 1213) (const i64 5000)))
    (assert_true (gt os1 (const i64 0)))
    (assert_true (gt or1 (const i64 0)))
    (call wait_op_done loop os1)
    (call wait_op_done loop or1)
    (let clr (call clear_completions loop))
    (let rc (call op_cancel_ex loop os1))
    (assert_eq_i64 rc (call ealready))
    (assert_eq_u32 (call op_state loop os1) (const u32 2))
    (assert_eq_i64 (call op_result loop os1) (const i64 2))
    (assert_eq_i64 (call op_error loop os1) (const i64 0))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

# --- TCP connect cancellation ----------------------------------------------

case("connect.cancel_pending", 0, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let oid (call submit_connect loop cfd "127.0.0.1" port
                 (const u64 1301) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (let p1 (call poll loop (const i64 5)))
    (call assert_no_completion_for loop oid)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call tcp_close cfd)
    (call tcp_close lfd)
    (return rc)
""")

case("connect.cancel_completed", 114, 114, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let oa (call submit_accept loop lfd (const u64 1311) (const i64 5000)))
    (let oc (call submit_connect loop cfd "127.0.0.1" port
                (const u64 1312) (const i64 5000)))
    (assert_true (gt oa (const i64 0)))
    (assert_true (gt oc (const i64 0)))
    (call wait_op_done loop oa)
    (call wait_op_done loop oc)
    (assert_eq_i64 (call op_error loop oc) (const i64 0))
    (assert_eq_i64 (call op_result loop oc) (const i64 0))
    (let srv (call op_result loop oa))
    (assert_true (gt srv (const i64 0)))
    (let clr (call clear_completions loop))
    (let rc (call op_cancel_ex loop oc))
    (assert_eq_i64 rc (call ealready))
    (assert_eq_u32 (call op_state loop oc) (const u32 2))
    (assert_eq_i64 (call op_result loop oc) (const i64 0))
    (assert_eq_i64 (call op_error loop oc) (const i64 0))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

# --- TCP accept cancellation -----------------------------------------------

case("accept.cancel_pending", 0, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let oid (call submit_accept loop lfd (const u64 1401) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (let p1 (call poll loop (const i64 5)))
    (call assert_no_completion_for loop oid)
    (let srv (call establish_pair loop lfd cfd port (const u64 1402)))
    (assert_true (gt srv (const i64 0)))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

case("accept.cancel_twice", 125, 125, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let oid (call submit_accept loop lfd (const u64 1411) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_eq_i64 (call op_cancel_ex loop oid) (const i64 0))
    (let rc (call op_cancel_ex loop oid))
    (assert_eq_i64 rc (call ecanceled))
    (call assert_cancelled_fields loop oid)
    (let p (call poll loop (const i64 0)))
    (call tcp_close lfd)
    (return rc)
""")

case("accept.cancel_completed", 114, 114, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let oa (call submit_accept loop lfd (const u64 1421) (const i64 5000)))
    (let oc (call submit_connect loop cfd "127.0.0.1" port
                (const u64 1422) (const i64 5000)))
    (assert_true (gt oa (const i64 0)))
    (assert_true (gt oc (const i64 0)))
    (call wait_op_done loop oa)
    (call wait_op_done loop oc)
    (let srv (call op_result loop oa))
    (assert_true (gt srv (const i64 0)))
    (let clr (call clear_completions loop))
    (let rc (call op_cancel_ex loop oa))
    (assert_eq_i64 rc (call ealready))
    (assert_eq_u32 (call op_state loop oa) (const u32 2))
    (assert_eq_i64 (call op_result loop oa) srv)
    (assert_eq_i64 (call op_error loop oa) (const i64 0))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

# --- TCP fd-level cancel / close-while-pending -----------------------------

case("tcp.cancel_fd_pending", 0, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1501)))
    (let oid (call submit_recv loop srv (const u64 64) (const u64 1502) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (let rc (call tcp_cancel_pending loop srv))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (assert_eq_i64 (call tcp_send srv "still-open") (const i64 10))
    (let p1 (call poll loop (const i64 0)))
    (call assert_no_completion_for loop oid)
    (let rc2 (call tcp_cancel_pending loop srv))
    (assert_eq_i64 rc2 (call enoent))
    (call tcp_close cfd)
    (call tcp_close srv)
    (call tcp_close lfd)
    (return rc)
""")

case("tcp.cancel_fd_none", 2, 2, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let rc (call tcp_cancel_pending loop cfd))
    (assert_eq_i64 rc (call enoent))
    (call tcp_close cfd)
    (call tcp_close lfd)
    (return rc)
""")

case("tcp.close_pending", 0, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let srv (call establish_pair loop lfd cfd port (const u64 1511)))
    (let oid (call submit_recv loop srv (const u64 64) (const u64 1512) (const i64 0)))
    (assert_true (gt oid (const i64 0)))
    (let fds_mid (call count_fds))
    (let rc (call tcp_close_pending loop srv))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop oid)
    (assert_eq_u64 (call count_fds) (sub fds_mid (const u64 1)))
    (let p1 (call poll loop (const i64 5)))
    (call assert_no_completion_for loop oid)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call reset_errno)
    (let sn (call tcp_send srv "x"))
    (let se (call errno))
    (assert_eq_i64 sn (const i64 -1))
    (assert_eq_i64 se (call ebadf))
    (call tcp_close cfd)
    (call tcp_close lfd)
    (return rc)
""")

case("tcp.close_pending_closed", 9, 9, """
    (call reset_errno)
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (call tcp_close lfd)
    (let rc (call tcp_close_pending loop lfd))
    (assert_eq_i64 rc (call ebadf))
    (let rc2 (call tcp_close_pending loop (const i64 -1)))
    (assert_eq_i64 rc2 (call ebadf))
    (return rc)
""")

# --- UDP cancellation / close-while-pending --------------------------------

case("udp.cancel_pending", 0, 0, """
    (let fa (call udp_listen "127.0.0.1" (const u32 0)))
    (let fb (call udp_listen "127.0.0.1" (const u32 0)))
    (assert_true (gt fa (const i64 0)))
    (assert_true (gt fb (const i64 0)))
    (let pa (call udp_local_port fa))
    (let pb (call udp_local_port fb))
    (assert_true (call udp_connect fa "127.0.0.1" (cast wrap u32 pb)))
    (assert_true (call udp_connect fb "127.0.0.1" (cast wrap u32 pa)))
    (assert_true (call add_fd loop fb (call event_read) (const u64 9101)))
    (let rc (call udp_cancel_pending loop fb))
    (assert_eq_i64 rc (const i64 0))
    (assert_false (call remove_fd loop fb))
    (let s (call udp_send fa "u"))
    (assert_eq_i64 s (const i64 1))
    (let p1 (call poll loop (const i64 5)))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_eq_string (call udp_recv fb (const u64 16)) "u")
    (let rc2 (call udp_cancel_pending loop fb))
    (assert_eq_i64 rc2 (call enoent))
    (call udp_close fa)
    (call udp_close fb)
    (return rc)
""")

case("udp.cancel_pending_none", 2, 2, """
    (let fa (call udp_listen "127.0.0.1" (const u32 0)))
    (assert_true (gt fa (const i64 0)))
    (let rc (call udp_cancel_pending loop fa))
    (assert_eq_i64 rc (call enoent))
    (call udp_close fa)
    (return rc)
""")

case("udp.close_pending", 0, 0, """
    (let fa (call udp_listen "127.0.0.1" (const u32 0)))
    (let fb (call udp_listen "127.0.0.1" (const u32 0)))
    (assert_true (gt fa (const i64 0)))
    (assert_true (gt fb (const i64 0)))
    (assert_true (call add_fd loop fb (call event_read) (const u64 9111)))
    (let fds_mid (call count_fds))
    (let rc (call udp_close_pending loop fb))
    (assert_eq_i64 rc (const i64 0))
    (assert_eq_u64 (call count_fds) (sub fds_mid (const u64 1)))
    (let p1 (call poll loop (const i64 5)))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (call reset_errno)
    (let sn (call udp_send fb "x"))
    (let se (call errno))
    (assert_eq_i64 sn (const i64 -1))
    (assert_eq_i64 se (call ebadf))
    (call udp_close fa)
    (return rc)
""")

case("udp.close_pending_closed", 9, 9, """
    (let fa (call udp_listen "127.0.0.1" (const u32 0)))
    (assert_true (gt fa (const i64 0)))
    (call udp_close fa)
    (let rc (call udp_close_pending loop fa))
    (assert_eq_i64 rc (call ebadf))
    (return rc)
""")

# --- pipe cancellation / close-while-pending -------------------------------

case("pipe.cancel_pending", 0, 0, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 9201)))
    (let rc (call pipe_cancel_pending loop rfd))
    (assert_eq_i64 rc (const i64 0))
    (assert_false (call remove_fd loop rfd))
    (assert_eq_i64 (call pipe_write wfd "pipe-data") (const i64 9))
    (let p1 (call poll loop (const i64 5)))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_eq_string (call pipe_read rfd (const u64 64)) "pipe-data")
    (let rc2 (call pipe_cancel_pending loop rfd))
    (assert_eq_i64 rc2 (call enoent))
    (call pipe_close_pair pair)
    (return rc)
""")

case("pipe.cancel_pending_pair", 0, 0, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 9211)))
    (assert_true (call add_fd loop wfd (call event_write) (const u64 9212)))
    (let rc (call pipe_cancel_pending_pair loop pair))
    (assert_eq_i64 rc (const i64 0))
    (assert_false (call remove_fd loop rfd))
    (assert_false (call remove_fd loop wfd))
    (let rc2 (call pipe_cancel_pending_pair loop pair))
    (assert_eq_i64 rc2 (call enoent))
    (let p (call poll loop (const i64 0)))
    (call pipe_close_pair pair)
    (return rc)
""")

case("pipe.close_pending", 0, 0, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 9221)))
    (let fds_mid (call count_fds))
    (let rc (call pipe_close_pending_pair loop pair))
    (assert_eq_i64 rc (const i64 0))
    (assert_eq_u64 (call count_fds) (sub fds_mid (const u64 2)))
    (let p (call poll loop (const i64 5)))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (call reset_errno)
    (let rr (call pipe_read rfd (const u64 16)))
    (let re (call errno))
    (assert_true (call is_empty rr))
    (assert_eq_i64 re (call ebadf))
    (return rc)
""")

case("pipe.close_pending_closed", 9, 9, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (call pipe_close_pair pair)
    (let rc (call pipe_close_pending_pair loop pair))
    (assert_eq_i64 rc (call ebadf))
    (return rc)
""")

# --- loop-level graceful cancellation --------------------------------------

case("loop.shutdown_pending", 0, 0, """
    (let fds0 (call count_fds))
    (let be (select (eq (call loop_backend loop) (const u32 3))
                    (const u32 3) (const u32 1)))
    (let l2 (call loop_new_with_backend be))
    (assert_true (gt l2 (const i64 0)))
    (let oid (call op_begin l2 (const u32 55) (const u64 9301) (const i64 0)))
    (let tid (call timer_start l2 (const u64 5000) (const u64 0)))
    (assert_true (gt oid (const i64 0)))
    (assert_true (gt tid (const i64 0)))
    (let cancelled (call loop_shutdown l2))
    (assert_eq_u64 cancelled (const u64 1))
    (assert_eq_u64 (call op_pending_count l2) (const u64 0))
    (assert_eq_i64 (call timer_count l2) (const i64 0))
    (assert_eq_u64 (call completion_count l2) (const u64 0))
    (assert_eq_u32 (call op_state l2 oid) (const u32 3))
    (assert_eq_i64 (call op_result l2 oid) (const i64 -1))
    (assert_eq_i64 (call op_error l2 oid) (const i64 125))
    (assert_eq_i64 (call poll l2 (const i64 0)) (const i64 0))
    (call loop_free l2)
    (assert_eq_u64 (call count_fds) fds0)
    (return (const i64 0))
""")

# --- io_uring low-level submission cancellation ----------------------------

case("uring_read.cancel_pending", 38, 0, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let buf (bytes.new (const u64 64)))
    (assert_true (gt buf (const i64 0)))
    (assert_true (bytes.set_len buf (const u64 64)))
    (let op (call submit_read loop rfd buf (const u64 64)
                (const u64 18446744073709551615) (const u64 8101) (const i64 0)))
    (if (ne (call loop_backend loop) (const u32 3))
      (do
        (assert_eq_i64 op (const i64 -1))
        (let e (call errno))
        (assert_eq_i64 e (call enosys))
        (bytes.free buf)
        (call pipe_close_pair pair)
        (return e))
      (do))
    (assert_true (gt op (const i64 0)))
    (let dl0 (call io_uring_dead_letters loop))
    (let rc (call op_cancel_ex loop op))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop op)
    (let p0 (call poll loop (const i64 0)))
    (let wr (call pipe_write wfd "z"))
    (assert_eq_i64 wr (const i64 1))
    (call wait_uring_pending_zero loop)
    (assert_true (ge (call io_uring_dead_letters loop) (add dl0 (const u64 1))))
    (call assert_no_completion_for loop op)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (let p1 (call poll loop (const i64 0)))
    (bytes.free buf)
    (call pipe_close_pair pair)
    (return rc)
""")

case("uring_write.cancel_pending", 38, 0, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let buf (bytes.new (const u64 16)))
    (assert_true (gt buf (const i64 0)))
    (assert_true (bytes.set_len buf (const u64 16)))
    (let op (call submit_write loop wfd buf (const u64 16)
                (const u64 18446744073709551615) (const u64 8111) (const i64 0)))
    (if (ne (call loop_backend loop) (const u32 3))
      (do
        (assert_eq_i64 op (const i64 -1))
        (let e (call errno))
        (assert_eq_i64 e (call enosys))
        (bytes.free buf)
        (call pipe_close_pair pair)
        (return e))
      (do))
    (assert_true (gt op (const i64 0)))
    (let dl0 (call io_uring_dead_letters loop))
    (let rc (call op_cancel_ex loop op))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop op)
    (let p0 (call poll loop (const i64 0)))
    (call wait_uring_pending_zero loop)
    (assert_true (ge (call io_uring_dead_letters loop) (add dl0 (const u64 1))))
    (call assert_no_completion_for loop op)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (bytes.free buf)
    (call pipe_close_pair pair)
    (return rc)
""")

case("uring_connect.cancel_pending", 38, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let op (call uring_submit_connect loop cfd "127.0.0.1" port
                (const u64 8121) (const i64 0)))
    (if (ne (call loop_backend loop) (const u32 3))
      (do
        (assert_eq_i64 op (const i64 -1))
        (call tcp_close cfd)
        (call tcp_close lfd)
        (return (call enosys)))
      (do))
    (assert_true (gt op (const i64 0)))
    (let dl0 (call io_uring_dead_letters loop))
    (let rc (call op_cancel_ex loop op))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop op)
    (let p0 (call poll loop (const i64 0)))
    (call wait_uring_pending_zero loop)
    (assert_true (ge (call io_uring_dead_letters loop) (add dl0 (const u64 1))))
    (call assert_no_completion_for loop op)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call tcp_close cfd)
    (call tcp_close lfd)
    (return rc)
""")

case("uring_accept.cancel_pending", 38, 0, """
    (let lfd (call tcp_listen "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (cast wrap u32 (call tcp_local_port lfd)))
    (let cfd (call tcp_socket))
    (assert_true (gt cfd (const i64 0)))
    (let op (call uring_submit_accept loop lfd (const u64 8131) (const i64 0)))
    (if (ne (call loop_backend loop) (const u32 3))
      (do
        (assert_eq_i64 op (const i64 -1))
        (call tcp_close cfd)
        (call tcp_close lfd)
        (return (call enosys)))
      (do))
    (assert_true (gt op (const i64 0)))
    (let dl0 (call io_uring_dead_letters loop))
    (let rc (call op_cancel_ex loop op))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop op)
    (let p0 (call poll loop (const i64 0)))
    (assert_true (call tcp_connect_start cfd "127.0.0.1" port))
    (call wait_uring_pending_zero loop)
    (assert_true (ge (call io_uring_dead_letters loop) (add dl0 (const u64 1))))
    (call assert_no_completion_for loop op)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call tcp_close cfd)
    (call tcp_close lfd)
    (return rc)
""")

case("uring_timeout.cancel_pending", 38, 0, """
    (let op (call submit_timeout loop (const u64 20) (const u64 8141)))
    (if (ne (call loop_backend loop) (const u32 3))
      (do
        (assert_eq_i64 op (const i64 -1))
        (let e (call errno))
        (assert_eq_i64 e (call enosys))
        (return e))
      (do))
    (assert_true (gt op (const i64 0)))
    (let dl0 (call io_uring_dead_letters loop))
    (let rc (call op_cancel_ex loop op))
    (assert_eq_i64 rc (const i64 0))
    (call assert_cancelled_fields loop op)
    (call wait_uring_pending_zero loop)
    (assert_true (ge (call io_uring_dead_letters loop) (add dl0 (const u64 1))))
    (call assert_no_completion_for loop op)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (return rc)
""")

case("uring_read.close_pending", 38, 0, """
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let buf (bytes.new (const u64 32)))
    (assert_true (gt buf (const i64 0)))
    (assert_true (bytes.set_len buf (const u64 32)))
    (let op (call submit_read loop rfd buf (const u64 32)
                (const u64 18446744073709551615) (const u64 8151) (const i64 0)))
    (if (ne (call loop_backend loop) (const u32 3))
      (do
        (assert_eq_i64 op (const i64 -1))
        (let e (call errno))
        (assert_eq_i64 e (call enosys))
        (bytes.free buf)
        (call pipe_close_pair pair)
        (return e))
      (do))
    (assert_true (gt op (const i64 0)))
    (let dl0 (call io_uring_dead_letters loop))
    (let fds_mid (call count_fds))
    (let rc (call close_fd_pending loop rfd))
    (assert_eq_i64 rc (const i64 0))
    (assert_eq_u32 (call op_state loop op) (const u32 3))
    (assert_eq_i64 (call op_result loop op) (const i64 -1))
    (assert_eq_i64 (call op_error loop op) (call err_cancelled))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call count_fds) (sub fds_mid (const u64 1)))
    (let p0 (call poll loop (const i64 0)))
    (call wait_uring_pending_zero loop)
    (assert_true (ge (call io_uring_dead_letters loop) (add dl0 (const u64 1))))
    (call assert_no_completion_for loop op)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (bytes.free buf)
    (call pipe_close_pair pair)
    (return rc)
""")


def make_source():
    n = len(CASE_SPECS)
    funcs = []
    for idx, (_name, _ep, _ur, body) in enumerate(CASE_SPECS):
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
        cep = "\n".join(f"      (const i64 {CASE_SPECS[j][1]})" for j in idxs)
        cur = "\n".join(f"      (const i64 {CASE_SPECS[j][2]})" for j in idxs)
        cfn = "\n".join(f"      (fnref c_{j})" for j in idxs)
        m = len(idxs)
        base = idxs[0]
        chunk_blocks.append(f'''    (let names_{ci} (array string
{cname}))
    (let ep_{ci} (array i64
{cep}))
    (let ur_{ci} (array i64
{cur}))
    (let runners_{ci} (array (fn (params i64) (ret i64) (effects io alloc abort))
{cfn}))
    (let count_{ci} (const u64 {m}))
    (let i_{ci} (const u64 0))
    (while (lt i_{ci} count_{ci}) (do
      (let idx_{ci} (add (const u64 {base}) i_{ci}))
      (if (and (ge idx_{ci} cstart) (lt idx_{ci} cend))
        (do
          (let name_{ci} (with-slice names_{ci} 0 {m} s1_{ci}
            (with-index s1_{ci} i_{ci} r1_{ci} (deref r1_{ci}) "")))
          (let epx_{ci} (with-slice ep_{ci} 0 {m} s2_{ci}
            (with-index s2_{ci} i_{ci} r2_{ci} (deref r2_{ci}) (const i64 0))))
          (let urx_{ci} (with-slice ur_{ci} 0 {m} s3_{ci}
            (with-index s3_{ci} i_{ci} r3_{ci} (deref r3_{ci}) (const i64 0))))
          (let expected_{ci} (select (eq backend (const u32 3)) urx_{ci} epx_{ci}))
          (let fds0_{ci} (call count_fds))
          (let got_{ci} (with-slice runners_{ci} 0 {m} s4_{ci}
            (with-index s4_{ci} i_{ci} r4_{ci}
              (call.fn (deref r4_{ci}) loop)
              (const i64 0))))
          (assert_eq_i64 got_{ci} expected_{ci})
          (assert_eq_u64 (call count_fds) fds0_{ci})
          (assert_eq_u64 (call op_pending_count loop) (const u64 0))
          (assert_eq_i64 (call timer_count loop) (const i64 0))
          (assert_eq_u64 (call completion_count loop) (const u64 0))
          (call println_string
            (call concat "CANCEL_PASS case="
              (call concat name_{ci}
                (call concat " errno=" (str.from_i64 got_{ci})))))
          (set passed (add passed (const u64 1))))
        (do))
      (set i_{ci} (add i_{ci} (const u64 1)))))
''')
    table_blocks = "\n".join(chunk_blocks)

    source = f'''(anl 1
  (module anio_cancel_semantics_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_free loop_backend loop_fallback_error
          loop_provider_requested loop_shutdown poll ready_count ready_op
          ready_token timer_start timer_stop timer_cancel timer_count
          op_begin op_finish op_cancel op_cancel_ex op_state op_result op_error
          op_pending_count completion_count completion_op completion_result
          completion_error clear_completions err_timeout err_cancelled
          cancel_fd close_fd_pending
          add_fd remove_fd event_read event_write
          submit_read submit_write submit_timeout
          io_uring_dead_letters io_uring_pending_requests))
  (import "{ANIO_URING}"
    (only (submit_connect uring_submit_connect)
          (submit_accept uring_submit_accept)))
  (import "{ANIO_OP_TCP}"
    (only submit_connect submit_accept submit_recv submit_send op_data cancel))
  (import "{ANIO_TCP}"
    (only (socket_v4 tcp_socket) (listen_v4 tcp_listen)
          (local_port tcp_local_port) (connect_start tcp_connect_start)
          (send tcp_send) (recv tcp_recv) (close tcp_close)
          (cancel_pending tcp_cancel_pending)
          (close_pending tcp_close_pending) (last_errno tcp_last_errno)))
  (import "{ANIO_UDP}"
    (only (listen_new_v4 udp_listen) (local_port udp_local_port)
          (connect_peer udp_connect) (send udp_send) (recv udp_recv)
          (close udp_close) (cancel_pending udp_cancel_pending)
          (close_pending udp_close_pending)))
  (import "{ANIO_PIPE}"
    (only (create pipe_create) (read_fd pipe_read_fd)
          (write_fd pipe_write_fd) (read pipe_read) (write pipe_write)
          (close_pair pipe_close_pair) (cancel_pending pipe_cancel_pending)
          (cancel_pending_pair pipe_cancel_pending_pair)
          (close_pending pipe_close_pending_pair)))
  (import "std/os.anl" (only errno set_errno))
  (import "std/errno.anl"
    (only einval ebadf enoent ealready ecanceled enosys))
  (import "std/env.anl" (only (get env_get)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl"
    (only line_count concat println_string is_empty
          (parse_u64_or str_parse_u64_or)))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn reset_errno
    (params) (ret unit) (effects io)
    (let prev (call set_errno (const i64 0)))
    (return (const unit)))

  (fn count_fds
    (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn wait_op_done
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (assert_true (ne (call op_state loop op) (const u32 1)))
    (return (const unit)))

  (fn wait_uring_pending_zero
    (params (loop i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (gt (call io_uring_pending_requests loop) (const u64 0))
                (lt tries (const u64 400))) (do
      (let p (call poll loop (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 (call io_uring_pending_requests loop) (const u64 0))
    (return (const unit)))

  (fn assert_cancelled_fields
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (assert_eq_u32 (call op_state loop op) (const u32 3))
    (assert_eq_i64 (call op_result loop op) (const i64 -1))
    (assert_eq_i64 (call op_error loop op) (call err_cancelled))
    (assert_eq_i64 (call op_error loop op) (const i64 125))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (return (const unit)))

  (fn assert_no_completion_for
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let cc (call completion_count loop))
    (let i (const u64 0))
    (while (lt i cc) (do
      (assert_true (ne (call completion_op loop i) op))
      (set i (add i (const u64 1)))))
    (let rc (call ready_count loop))
    (let j (const u64 0))
    (while (lt j (cast wrap u64 rc)) (do
      (assert_true (ne (call ready_op loop j) op))
      (assert_true (ne (call ready_token loop j) (cast wrap u64 op)))
      (set j (add j (const u64 1)))))
    (return (const unit)))

  (fn establish_pair
    (params (loop i64) (lfd i64) (cfd i64) (port u32) (tok u64))
    (ret i64) (effects io alloc abort)
    (let oa (call submit_accept loop lfd (add tok (const u64 1)) (const i64 5000)))
    (assert_true (gt oa (const i64 0)))
    (let oc (call submit_connect loop cfd "127.0.0.1" port tok (const i64 5000)))
    (assert_true (gt oc (const i64 0)))
    (call wait_op_done loop oa)
    (call wait_op_done loop oc)
    (assert_eq_i64 (call op_error loop oa) (const i64 0))
    (assert_eq_i64 (call op_error loop oc) (const i64 0))
    (let srv (call op_result loop oa))
    (assert_true (gt srv (const i64 0)))
    (let clr (call clear_completions loop))
    (return srv))

{chr(10).join(funcs)}
  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let mode (call env_get "CANCEL_TEST_MODE"))
    (let req (select (str.eq mode "epoll") (const u32 1) (const u32 3)))
    (let loop (call loop_new_with_backend req))
    (assert_true (gt loop (const i64 0)))
    (let backend (call loop_backend loop))
    (let fb (call loop_fallback_error loop))
    (let pref (call loop_provider_requested loop))
    (if (str.eq mode "epoll")
      (do
        (assert_eq_u32 backend (const u32 1))
        (assert_eq_u32 pref (const u32 1))
        (assert_eq_i64 fb (const i64 0)))
      (do
        (assert_eq_u32 pref (const u32 3))
        (if (str.eq mode "disabled")
          (do
            (assert_eq_u32 backend (const u32 1))
            (assert_eq_i64 fb (call enosys)))
          (do
            (if (eq backend (const u32 3))
              (do (assert_eq_i64 fb (const i64 0)))
              (do
                (assert_eq_u32 backend (const u32 1))
                (assert_eq_i64 fb (call enosys))))))))
    (let total (const u64 {n}))
    (let cstart (call str_parse_u64_or
                   (call env_get "CANCEL_CHUNK_START") (const u64 0)))
    (let cend (call str_parse_u64_or
                 (call env_get "CANCEL_CHUNK_END") total))
    (if (gt cend total) (do (set cend total)) (do))
    (if (gt cstart cend) (do (set cstart cend)) (do))
    (if (eq cstart (const u64 0))
      (do
        (call println_string
          (call concat "CANCEL_BACKEND actual="
            (call concat (str.from_u64 (cast wrap u64 backend))
              (call concat " fallback_errno=" (str.from_i64 fb))))))
      (do))
    (let passed (const u64 0))
{table_blocks}
    (assert_eq_u64 passed (sub cend cstart))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call loop_free loop)
    (if (eq cend total)
      (do
        (call println_string
          (call concat "CANCEL_SEMANTICS_OK cases="
            (str.from_u64 (cast wrap u64 total)))))
      (do))
    (return (const u32 0))))
'''
    return source.replace("(assert_", "(call assert_")


def base_env():
    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    for key in ("ANIO_BACKEND", "ANIO_IO_URING_DISABLE",
                "ANIO_IO_URING_OPT_DISABLE", "ANIO_IO_URING_FILE_DISABLE",
                "CANCEL_TEST_MODE", "CANCEL_CHUNK_START", "CANCEL_CHUNK_END"):
        env.pop(key, None)
    return env


# The interpreter caps a run at a fixed evaluation step budget. Epoll and
# disabled loops fit 11 cases per process; io_uring's poll/harvest path is
# instruction-heavy, so its chunks are smaller to stay under that budget while
# still running every case in both interpreter and native modes.
CHUNK_SIZE = 11
URING_CHUNK_SIZE = 4


def chunk_ranges(mode):
    n = len(CASE_SPECS)
    size = URING_CHUNK_SIZE if mode == "uring" else CHUNK_SIZE
    return [(start, min(start + size, n))
            for start in range(0, n, size)]


def expected_for(backend, fb):
    lines = [f"CANCEL_BACKEND actual={backend} fallback_errno={fb}"]
    for name, ep_errno, ur_errno, _body in CASE_SPECS:
        err = ur_errno if backend == 3 else ep_errno
        lines.append(f"CANCEL_PASS case={name} errno={err}")
    lines.append(f"CANCEL_SEMANTICS_OK cases={len(CASE_SPECS)}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_backend(stage, out):
    text = out.decode("utf-8")
    first = text.splitlines()[0] if text else ""
    parts = first.split()
    if len(parts) != 3 or parts[0] != "CANCEL_BACKEND" \
            or not parts[1].startswith("actual=") \
            or not parts[2].startswith("fallback_errno="):
        fail(f"{stage}: malformed CANCEL_BACKEND line: {first!r}", out)
    return int(parts[1][7:]), int(parts[2][15:])


def validate_output(stage, out, backend, fb, mode):
    expected = expected_for(backend, fb)
    if out != expected:
        fail(f"{stage} output mismatch",
             f"expected:\n{expected.decode('utf-8', 'replace')}\n"
             f"actual:\n{out.decode('utf-8', 'replace')}")
    if mode == "epoll":
        if (backend, fb) != (1, 0):
            fail(f"{stage}: epoll scenario backend={backend} fb={fb}", out)
    elif mode == "disabled":
        if (backend, fb) != (1, 38):
            fail(f"{stage}: disabled scenario backend={backend} fb={fb}", out)
    else:
        if backend == 3:
            if fb != 0:
                fail(f"{stage}: io_uring fallback errno {fb}", out)
        elif backend == 1:
            if fb != 38:
                fail(f"{stage}: io_uring fallback backend=1 errno={fb}", out)
        else:
            fail(f"{stage}: unexpected backend {backend}", out)
    for line in out.decode("utf-8").splitlines():
        if line.startswith("CANCEL_PASS "):
            parts = line.split()
            if len(parts) != 3 or not parts[1].startswith("case=") \
                    or not parts[2].startswith("errno="):
                fail(f"{stage}: malformed CANCEL_PASS line: {line!r}", out)
            name = parts[1][5:]
            if "." not in name:
                fail(f"{stage}: malformed case name: {line!r}", out)
            int(parts[2][6:])
        elif line.startswith("CANCEL_BACKEND "):
            pass
        elif line == f"CANCEL_SEMANTICS_OK cases={len(CASE_SPECS)}":
            pass
        else:
            fail(f"{stage}: unexpected output line: {line!r}", out)
    return out


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_TCP, ANIO_UDP, ANIO_PIPE, ANIO_OP_TCP):
        if not path.exists():
            fail(f"anio module missing at {path}")

    env_base = base_env()
    scenarios = [
        ("epoll", {"CANCEL_TEST_MODE": "epoll"}),
        ("uring", {"CANCEL_TEST_MODE": "uring"}),
        ("disabled", {"CANCEL_TEST_MODE": "disabled",
                      "ANIO_IO_URING_DISABLE": "1"}),
    ]

    with tempfile.TemporaryDirectory(prefix="anio-cancel-semantics-") as td:
        src = Path(td) / "anio_cancel_semantics_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        exe = Path(td) / "anio_cancel_semantics_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO), env=env_base,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)

        core_lines_by_scenario = {}
        mode_outputs = {}
        for mode, extra in scenarios:
            ranges = chunk_ranges(mode)
            iout = b""
            nout = b""
            sanout = b""
            for cstart, cend in ranges:
                env = dict(env_base)
                env.update(extra)
                env["CANCEL_CHUNK_START"] = str(cstart)
                env["CANCEL_CHUNK_END"] = str(cend)
                stage = f"{mode}[{cstart}:{cend}]"
                interp = subprocess.run(
                    [str(ANLANG), "run", str(src)],
                    cwd=str(REPO), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                check_clean(f"interpreter[{stage}]", interp)
                piece_i = normalize_interp(interp.stdout)
                if not piece_i and cend > cstart:
                    fail(f"interpreter[{stage}] produced no output")
                for line in piece_i.decode("utf-8").splitlines():
                    if not (line.startswith("CANCEL_PASS ")
                            or line.startswith("CANCEL_BACKEND ")
                            or line.startswith("CANCEL_SEMANTICS_OK ")):
                        fail(f"interpreter[{stage}]: unexpected line "
                             f"{line!r}", piece_i)
                iout += piece_i

                native = subprocess.run(
                    [str(exe)],
                    cwd=str(REPO), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                check_clean(f"native[{stage}]", native)
                piece_n = native.stdout
                for line in piece_n.decode("utf-8").splitlines():
                    if not (line.startswith("CANCEL_PASS ")
                            or line.startswith("CANCEL_BACKEND ")
                            or line.startswith("CANCEL_SEMANTICS_OK ")):
                        fail(f"native[{stage}]: unexpected line {line!r}",
                             piece_n)
                if piece_n != piece_i:
                    fail(f"interpreter/native[{stage}] output mismatch",
                         f"interpreter:\n{piece_i.decode('utf-8', 'replace')}\n"
                         f"native:\n{piece_n.decode('utf-8', 'replace')}")
                nout += piece_n

                if libasan:
                    san_env = dict(env)
                    san_env["LD_PRELOAD"] = libasan
                    san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
                    san = subprocess.run(
                        [str(exe)],
                        cwd=str(REPO), env=san_env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    )
                    check_clean(f"native asan[{stage}]", san)
                    check_no_sanitizer(f"native asan[{stage}]", san)
                    if san.stdout != piece_n:
                        fail(f"sanitizer[{stage}] output mismatch",
                             san.stdout)
                    sanout += san.stdout

            ib, ifb = parse_backend(f"interpreter[{mode}]", iout)
            validate_output(f"interpreter[{mode}]", iout, ib, ifb, mode)
            nb, nfb = parse_backend(f"native[{mode}]", nout)
            validate_output(f"native[{mode}]", nout, nb, nfb, mode)
            if libasan and sanout != nout:
                fail(f"sanitizer[{mode}] combined output mismatch", sanout)
            mode_outputs[mode] = nout
            core_lines_by_scenario[mode] = [
                line for line in nout.decode("utf-8").splitlines()
                if line.startswith("CANCEL_PASS case=")
                and not line.startswith("CANCEL_PASS case=uring_")
            ]
            print(f"scenario {mode}: backend={nb} fallback_errno={nfb} "
                  f"cases={len(CASE_SPECS)} chunks={len(ranges)} "
                  f"interpreter==native")

            if libasan:
                pass

        if not (core_lines_by_scenario["epoll"]
                == core_lines_by_scenario["uring"]
                == core_lines_by_scenario["disabled"]):
            fail("backend-parity mismatch in core cancellation cases",
                 "\n".join(f"{k}: {v}" for k, v in
                           core_lines_by_scenario.items()))

        print("sanitizer check:",
              "LSan/ASan preload" if libasan else "libasan not found (skipped)")
        print("cancel output (interpreter == native, core lines cross-backend):")
        sys.stdout.write(mode_outputs["uring"].decode("utf-8"))

    print(f"anio cancel semantics smoke ok "
          f"(interpreter + native, scenarios={len(scenarios)}, "
          f"cases={len(CASE_SPECS)})")


if __name__ == "__main__":
    main()
