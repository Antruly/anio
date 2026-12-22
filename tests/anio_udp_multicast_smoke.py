#!/usr/bin/env python3
"""Smoke-test anio UDP IPv4 multicast join/leave, TTL/loopback and loopback I/O.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes, requires identical
line-by-line output, and runs an AddressSanitizer/LeakSanitizer native pass
when libasan is available.

Covers:
  - real IP_ADD_MEMBERSHIP/IP_DROP_MEMBERSHIP join/leave via std.os with
    duplicate join (`EADDRINUSE`) and leave non-member (`EADDRNOTAVAIL`)
    negatives;
  - real loopback group send/receive through a bound receiver joined on
    127.0.0.1 and a sender with multicast loopback enabled, plus loopback
    disabled suppression and source port reporting;
  - IP_MULTICAST_TTL/IP_MULTICAST_LOOP set and readback, range validation,
    and state preservation after failed calls;
  - negative validation: 224.0.0.0/4 group range, interface IPv4 syntax,
    invalid destination port, unbound socket, invalid/closed fd, and state
    preservation on failure;
  - fd leak check via /proc/self/fd.

Raw markers:
    UDP_MULTICAST_PASS case=<name>
    UDP_MULTICAST_OK

Run from the repository root:
    python3 tests/anio_udp_multicast_smoke.py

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


def make_source():
    anio = str(ANIO)
    anio_udp = str(ANIO_UDP)
    source = f'''(anl 1
  (module anio_udp_multicast_smoke)
  (import "{anio}" (only loop_new loop_free add_fd remove_fd poll
                          ready_count ready_token ready_events
                          event_read event_write event_error))
  (import "{anio_udp}" (only socket_v4 listen_new_v4 bind_v4 local_port
                              send close last_errno sendto recvfrom
                              recvfrom_peer_ip recvfrom_peer_port
                              set_membership_v4 join_membership_v4
                              leave_membership_v4 set_multicast_ttl
                              set_multicast_loop get_multicast_ttl
                              get_multicast_loop))
  (import "std/os.anl" (only (set_errno reset_os_errno)))
  (import "std/errno.anl" (only eagain ebadf einval eaddrinuse eaddrnotavail))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_string))
  (import "std/string.anl" (only println_string is_empty length line_count))
  (import "std/fs.anl" (only list_dir))

  (fn reset_errno
    (params) (ret unit) (effects io)
    (let prev (call reset_os_errno (const i64 0)))
    (return (const unit)))

  (fn count_fds
    (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn wait_readable
    (params (loop i64) (want u64) (max_polls u64)) (ret bool) (effects io alloc)
    (let ok (const bool false))
    (let tries (const u64 0))
    (while (and (not ok) (lt tries max_polls)) (do
      (let n (call poll loop (const i64 20)))
      (if (gt n (const i64 0))
        (do
          (let rc (call ready_count loop))
          (let idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (let tok (call ready_token loop idx))
            (if (eq tok want)
              (do (set ok (const bool true)))
              (do))
            (set idx (add idx (const u64 1)))))
          )
        (do))
      (set tries (add tries (const u64 1)))))
    (return ok))

  (fn expect_bad_group
    (params (fd i64) (g string)) (ret unit) (effects io alloc abort)
    (call reset_errno)
    (assert_false (call set_membership_v4 fd g "127.0.0.1" (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call join_membership_v4 fd g "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call leave_membership_v4 fd g "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call einval))
    (return (const unit)))

  (fn expect_bad_iface
    (params (fd i64) (iface string)) (ret unit) (effects io alloc abort)
    (call reset_errno)
    (assert_false (call set_membership_v4 fd "239.255.42.99" iface
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call join_membership_v4 fd "239.255.42.99" iface))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call leave_membership_v4 fd "239.255.42.99" iface))
    (assert_eq_i64 (call last_errno) (call einval))
    (return (const unit)))

  (fn expect_bad_fd
    (params (fd i64)) (ret unit) (effects io alloc abort)
    (call reset_errno)
    (assert_false (call set_membership_v4 fd "239.255.42.99" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call set_membership_v4 fd "239.255.42.99" "127.0.0.1"
                                          (const bool false)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call join_membership_v4 fd "239.255.42.99" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call leave_membership_v4 fd "239.255.42.99" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call set_multicast_ttl fd (const u32 4)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call set_multicast_loop fd (const bool true)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_eq_i64 (call get_multicast_ttl fd) (const i64 -1))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_eq_i64 (call get_multicast_loop fd) (const i64 -1))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (return (const unit)))

  ; --- join/leave membership incl. duplicate join/leave negatives ---

  (fn test_join_leave
    (params) (ret unit) (effects io alloc abort)
    (let j (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt j (const i64 0)))
    (call reset_errno)
    (assert_true (call join_membership_v4 j "239.255.42.99" "127.0.0.1"))
    (call reset_errno)
    (assert_false (call join_membership_v4 j "239.255.42.99" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call eaddrinuse))
    (call reset_errno)
    (assert_true (call leave_membership_v4 j "239.255.42.99" "127.0.0.1"))
    (call reset_errno)
    (assert_false (call leave_membership_v4 j "239.255.42.99" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call eaddrnotavail))
    (assert_true (call set_membership_v4 j "239.255.42.99" "127.0.0.1"
                                        (const bool true)))
    (assert_true (call set_membership_v4 j "239.255.42.99" "127.0.0.1"
                                        (const bool false)))
    (call close j)
    (call println_string "UDP_MULTICAST_PASS case=join_leave")
    (return (const unit)))

  ; --- TTL/loopback set + readback, range validation, state preservation ---

  (fn test_ttl_loop_readback
    (params) (ret unit) (effects io alloc abort)
    (let b (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt b (const i64 0)))
    (assert_true (call set_multicast_ttl b (const u32 7)))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 7))
    (call reset_errno)
    (assert_false (call set_multicast_ttl b (const u32 256)))
    (assert_eq_i64 (call last_errno) (call einval))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 7))
    (assert_true (call set_multicast_ttl b (const u32 0)))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 0))
    (assert_true (call set_multicast_ttl b (const u32 255)))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 255))
    (assert_true (call set_multicast_ttl b (const u32 4)))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 4))
    (assert_true (call set_multicast_loop b (const bool false)))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 0))
    (assert_true (call set_multicast_loop b (const bool true)))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 1))
    (assert_true (call set_multicast_loop b (const bool false)))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 0))
    ; Failed calls must not modify existing option state.
    (call expect_bad_group b "223.255.255.255")
    (call expect_bad_iface b "not-an-ip")
    (call reset_errno)
    (assert_false (call set_multicast_ttl b (const u32 1000)))
    (assert_eq_i64 (call last_errno) (call einval))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 4))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 0))
    (call close b)
    ; Invalid and unbound readback fds.
    (call expect_bad_fd (const i64 -1))
    (let u (call socket_v4))
    (assert_true (gt u (const i64 0)))
    (call reset_errno)
    (assert_eq_i64 (call get_multicast_ttl u) (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64 (call get_multicast_loop u) (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call close u)
    (let c (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt c (const i64 0)))
    (call close c)
    (call expect_bad_fd c)
    (call println_string "UDP_MULTICAST_PASS case=ttl_loop_readback")
    (return (const unit)))

  ; --- real loopback multicast send/recv ---

  (fn test_loopback_send_recv
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let r (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (let s (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt r (const i64 0)))
    (assert_true (gt s (const i64 0)))
    (let pr (call local_port r))
    (let ps (call local_port s))
    (assert_true (gt pr (const i64 0)))
    (assert_true (gt ps (const i64 0)))
    (assert_true (call join_membership_v4 r "239.255.42.99" "0.0.0.0"))
    (assert_true (call set_multicast_ttl s (const u32 4)))
    (assert_true (call set_multicast_loop s (const bool true)))
    (assert_eq_i64 (call get_multicast_ttl s) (const i64 4))
    (assert_eq_i64 (call get_multicast_loop s) (const i64 1))
    (assert_true (call add_fd loop r (call event_read) (const u64 31)))
    (assert_eq_i64
      (call sendto s "mcast-hello" "239.255.42.99" (cast wrap u32 pr))
      (const i64 11))
    (assert_true (call wait_readable loop (const u64 31) (const u64 50)))
    (let got (call recvfrom r (const u64 64)))
    (assert_eq_string got "mcast-hello")
    (assert_eq_i64 (call recvfrom_peer_port) ps)
    (assert_true (gt (call length (call recvfrom_peer_ip)) (const u64 0)))
    ; Loopback disabled: local receiver must not observe the datagram.
    (assert_true (call set_multicast_loop s (const bool false)))
    (assert_eq_i64 (call get_multicast_loop s) (const i64 0))
    (assert_eq_i64
      (call sendto s "mcast-noloop" "239.255.42.99" (cast wrap u32 pr))
      (const i64 12))
    (let n (call poll loop (const i64 60)))
    (assert_eq_i64 n (const i64 0))
    (call reset_errno)
    (assert_true (call is_empty (call recvfrom r (const u64 64))))
    (assert_eq_i64 (call last_errno) (call eagain))
    ; Re-enable loopback and confirm delivery still works.
    (assert_true (call set_multicast_loop s (const bool true)))
    (assert_eq_i64
      (call sendto s "again" "239.255.42.99" (cast wrap u32 pr))
      (const i64 5))
    (assert_true (call wait_readable loop (const u64 31) (const u64 50)))
    (assert_eq_string (call recvfrom r (const u64 64)) "again")
    (assert_true (call leave_membership_v4 r "239.255.42.99" "0.0.0.0"))
    (assert_true (call remove_fd loop r))
    (call close s)
    (call close r)
    (call loop_free loop)
    (call println_string "UDP_MULTICAST_PASS case=loopback_send_recv")
    (return (const unit)))

  ; --- negative validation: group/iface/port/unbound/fd ---

  (fn test_negative_validation
    (params) (ret unit) (effects io alloc abort)
    (let u (call socket_v4))
    (assert_true (gt u (const i64 0)))
    (assert_eq_i64 (call local_port u) (const i64 0))
    (call reset_errno)
    (assert_false (call set_membership_v4 u "239.255.42.99" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_membership_v4 u "239.255.42.99" "127.0.0.1"
                                          (const bool false)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call join_membership_v4 u "239.255.42.99" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call leave_membership_v4 u "239.255.42.99" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_multicast_ttl u (const u32 4)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_multicast_loop u (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64 (call get_multicast_ttl u) (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64 (call get_multicast_loop u) (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call close u)
    (let b (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt b (const i64 0)))
    (assert_true (call set_multicast_ttl b (const u32 11)))
    (assert_true (call set_multicast_loop b (const bool true)))
    (call expect_bad_group b "")
    (call expect_bad_group b "not-an-ip")
    (call expect_bad_group b "127.0.0.1")
    (call expect_bad_group b "223.255.255.255")
    (call expect_bad_group b "240.0.0.0")
    (call expect_bad_group b "300.1.2.3")
    (call expect_bad_group b "01.2.3.4")
    (call expect_bad_group b "239.255.42")
    (call expect_bad_iface b "")
    (call expect_bad_iface b "not-an-ip")
    (call expect_bad_iface b "300.0.0.1")
    (call expect_bad_iface b "01.2.3.4")
    (call expect_bad_iface b "127.0.0")
    ; Failed validation leaves existing option state untouched.
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 11))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 1))
    ; Invalid destination ports for multicast send.
    (call reset_errno)
    (assert_eq_i64
      (call sendto b "x" "239.255.42.99" (const u32 65536))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64
      (call sendto b "x" "239.255.42.99" (const u32 70000))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_multicast_ttl b (const u32 256)))
    (assert_eq_i64 (call last_errno) (call einval))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 11))
    (call expect_bad_fd (const i64 -1))
    (call close b)
    (call expect_bad_fd b)
    (call println_string "UDP_MULTICAST_PASS case=negative_validation")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (assert_true (call is_empty (call recvfrom_peer_ip)))
    (assert_eq_i64 (call recvfrom_peer_port) (const i64 -1))
    (let fds_before (call count_fds))
    (call test_join_leave)
    (call test_ttl_loop_readback)
    (call test_loopback_send_recv)
    (call test_negative_validation)
    (assert_eq_i64 (call listen_new_v4 "not-an-ip" (const u32 0))
                   (const i64 -1))
    (let fds_after (call count_fds))
    (assert_eq_u64 fds_after fds_before)
    (call println_string "UDP_MULTICAST_PASS case=fd_leak")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def expected_program_lines():
    return [
        "UDP_MULTICAST_PASS case=join_leave",
        "UDP_MULTICAST_PASS case=ttl_loop_readback",
        "UDP_MULTICAST_PASS case=loopback_send_recv",
        "UDP_MULTICAST_PASS case=negative_validation",
        "UDP_MULTICAST_PASS case=fd_leak",
    ]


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


def check_program_output(stage, out):
    expected = ("\n".join(expected_program_lines()) + "\n").encode("utf-8")
    if out != expected:
        fail(f"{stage} output mismatch",
             b"--- expected ---\n" + expected +
             b"--- actual ---\n" + out)


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")
    if not ANIO_UDP.exists():
        fail(f"anio udp module missing at {ANIO_UDP}")

    env = base_env()

    with tempfile.TemporaryDirectory(prefix="anio-udp-mcast-") as td:
        src = Path(td) / "anio_udp_multicast_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        iout = normalize_interp(interp.stdout)
        check_program_output("interpreter", iout)

        exe = Path(td) / "anio_udp_multicast_smoke"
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
        nout = native.stdout
        check_program_output("native", nout)
        if nout != iout:
            fail("interpreter/native output mismatch",
                 b"--- interpreter ---\n" + iout +
                 b"--- native ---\n" + nout)

        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        sanitizer_done = False
        if libasan:
            san_env = dict(env)
            san_env["LD_PRELOAD"] = libasan
            san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
            san = subprocess.run(
                [str(exe)],
                cwd=str(REPO),
                env=san_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if san.stdout != nout:
                fail("sanitizer run output mismatch",
                     b"--- native ---\n" + nout +
                     b"--- asan ---\n" + san.stdout)
            sanitizer_done = True

        sys.stdout.write(iout.decode("utf-8"))
        print("UDP_MULTICAST_PASS case=interpreter_native_parity")
        if sanitizer_done:
            print("UDP_MULTICAST_PASS case=sanitizer")
        else:
            print("UDP_MULTICAST_SKIP case=sanitizer reason=libasan_not_found")
        print("UDP_MULTICAST_OK")


if __name__ == "__main__":
    main()
