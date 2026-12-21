#!/usr/bin/env python3
"""Smoke-test AnLang anio UDP connected datagram helpers.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes.

Run from the repository root:
    python3 tests/anio_udp_smoke.py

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
ANIO_UDP = REPO / "src" / "anio_udp.anl"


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
    anio_udp = str(ANIO_UDP)
    source = f'''(anl 1
  (module anio_udp_smoke)
  (import "{anio}" (only loop_new loop_free add_fd remove_fd poll
                          ready_count ready_token ready_events
                          event_read event_write event_error))
  (import "{anio_udp}" (only socket_v4 listen_new_v4 bind_v4 local_port
                              connect_peer set_reuseaddr send recv close
                              last_errno))
  (import "std/errno.anl" (only eagain))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_string))
  (import "std/io.anl" (only println_i64))
  (import "std/string.anl" (only println_string is_empty length))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let fd_a (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (let fd_b (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt fd_a (const i64 0)))
    (assert_true (gt fd_b (const i64 0)))
    (let port_a_i (call local_port fd_a))
    (let port_b_i (call local_port fd_b))
    (assert_true (gt port_a_i (const i64 0)))
    (assert_true (gt port_b_i (const i64 0)))
    (assert_false (eq port_a_i port_b_i))
    (let port_a (cast wrap u32 port_a_i))
    (let port_b (cast wrap u32 port_b_i))

    (assert_true (call connect_peer fd_a "127.0.0.1" port_b))
    (assert_true (call connect_peer fd_b "127.0.0.1" port_a))
    (assert_eq_i64 (call local_port fd_a) port_a_i)
    (assert_eq_i64 (call local_port fd_b) port_b_i)

    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_true (call add_fd loop fd_a (call event_write) (const u64 1)))
    (assert_true (call add_fd loop fd_b (call event_read) (const u64 2)))

    ; Wait for a write-ready event on fd_a before sending.
    (let writable (const bool false))
    (let attempts (const u64 0))
    (let n (const i64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (while (and (not writable) (lt attempts (const u64 40))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (eq tok (const u64 1))
              (do (set writable (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts (add attempts (const u64 1)))))
    (assert_true writable)

    ; Non-blocking receive on an empty socket reports EAGAIN.
    (assert_true (call is_empty (call recv fd_b (const u64 64))))
    (assert_eq_i64 (call last_errno) (call eagain))

    ; Send "ping" from fd_a, retrying after bounded poll on EAGAIN.
    (let sent (const i64 -1))
    (let send_tries (const u64 0))
    (while (and (lt sent (const i64 0)) (lt send_tries (const u64 200))) (do
      (set sent (call send fd_a "ping"))
      (if (lt sent (const i64 0))
        (do
          (assert_eq_i64 (call last_errno) (call eagain))
          (set n (call poll loop (const i64 50))))
        (do))
      (set send_tries (add send_tries (const u64 1)))))
    (assert_eq_i64 sent (const i64 4))

    (let got_ping (const bool false))
    (let attempts2 (const u64 0))
    (while (and (not got_ping) (lt attempts2 (const u64 40))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 2)) (not got_ping))
              (do
                (let got (call recv fd_b (const u64 64)))
                (if (not (call is_empty got))
                  (do
                    (assert_eq_string got "ping")
                    (assert_eq_u64 (call length got) (const u64 4))
                    (set got_ping (const bool true)))
                  (do
                    (assert_eq_i64 (call last_errno) (call eagain)))))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts2 (add attempts2 (const u64 1)))))
    (assert_true got_ping)

    ; Reply "pong" from fd_b after re-registering for write/read events.
    (assert_true (call remove_fd loop fd_a))
    (assert_true (call remove_fd loop fd_b))
    (assert_true (call add_fd loop fd_b (call event_write) (const u64 3)))
    (assert_true (call add_fd loop fd_a (call event_read) (const u64 4)))

    (let writable2 (const bool false))
    (let attempts3 (const u64 0))
    (while (and (not writable2) (lt attempts3 (const u64 40))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (eq tok (const u64 3))
              (do (set writable2 (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts3 (add attempts3 (const u64 1)))))
    (assert_true writable2)

    (let sent2 (const i64 -1))
    (let send_tries2 (const u64 0))
    (while (and (lt sent2 (const i64 0)) (lt send_tries2 (const u64 200))) (do
      (set sent2 (call send fd_b "pong"))
      (if (lt sent2 (const i64 0))
        (do
          (assert_eq_i64 (call last_errno) (call eagain))
          (set n (call poll loop (const i64 50))))
        (do))
      (set send_tries2 (add send_tries2 (const u64 1)))))
    (assert_eq_i64 sent2 (const i64 4))

    (let got_pong (const bool false))
    (let attempts4 (const u64 0))
    (while (and (not got_pong) (lt attempts4 (const u64 40))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 4)) (not got_pong))
              (do
                (let got2 (call recv fd_a (const u64 64)))
                (if (not (call is_empty got2))
                  (do
                    (assert_eq_string got2 "pong")
                    (assert_eq_u64 (call length got2) (const u64 4))
                    (set got_pong (const bool true)))
                  (do
                    (assert_eq_i64 (call last_errno) (call eagain)))))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts4 (add attempts4 (const u64 1)))))
    (assert_true got_pong)

    ; Helper failure path: invalid bind address returns -1.
    (assert_eq_i64 (call listen_new_v4 "not-an-ip" (const u32 0)) (const i64 -1))

    (assert_true (call remove_fd loop fd_a))
    (assert_true (call remove_fd loop fd_b))
    (call close fd_a)
    (call close fd_b)
    (call loop_free loop)
    (call println_string "anio udp smoke ok")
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
    if not ANIO_UDP.exists():
        fail(f"anio udp module missing at {ANIO_UDP}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-udp-") as td:
        src = Path(td) / "anio_udp_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio udp smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_udp_smoke"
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
        if b"anio udp smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

    print("anio udp smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
