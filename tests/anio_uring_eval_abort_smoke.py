#!/usr/bin/env python3
"""Regression smoke test for the io_uring/interpreter EVAL abort.

Root cause (documented in docs/LOOP_STATE.md): the loop's ``poll`` expired
pending operations *before* harvesting I/O completions. In interpreter mode a
single poll iteration can take longer than a short operation deadline, so an
already-arrived DNS response in the io_uring completion queue (or epoll
readiness queue) was discarded and replaced by ``err_timeout()`` (110); the
DNS cache smoke test then tripped its ``op_error == 0`` assertion, which the
AnLang runtime reports as ``E_CONTROL_FLOW [EVAL] ... program aborted``.

This test deterministically reproduces that race without relying on machine
speed: a UDP DNS mock queues the reply, the program sleeps past the operation
deadline, and then calls ``poll(loop, 0)`` once. Both epoll and io_uring must
deliver the already-ready completion instead of expiring the operation. The
silent-peer case still asserts that a genuinely missing reply completes with
``err_timeout() == 110``.

Runs interpreter and native modes against both Linux backends (epoll and
io_uring, with the documented epoll fallback marker when io_uring is
unavailable).
"""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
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
ANIO_DNS = REPO / "src" / "anio_dns.anl"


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
        fail(f"{stage} failed rc={proc.returncode}",
             proc.stdout + proc.stderr)
    combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    low = combined.lower()
    if "warning" in low or "error" in low:
        fail(f"{stage} emitted diagnostics:\n{combined}")


def _parse_qname(data):
    off = 12
    labels = []
    while off < len(data):
        ln = data[off]
        if ln == 0:
            off += 1
            break
        if ln & 0xC0:
            break
        lab = data[off + 1:off + 1 + ln]
        if len(lab) != ln:
            return None, 0, 0
        labels.append(lab.decode("ascii", "replace").lower())
        off += 1 + ln
    if off + 4 > len(data):
        return None, 0, 0
    qtype = struct.unpack(">H", data[off:off + 2])[0]
    return ".".join(labels), qtype, off


def _response(question, qid, rdata):
    header = struct.pack(">HHHHHH", qid, 0x8180, 1, 1, 0, 0)
    answer = (b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, len(rdata))
              + rdata)
    return header + question + answer


class MockDNS(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.stop_evt = threading.Event()
        self.queries = 0
        self.replied = threading.Event()

    def run(self):
        while not self.stop_evt.is_set():
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 12:
                continue
            qid = struct.unpack(">H", data[0:2])[0]
            qname, _qtype, off = _parse_qname(data)
            if qname is None:
                continue
            self.queries += 1
            question = data[12:off + 4]
            reply = _response(question, qid, bytes([192, 0, 2, 42]))
            try:
                self.sock.sendto(reply, addr)
                self.replied.set()
            except OSError:
                pass

    def stop(self):
        self.stop_evt.set()
        try:
            self.sock.close()
        except OSError:
            pass


class SilentDNS(threading.Thread):
    """UDP peer that drops every query to exercise real deadline expiry."""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.stop_evt = threading.Event()
        self.queries = 0

    def run(self):
        while not self.stop_evt.is_set():
            try:
                data, _addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if data:
                self.queries += 1

    def stop(self):
        self.stop_evt.set()
        try:
            self.sock.close()
        except OSError:
            pass


SOURCE_TEMPLATE = r'''(anl 1
  (module anio_uring_eval_abort_smoke)
  (import "@ANIO@" (only loop_new loop_free poll op_state op_result op_error
                          op_pending_count clear_completions loop_backend))
  (import "@ANIO_DNS@" (only submit_query take_result result_free qtype_a
                              kind_query result_answer_ipv4))
  (import "std/testing.anl" (only assert_true assert_eq_i64 assert_eq_u64
                                   assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only println_string))
  (import "std/io.anl" (only println_i64))
  (import "std/time.anl" (only sleep_ms))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let back (call loop_backend loop))
    (if (eq back (const u32 3))
      (do (call println_string "backend=3"))
      (do (call println_string "backend=1")))

    ; Deadline already elapsed, but the DNS reply is sitting in the socket:
    ; harvesting the ready completion must win over op deadline expiry.
    (let op (call submit_query loop "127.0.0.1" (const u32 @PORT@)
               "race.test" (call qtype_a) (const u64 901) (const i64 20)))
    (assert_true (gt op (const i64 0)))
    (call sleep_ms (const u64 80))
    (assert_eq_u32 (call op_state loop op) (const u32 1))
    (let p (call poll loop (const i64 0)))
    (assert_true (ge p (const i64 0)))
    (assert_eq_u32 (call op_state loop op) (const u32 2))
    (assert_eq_i64 (call op_error loop op) (const i64 0))
    (let r (call take_result loop op))
    (assert_true (gt r (const i64 0)))
    (assert_eq_string (call result_answer_ipv4 r (const u64 0)) "192.0.2.42")
    (call result_free r)
    (let cl0 (call clear_completions loop))

    ; No reply at all: the operation must still expire with err_timeout()=110.
    (let ts (call submit_query loop "127.0.0.1" (const u32 @SILENT_PORT@)
               "slow.test" (call qtype_a) (const u64 902) (const i64 20)))
    (assert_true (gt ts (const i64 0)))
    (call sleep_ms (const u64 80))
    (let p2 (call poll loop (const i64 0)))
    (assert_true (ge p2 (const i64 0)))
    (assert_eq_u32 (call op_state loop ts) (const u32 2))
    (assert_eq_i64 (call op_error loop ts) (const i64 110))
    (assert_eq_i64 (call op_result loop ts) (const i64 0))
    (assert_eq_i64 (call take_result loop ts) (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (let cl1 (call clear_completions loop))
    (call loop_free loop)
    (call println_string "anio uring eval abort smoke ok")
    (return (const u32 0))))
'''


def make_source(port, silent_port):
    return (
        SOURCE_TEMPLATE
        .replace("@ANIO@", str(ANIO))
        .replace("@ANIO_DNS@", str(ANIO_DNS))
        .replace("@PORT@", str(port))
        .replace("@SILENT_PORT@", str(silent_port))
        .replace("(assert_", "(call assert_")
    )


def run_checked(stage, cmd, env):
    proc = subprocess.run(
        cmd,
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    check_clean(stage, proc)
    return proc


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")

    base_env = os.environ.copy()
    old_inc = base_env.get("ANLANG_INCLUDE_PATH", "")
    base_env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    base_env.pop("ANIO_IO_URING_DISABLE", None)

    mock = MockDNS()
    silent = SilentDNS()
    mock.start()
    silent.start()
    try:
        with tempfile.TemporaryDirectory(prefix="anio-uring-eval-abort-") as td:
            src = Path(td) / "anio_uring_eval_abort_smoke.anl"
            src.write_text(make_source(mock.port, silent.port),
                           encoding="utf-8")
            exe = Path(td) / "anio_uring_eval_abort_smoke"
            run_checked(
                "native build",
                [str(ANLANG), "build", str(src), "-o", str(exe)],
                base_env,
            )
            if not exe.exists():
                fail("native build did not produce executable")

            active_backends = []
            for backend in ("epoll", "io_uring"):
                for mode, cmd in (
                    ("interpreter", [str(ANLANG), "run", str(src)]),
                    ("native", [str(exe)]),
                ):
                    env = base_env.copy()
                    env["ANIO_BACKEND"] = backend
                    proc = run_checked(f"{backend}/{mode}", cmd, env)
                    out = proc.stdout.decode("utf-8", "replace")
                    if "anio uring eval abort smoke ok" not in out:
                        fail(f"{backend}/{mode} missing success marker",
                             proc.stdout + proc.stderr)
                    if backend == "epoll":
                        if "backend=1" not in out:
                            fail("epoll backend expected id 1", proc.stdout)
                        active_backends.append(1)
                    else:
                        if "backend=3" in out:
                            active_backends.append(3)
                        elif "SKIP io_uring unavailable" in out:
                            active_backends.append(1)
                        else:
                            fail("io_uring run neither used backend 3 nor "
                                 "reported skip", proc.stdout + proc.stderr)
    finally:
        mock.stop()
        mock.join(timeout=1.0)
        silent.stop()
        silent.join(timeout=1.0)

    uniq = sorted(set(active_backends))
    print(
        "anio uring eval abort smoke ok "
        f"(interpreter + native, backends={uniq}, backend runs={active_backends}, "
        f"mock queries={mock.queries}, silent queries={silent.queries})"
    )


if __name__ == "__main__":
    main()
