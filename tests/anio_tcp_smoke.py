#!/usr/bin/env python3
"""Smoke-test AnLang anio TCP stream helpers and loop fd registration.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes.

Run from the repository root:
    python3 tests/anio_tcp_smoke.py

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
    anio_tcp = str(ANIO_TCP)
    source = f'''(anl 1
  (module anio_tcp_smoke)
  (import "{anio}" (only loop_new loop_free add_fd remove_fd poll
                          ready_count ready_token ready_events
                          event_read event_write event_error))
  (import "{anio_tcp}" (only socket_v4 listen_v4 local_port accept
                              connect_start send recv shutdown_write
                              close last_errno))
  (import "std/os.anl" (only socket_error errno))
  (import "std/errno.anl" (only eagain einprogress))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/io.anl" (only println_i64))
  (import "std/string.anl" (only println_string is_empty))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let listener (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt listener (const i64 0)))
    (let port_i (call local_port listener))
    (assert_true (gt port_i (const i64 0)))
    (let port (cast wrap u32 port_i))
    (let client (call socket_v4))
    (assert_true (gt client (const i64 0)))
    (assert_true (call connect_start client "127.0.0.1" port))
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_true (call add_fd loop listener (call event_read) (const u64 1)))
    (assert_true (call add_fd loop client (call event_write) (const u64 2)))
    (assert_false (call add_fd loop client (const u32 1) (const u64 0)))

    (let writable (const bool false))
    (let accepted (const bool false))
    (let server (const i64 -1))
    (let attempts (const u64 0))
    (let n (const i64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (let s (const i64 -1))
    (let am (const bool false))
    (let tries (const u64 0))
    (while (and (lt attempts (const u64 200)) (not (and writable accepted))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (eq tok (const u64 2))
              (do
                (assert_eq_i64 (call socket_error client) (const i64 0))
                (assert_true (call remove_fd loop client))
                (set writable (const bool true)))
              (do))
            (if (eq tok (const u64 1))
              (do
                (set am (const bool true))
                (set tries (const u64 0))
                (while (and am (lt tries (const u64 64))) (do
                  (set s (call accept listener))
                  (if (gt s (const i64 0))
                    (do
                      (if (not accepted)
                        (do
                          (assert_true (call add_fd loop s (call event_read) (const u64 3)))
                          (set server s)
                          (set accepted (const bool true)))
                        (do (call close s))))
                    (do
                      (assert_eq_i64 (call last_errno) (call eagain))
                      (set am (const bool false))))
                  (set tries (add tries (const u64 1))))))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts (add attempts (const u64 1)))))
    (assert_true (lt attempts (const u64 200)))
    (assert_true writable)
    (assert_true accepted)
    (assert_true (gt server (const i64 0)))

    (assert_eq_i64 (call send client "hello") (const i64 5))
    (let got_hello (const bool false))
    (let attempts2 (const u64 0))
    (while (and (not got_hello) (lt attempts2 (const u64 200))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 3)) (not got_hello))
              (do
                (let server_data (call recv server (const u64 64)))
                (assert_eq_string server_data "hello")
                (set got_hello (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts2 (add attempts2 (const u64 1)))))
    (assert_true got_hello)

    (assert_eq_i64 (call send server "ok") (const i64 2))
    (assert_true (call add_fd loop client (call event_read) (const u64 4)))
    (let got_ok (const bool false))
    (let attempts3 (const u64 0))
    (while (and (not got_ok) (lt attempts3 (const u64 200))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 4)) (not got_ok))
              (do
                (let client_data (call recv client (const u64 64)))
                (assert_eq_string client_data "ok")
                (set got_ok (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts3 (add attempts3 (const u64 1)))))
    (assert_true got_ok)

    (assert_true (call shutdown_write client))
    (assert_true (call remove_fd loop listener))
    (assert_true (call remove_fd loop client))
    (assert_true (call remove_fd loop server))
    (call close server)
    (call close client)
    (call close listener)
    (call loop_free loop)
    (assert_eq_i64 (call einprogress) (const i64 115))
    (call println_string "anio tcp smoke ok")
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
    if not ANIO_TCP.exists():
        fail(f"anio tcp module missing at {ANIO_TCP}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-tcp-") as td:
        src = Path(td) / "anio_tcp_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio tcp smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_tcp_smoke"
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
        if b"anio tcp smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

    print("anio tcp smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
