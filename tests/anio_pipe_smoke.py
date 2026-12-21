#!/usr/bin/env python3
"""Smoke-test AnLang anio non-blocking pipe helpers.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes.

Run from the repository root:
    python3 tests/anio_pipe_smoke.py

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
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"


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


def make_source():
    anio = str(ANIO)
    anio_pipe = str(ANIO_PIPE)
    source = f'''(anl 1
  (module anio_pipe_smoke)
  (import "{anio}" (only loop_new loop_free add_fd remove_fd poll
                          ready_count ready_token
                          event_read event_write event_error))
  (import "{anio_pipe}" (only create read_fd write_fd read write close
                               close_pair set_nonblock last_errno))
  (import "std/os.anl" (only (fcntl os_fcntl) (f_getfl os_f_getfl)
                             fd_get_cloexec))
  (import "std/errno.anl" (only eagain ebadf))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_string))
  (import "std/string.anl" (only println_string is_empty length repeat))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let pair (call create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call read_fd pair))
    (let wfd (call write_fd pair))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (gt wfd (const i64 0)))
    (assert_false (eq rfd wfd))

    ; Both ends are close-on-exec and non-blocking (set_nonblock is idempotent).
    (assert_true (call set_nonblock rfd))
    (assert_true (call set_nonblock wfd))
    (let cflags_r (call fd_get_cloexec rfd))
    (let cflags_w (call fd_get_cloexec wfd))
    (assert_true (ne (band (cast wrap u64 cflags_r) (const u64 1)) (const u64 0)))
    (assert_true (ne (band (cast wrap u64 cflags_w) (const u64 1)) (const u64 0)))
    (let fl_r (call os_fcntl rfd (call os_f_getfl) (const i64 0)))
    (let fl_w (call os_fcntl wfd (call os_f_getfl) (const i64 0)))
    (assert_true (ge fl_r (const i64 0)))
    (assert_true (ge fl_w (const i64 0)))
    (assert_true (ne (band (cast wrap u64 fl_r) (const u64 2048)) (const u64 0)))
    (assert_true (ne (band (cast wrap u64 fl_w) (const u64 2048)) (const u64 0)))

    ; Reading an empty non-blocking pipe reports EAGAIN without blocking.
    (assert_true (call is_empty (call read rfd (const u64 64))))
    (assert_eq_i64 (call last_errno) (call eagain))

    ; Drive the read end through the anio loop.
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 7)))
    (assert_false (call add_fd loop rfd (call event_read) (const u64 0)))
    (assert_false (call add_fd loop (const i64 -1) (call event_read) (const u64 8)))
    (assert_false (call add_fd loop (const i64 2147483647)
                                (call event_read) (const u64 9)))
    (let n0 (call poll loop (const i64 0)))
    (assert_eq_i64 n0 (const i64 0))

    (assert_eq_i64 (call write wfd "pipe payload") (const i64 12))
    (let got (const bool false))
    (let attempts (const u64 0))
    (let n (const i64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (while (and (not got) (lt attempts (const u64 40))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 7)) (not got))
              (do
                (let payload (call read rfd (const u64 64)))
                (assert_eq_string payload "pipe payload")
                (assert_eq_u64 (call length payload) (const u64 12))
                (set got (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts (add attempts (const u64 1)))))
    (assert_true got)

    ; Pipe is drained again: non-blocking read reports EAGAIN.
    (assert_true (call is_empty (call read rfd (const u64 64))))
    (assert_eq_i64 (call last_errno) (call eagain))

    ; Backpressure: a large write fills the pipe, returns a short count,
    ; and the next write returns 0 with EAGAIN instead of blocking.
    (let pair2 (call create))
    (assert_true (gt pair2 (const i64 0)))
    (let rfd2 (call read_fd pair2))
    (let wfd2 (call write_fd pair2))
    (let big (call repeat "01234567" (const u64 262144)))
    (let big_len (call length big))
    (assert_eq_u64 big_len (const u64 2097152))
    (let w1 (call write wfd2 big))
    (assert_true (gt w1 (const i64 0)))
    (assert_true (lt w1 (cast wrap i64 big_len)))
    (let w2 (call write wfd2 big))
    (assert_eq_i64 w2 (const i64 0))
    (assert_eq_i64 (call last_errno) (call eagain))
    (call close_pair pair2)

    ; Invalid handles/fds are rejected.
    (assert_eq_i64 (call read_fd (const i64 -1)) (const i64 -1))
    (assert_eq_i64 (call read_fd (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call write_fd (const i64 -1)) (const i64 -1))
    (assert_eq_i64 (call write_fd (const i64 0)) (const i64 -1))
    (call close_pair (const i64 -1))
    (call close_pair (const i64 0))
    (assert_false (call set_nonblock (const i64 -1)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (assert_true (call is_empty (call read (const i64 2147483647) (const u64 64))))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (assert_eq_i64 (call write (const i64 2147483647) "x") (const i64 -1))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (assert_false (call set_nonblock (const i64 2147483647)))
    (assert_eq_i64 (call last_errno) (call ebadf))

    (assert_true (call remove_fd loop rfd))
    (call close_pair pair)
    (call loop_free loop)

    ; Closed pipe fds are rejected with EBADF.
    (assert_true (call is_empty (call read rfd (const u64 64))))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (assert_eq_i64 (call write wfd "x") (const i64 -1))
    (assert_eq_i64 (call last_errno) (call ebadf))

    (call println_string "anio pipe smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")
    if not ANIO_PIPE.exists():
        fail(f"anio pipe module missing at {ANIO_PIPE}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-pipe-") as td:
        src = Path(td) / "anio_pipe_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio pipe smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_pipe_smoke"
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
        if b"anio pipe smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

    print("anio pipe smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
