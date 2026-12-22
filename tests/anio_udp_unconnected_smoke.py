#!/usr/bin/env python3
"""Smoke-test anio UDP connected regression and unconnected/multicast slice.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes, requires identical
line-by-line output, and runs an AddressSanitizer/LeakSanitizer native pass
when libasan is available.

Covers:
  - connected UDP regression (bind_v4, connect_peer, send/recv, EAGAIN and
    loop add_fd/poll readiness);
  - unconnected sendto/recvfrom without connect, including auto-bind of an
    unbound sender, EAGAIN on an empty receiver and loop readiness wakeup;
  - recvfrom source IPv4/port reporting via recvfrom_peer_ip/peer_port for
    bound and auto-bound senders;
  - one unconnected socket sending to multiple destination ports;
  - multicast join/leave and multicast TTL/loopback setting/readback via the
    AnLangCode std.os IPPROTO_IP primitives, including real loopback group
    send/receive;
  - invalid/closed fds (EBADF), unbound sockets (EINVAL), invalid address,
    non-multicast group and out-of-range port/TTL (EINVAL);
  - fd leak check via /proc/self/fd.

Raw markers:
    UDP_UNCONN_PASS case=<name>
    UDP_UNCONN_OK

Run from the repository root:
    python3 tests/anio_udp_unconnected_smoke.py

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
  (module anio_udp_unconnected_smoke)
  (import "{anio}" (only loop_new loop_free add_fd remove_fd poll
                          ready_count ready_token ready_events
                          event_read event_write event_error))
  (import "{anio_udp}" (only socket_v4 listen_new_v4 bind_v4 local_port
                              connect_peer set_reuseaddr send recv close
                              last_errno sendto recvfrom recvfrom_peer_ip
                              recvfrom_peer_port set_membership_v4
                              join_membership_v4 leave_membership_v4
                              set_multicast_ttl set_multicast_loop
                              get_multicast_ttl get_multicast_loop))
  (import "std/os.anl" (only (set_errno reset_os_errno)))
  (import "std/errno.anl" (only eagain ebadf einval))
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

  ; --- connected UDP regression (existing API/semantics unchanged) ---

  (fn test_connected
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let fa (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (let fb (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt fa (const i64 0)))
    (assert_true (gt fb (const i64 0)))
    (let pa (call local_port fa))
    (let pb (call local_port fb))
    (assert_true (gt pa (const i64 0)))
    (assert_true (gt pb (const i64 0)))
    (assert_false (eq pa pb))
    (assert_true (call connect_peer fa "127.0.0.1" (cast wrap u32 pb)))
    (assert_true (call connect_peer fb "127.0.0.1" (cast wrap u32 pa)))
    (assert_true (call add_fd loop fb (call event_read) (const u64 2)))
    (call reset_errno)
    (assert_true (call is_empty (call recv fb (const u64 64))))
    (assert_eq_i64 (call last_errno) (call eagain))
    (assert_eq_i64 (call send fa "cping") (const i64 5))
    (assert_true (call wait_readable loop (const u64 2) (const u64 50)))
    (let got (call recv fb (const u64 64)))
    (assert_eq_string got "cping")
    (assert_eq_u64 (call length got) (const u64 5))
    (assert_true (call remove_fd loop fb))
    (call close fa)
    (call close fb)
    (call loop_free loop)
    (call println_string "UDP_UNCONN_PASS case=connected_regression")
    (return (const unit)))

  ; --- unconnected sendto/recvfrom without connect ---

  (fn test_unconnected
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let fr (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt fr (const i64 0)))
    (let pr (call local_port fr))
    (assert_true (gt pr (const i64 0)))
    (let fs (call socket_v4))
    (assert_true (gt fs (const i64 0)))
    ; Not bound and not connected yet: no local port.
    (assert_eq_i64 (call local_port fs) (const i64 0))
    (assert_true (call add_fd loop fr (call event_read) (const u64 10)))
    (call reset_errno)
    (assert_true (call is_empty (call recvfrom fr (const u64 64))))
    (assert_eq_i64 (call last_errno) (call eagain))
    (assert_eq_i64
      (call sendto fs "hello-unconn" "127.0.0.1" (cast wrap u32 pr))
      (const i64 12))
    ; sendto auto-bound the unconnected socket to an ephemeral port.
    (let fs_port (call local_port fs))
    (assert_true (gt fs_port (const i64 0)))
    (assert_true (call wait_readable loop (const u64 10) (const u64 50)))
    (let got (call recvfrom fr (const u64 64)))
    (assert_eq_string got "hello-unconn")
    (assert_eq_u64 (call length got) (const u64 12))
    (assert_eq_string (call recvfrom_peer_ip) "127.0.0.1")
    (assert_eq_i64 (call recvfrom_peer_port) fs_port)
    (assert_true (call remove_fd loop fr))
    (call close fs)
    (call close fr)
    (call loop_free loop)
    (call println_string "UDP_UNCONN_PASS case=unconnected_sendto_recvfrom")
    (return (const unit)))

  ; --- recvfrom source address/port correctness ---

  (fn test_source_addr
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let fa (call socket_v4))
    (assert_true (gt fa (const i64 0)))
    (assert_true (call bind_v4 fa "127.0.0.1" (const u32 0)))
    (let pa (call local_port fa))
    (assert_true (gt pa (const i64 0)))
    (let fb (call socket_v4))
    (assert_true (gt fb (const i64 0)))
    (let fr (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt fr (const i64 0)))
    (let pr (call local_port fr))
    (assert_true (gt pr (const i64 0)))
    (assert_true (call add_fd loop fr (call event_read) (const u64 11)))
    (assert_eq_i64
      (call sendto fa "src-check" "127.0.0.1" (cast wrap u32 pr))
      (const i64 9))
    (assert_true (call wait_readable loop (const u64 11) (const u64 50)))
    (let g1 (call recvfrom fr (const u64 64)))
    (assert_eq_string g1 "src-check")
    (assert_eq_string (call recvfrom_peer_ip) "127.0.0.1")
    (assert_eq_i64 (call recvfrom_peer_port) pa)
    ; Second, auto-bound sender must update peer source port.
    (assert_eq_i64
      (call sendto fb "second" "127.0.0.1" (cast wrap u32 pr))
      (const i64 6))
    (let pb (call local_port fb))
    (assert_true (gt pb (const i64 0)))
    (assert_false (eq pa pb))
    (assert_true (call wait_readable loop (const u64 11) (const u64 50)))
    (let g2 (call recvfrom fr (const u64 64)))
    (assert_eq_string g2 "second")
    (assert_eq_string (call recvfrom_peer_ip) "127.0.0.1")
    (assert_eq_i64 (call recvfrom_peer_port) pb)
    (assert_true (call remove_fd loop fr))
    (call close fa)
    (call close fb)
    (call close fr)
    (call loop_free loop)
    (call println_string "UDP_UNCONN_PASS case=recvfrom_source_addr")
    (return (const unit)))

  ; --- one unconnected socket sending to multiple destinations ---

  (fn test_multiple_destinations
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let fa (call socket_v4))
    (let fb (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (let fc (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt fa (const i64 0)))
    (assert_true (gt fb (const i64 0)))
    (assert_true (gt fc (const i64 0)))
    (let pb (call local_port fb))
    (let pc (call local_port fc))
    (assert_true (gt pb (const i64 0)))
    (assert_true (gt pc (const i64 0)))
    (assert_false (eq pb pc))
    (assert_true (call add_fd loop fb (call event_read) (const u64 20)))
    (assert_true (call add_fd loop fc (call event_read) (const u64 21)))
    (assert_eq_i64
      (call sendto fa "to-b" "127.0.0.1" (cast wrap u32 pb))
      (const i64 4))
    (assert_eq_i64
      (call sendto fa "to-c" "127.0.0.1" (cast wrap u32 pc))
      (const i64 4))
    (let pa (call local_port fa))
    (assert_true (gt pa (const i64 0)))
    (assert_true (call wait_readable loop (const u64 20) (const u64 50)))
    (let gb (call recvfrom fb (const u64 64)))
    (assert_eq_string gb "to-b")
    (assert_eq_i64 (call recvfrom_peer_port) pa)
    (assert_true (call wait_readable loop (const u64 21) (const u64 50)))
    (let gc (call recvfrom fc (const u64 64)))
    (assert_eq_string gc "to-c")
    (assert_eq_i64 (call recvfrom_peer_port) pa)
    (assert_eq_string (call recvfrom_peer_ip) "127.0.0.1")
    (assert_true (call remove_fd loop fb))
    (assert_true (call remove_fd loop fc))
    (call close fa)
    (call close fb)
    (call close fc)
    (call loop_free loop)
    (call println_string "UDP_UNCONN_PASS case=multiple_destinations")
    (return (const unit)))

  ; --- negative cases: invalid/closed fds ---

  (fn test_negative_invalid_fd
    (params) (ret unit) (effects io alloc abort)
    (call reset_errno)
    (assert_eq_i64
      (call sendto (const i64 -1) "x" "127.0.0.1" (const u32 1234))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (let s (call socket_v4))
    (assert_true (gt s (const i64 0)))
    (call close s)
    (call reset_errno)
    (assert_eq_i64
      (call sendto s "x" "127.0.0.1" (const u32 1234))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_true (call is_empty (call recvfrom (const i64 -1) (const u64 64))))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (let s2 (call socket_v4))
    (assert_true (gt s2 (const i64 0)))
    (call close s2)
    (call reset_errno)
    (assert_true (call is_empty (call recvfrom s2 (const u64 64))))
    (assert_eq_i64 (call last_errno) (call ebadf))
    ; multicast setters reject invalid and closed fds with EBADF
    (call reset_errno)
    (assert_false (call set_membership_v4 (const i64 -1) "239.1.2.3"
                                          "127.0.0.1" (const bool true)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call join_membership_v4 (const i64 -1) "239.1.2.3"
                                            "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call leave_membership_v4 (const i64 -1) "239.1.2.3"
                                             "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call set_multicast_ttl (const i64 -1) (const u32 4)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call reset_errno)
    (assert_false (call set_multicast_loop (const i64 -1) (const bool true)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (let sb (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt sb (const i64 0)))
    (call close sb)
    (call reset_errno)
    (assert_false (call set_membership_v4 sb "239.1.2.3" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call ebadf))
    (call println_string "UDP_UNCONN_PASS case=negative_invalid_fd")
    (return (const unit)))

  ; --- negative cases: unbound socket rejection ---

  (fn test_negative_unbound
    (params) (ret unit) (effects io alloc abort)
    (let u (call socket_v4))
    (assert_true (gt u (const i64 0)))
    (assert_eq_i64 (call local_port u) (const i64 0))
    (call reset_errno)
    (assert_false (call set_membership_v4 u "239.1.2.3" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_membership_v4 u "239.1.2.3" "127.0.0.1"
                                          (const bool false)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call join_membership_v4 u "239.1.2.3" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call leave_membership_v4 u "239.1.2.3" "127.0.0.1"))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_multicast_ttl u (const u32 4)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_multicast_loop u (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call close u)
    (call println_string "UDP_UNCONN_PASS case=negative_unbound")
    (return (const unit)))

  ; --- negative cases: invalid/out-of-range addresses and options ---

  (fn test_negative_bad_addr
    (params) (ret unit) (effects io alloc abort)
    (let s (call socket_v4))
    (assert_true (gt s (const i64 0)))
    (call reset_errno)
    (assert_eq_i64
      (call sendto s "x" "not-an-ip" (const u32 1234))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64
      (call sendto s "x" "127.0.0.1" (const u32 70000))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64
      (call sendto s "x" "127.0.0.1" (const u32 65536))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_eq_i64
      (call sendto s "x" "300.1.2.3" (const u32 1234))
      (const i64 -1))
    (assert_eq_i64 (call last_errno) (call einval))
    (let b (call listen_new_v4 "127.0.0.1" (const u32 0)))
    (assert_true (gt b (const i64 0)))
    (call reset_errno)
    (assert_false (call set_membership_v4 b "not-an-ip" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_membership_v4 b "127.0.0.1" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_membership_v4 b "300.1.2.3" "127.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_membership_v4 b "239.1.2.3" "not-an-ip"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_membership_v4 b "239.1.2.3" "300.0.0.1"
                                          (const bool true)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call reset_errno)
    (assert_false (call set_multicast_ttl b (const u32 256)))
    (assert_eq_i64 (call last_errno) (call einval))
    (call close s)
    (call close b)
    (call println_string "UDP_UNCONN_PASS case=negative_bad_addr")
    (return (const unit)))

  ; --- multicast join/leave, TTL/loopback and real loopback delivery ---

  (fn test_multicast_boundary
    (params) (ret unit) (effects io alloc abort)
    (let b (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt b (const i64 0)))
    (assert_true (call set_membership_v4 b "239.1.2.3" "127.0.0.1"
                                         (const bool true)))
    (assert_true (call set_membership_v4 b "239.1.2.3" "127.0.0.1"
                                         (const bool false)))
    (assert_true (call join_membership_v4 b "239.1.2.3" "127.0.0.1"))
    (assert_true (call leave_membership_v4 b "239.1.2.3" "127.0.0.1"))
    (assert_true (call set_multicast_ttl b (const u32 4)))
    (assert_eq_i64 (call get_multicast_ttl b) (const i64 4))
    (assert_true (call set_multicast_loop b (const bool true)))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 1))
    (assert_true (call set_multicast_loop b (const bool false)))
    (assert_eq_i64 (call get_multicast_loop b) (const i64 0))
    (call close b)
    (call println_string "UDP_UNCONN_PASS case=multicast_boundary")

    ; real join/leave pair
    (let j (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt j (const i64 0)))
    (assert_true (call join_membership_v4 j "239.1.2.3" "127.0.0.1"))
    (assert_true (call leave_membership_v4 j "239.1.2.3" "127.0.0.1"))
    (call close j)
    (call println_string "UDP_UNCONN_PASS case=multicast_join_leave")

    ; real loopback multicast send/recv
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let r (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (let s (call listen_new_v4 "0.0.0.0" (const u32 0)))
    (assert_true (gt r (const i64 0)))
    (assert_true (gt s (const i64 0)))
    (let pr (call local_port r))
    (assert_true (gt pr (const i64 0)))
    (assert_true (call join_membership_v4 r "239.1.2.3" "0.0.0.0"))
    (assert_true (call set_multicast_loop s (const bool true)))
    (assert_true (call set_multicast_ttl s (const u32 4)))
    (assert_true (call add_fd loop r (call event_read) (const u64 30)))
    (assert_eq_i64
      (call sendto s "mloop" "239.1.2.3" (cast wrap u32 pr))
      (const i64 5))
    (assert_true (call wait_readable loop (const u64 30) (const u64 50)))
    (let got (call recvfrom r (const u64 64)))
    (assert_eq_string got "mloop")
    (assert_true (call leave_membership_v4 r "239.1.2.3" "0.0.0.0"))
    (assert_true (call remove_fd loop r))
    (call close s)
    (call close r)
    (call loop_free loop)
    (call println_string "UDP_UNCONN_PASS case=multicast_loopback")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    ; No recvfrom has succeeded yet: peer source state starts empty/-1.
    (assert_true (call is_empty (call recvfrom_peer_ip)))
    (assert_eq_i64 (call recvfrom_peer_port) (const i64 -1))
    (let fds_before (call count_fds))
    (call test_connected)
    (call test_unconnected)
    (call test_source_addr)
    (call test_multiple_destinations)
    (call test_negative_invalid_fd)
    (call test_negative_unbound)
    (call test_negative_bad_addr)
    (call test_multicast_boundary)
    ; listen_new_v4 must close its fd on bind failure.
    (assert_eq_i64 (call listen_new_v4 "not-an-ip" (const u32 0))
                   (const i64 -1))
    (let fds_after (call count_fds))
    (assert_eq_u64 fds_after fds_before)
    (call println_string "UDP_UNCONN_PASS case=fd_leak")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def expected_program_lines():
    return [
        "UDP_UNCONN_PASS case=connected_regression",
        "UDP_UNCONN_PASS case=unconnected_sendto_recvfrom",
        "UDP_UNCONN_PASS case=recvfrom_source_addr",
        "UDP_UNCONN_PASS case=multiple_destinations",
        "UDP_UNCONN_PASS case=negative_invalid_fd",
        "UDP_UNCONN_PASS case=negative_unbound",
        "UDP_UNCONN_PASS case=negative_bad_addr",
        "UDP_UNCONN_PASS case=multicast_boundary",
        "UDP_UNCONN_PASS case=multicast_join_leave",
        "UDP_UNCONN_PASS case=multicast_loopback",
        "UDP_UNCONN_PASS case=fd_leak",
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

    with tempfile.TemporaryDirectory(prefix="anio-udp-unconn-") as td:
        src = Path(td) / "anio_udp_unconnected_smoke.anl"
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

        exe = Path(td) / "anio_udp_unconnected_smoke"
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
        print("UDP_UNCONN_PASS case=interpreter_native_parity")
        if sanitizer_done:
            print("UDP_UNCONN_PASS case=sanitizer")
        else:
            print("UDP_UNCONN_SKIP case=sanitizer reason=libasan_not_found")
        print("UDP_UNCONN_OK")


if __name__ == "__main__":
    main()
