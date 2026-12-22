#!/usr/bin/env python3
"""Smoke-test anio.dns DNS-over-TCP fallback and EDNS(0) support.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes against a local Python fake DNS server exposing UDP
and TCP on the same loopback port (plus a UDP-only port for connect-failure
checks). The same program is exercised on the epoll backend, the io_uring
backend and the `ANIO_IO_URING_DISABLE=1` epoll fallback path; interpreter and
native stdout must match line by line for each environment.

Coverage:
- TC=1 UDP response triggers a DNS-over-TCP retry to the same nameserver with
  the 2-byte big-endian length prefix, deadline-bounded connect/send/recv,
  response cap 65535, connection close and full answer parsing
- EDNS(0) request OPT record (default UDP payload 1232, configurable payload
  via build_query_edns/submit_query_edns/resolver_set_edns_payload) and
  response OPT parsing (payload/version/flags/DO and combined 12-bit
  extended rcode)
- resolver EDNS/TCP-fallback toggles, resolv.conf text defaults
- TCP timeout, connect failure, peer close, short/zero length prefix,
  truncated body and oversized query negative cases with stable error mapping
  through last_errno()/tcp_error_name()
- epoll / io_uring / ANIO_IO_URING_DISABLE=1 fallback and raw
  `DNS_TCP_PASS case=...` markers plus the final summary

Run from the repository root:
    python3 tests/anio_dns_tcp_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)

Output includes one `DNS_TCP_PASS case=<name>` line per covered case and the
final `DNS_TCP_OK` summary marker.
"""
import concurrent.futures
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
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
ANIO_DNS_TCP = REPO / "src" / "anio_dns_tcp.anl"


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


def _parse_query(data):
    if len(data) < 12:
        return None
    qid = struct.unpack(">H", data[0:2])[0]
    ar = struct.unpack(">H", data[10:12])[0]
    off = 12
    labels = []
    while off < len(data):
        ln = data[off]
        if ln == 0:
            off += 1
            break
        if ln & 0xC0:
            return None
        lab = data[off + 1:off + 1 + ln]
        if len(lab) != ln:
            return None
        labels.append(lab.decode("ascii", "replace").lower())
        off += 1 + ln
    if off + 4 > len(data):
        return None
    qtype = struct.unpack(">H", data[off:off + 2])[0]
    qend = off + 4
    info = {
        "qid": qid,
        "qname": ".".join(labels),
        "qtype": qtype,
        "question": data[12:qend],
        "arcount": ar,
        "edns_present": False,
        "edns_payload": 0,
        "edns_version": 0,
        "edns_do": False,
    }
    pos = qend
    for _ in range(ar):
        if pos >= len(data):
            break
        if data[pos] & 0xC0 == 0xC0:
            pos += 2
        else:
            while pos < len(data) and data[pos] != 0:
                pos += 1 + data[pos]
            if pos < len(data):
                pos += 1
        if pos + 10 > len(data):
            break
        rtype, rclass, ttl, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        if rtype == 41:
            info["edns_present"] = True
            info["edns_payload"] = rclass
            info["edns_version"] = (ttl >> 16) & 0xFF
            info["edns_do"] = bool(ttl & 0x8000)
        pos += rdlen
    return info


def _response(question, qid, flags, answers):
    header = struct.pack(">HHHHHH", qid, flags, 1, len(answers), 0, 0)
    body = b""
    for rtype, ttl, rdata in answers:
        body += b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, ttl, len(rdata)) + rdata
    return header + question + body


def _tc_response(question, qid):
    return struct.pack(">HHHHHH", qid, 0x8380, 1, 0, 0, 0) + question


def _opt_response(question, qid, flags, payload, ext_rcode, version=0, do=False):
    ttl = ((ext_rcode & 0xFF) << 24) | ((version & 0xFF) << 16)
    if do:
        ttl |= 0x8000
    header = struct.pack(">HHHHHH", qid, flags, 1, 0, 0, 1)
    opt = b"\x00" + struct.pack(">HHIH", 41, payload, ttl, 0)
    return header + question + opt


def _recv_exact(conn, n):
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


class FakeDNS(threading.Thread):
    """UDP + TCP fake nameserver sharing one loopback port."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop_evt = threading.Event()
        self.lock = threading.Lock()
        self.udp_counts = {}
        self.tcp_counts = {}
        self.edns_requests = []
        self.tcp_edns_requests = []
        self.disabled_edns_requests = []
        self.bad_frames = 0
        self.bad_frame_reasons = []
        self.tcp_accepts = 0

        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.udp.bind(("127.0.0.1", 0))
        self.port = self.udp.getsockname()[1]
        self.udp.settimeout(0.05)

        self.tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.tcp.bind(("127.0.0.1", self.port))
        self.tcp.listen(16)
        self.tcp.settimeout(0.05)

        self.tcp_thread = threading.Thread(target=self._tcp_loop, daemon=True)

    def _count(self, table, name):
        with self.lock:
            table[name] = table.get(name, 0) + 1

    def _record_edns(self, info, transport):
        rec = {
            "qname": info["qname"],
            "transport": transport,
            "arcount": info["arcount"],
            "present": info["edns_present"],
            "payload": info["edns_payload"],
            "version": info["edns_version"],
        }
        with self.lock:
            self.edns_requests.append(rec)
            if transport == "tcp":
                self.tcp_edns_requests.append(rec)
            if info["qname"] == "edns_disabled.test":
                self.disabled_edns_requests.append(rec)

    def run(self):
        self.tcp_thread.start()
        while not self.stop_evt.is_set():
            try:
                data, addr = self.udp.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle_udp(data, addr)
            except Exception:
                pass

    def _handle_udp(self, data, addr):
        info = _parse_query(data)
        if info is None:
            return
        qname = info["qname"]
        qid = info["qid"]
        question = info["question"]
        self._count(self.udp_counts, qname)
        self._record_edns(info, "udp")
        tc_names = (
            "tc.test",
            "tcp_timeout.test",
            "tcp_bad_prefix.test",
            "tcp_zero_length.test",
            "tcp_trunc_body.test",
            "tcp_peer_closed.test",
        )
        if qname in tc_names:
            self.udp.sendto(_tc_response(question, qid), addr)
            return
        if qname == "edns0.test":
            payload = info["edns_payload"] if info["edns_present"] else 0
            self.udp.sendto(
                _opt_response(question, qid, 0x8180, payload, 1), addr
            )
            return
        if qname == "edns0_ext.test":
            payload = info["edns_payload"] if info["edns_present"] else 0
            self.udp.sendto(
                _opt_response(question, qid, 0x8182, payload, 1), addr
            )
            return
        if qname == "edns0_do.test":
            payload = info["edns_payload"] if info["edns_present"] else 0
            self.udp.sendto(
                _opt_response(question, qid, 0x8180, payload, 0, do=True), addr
            )
            return
        self.udp.sendto(
            _response(question, qid, 0x8180,
                      [(1, 60, bytes([192, 0, 2, 7]))]),
            addr,
        )

    def _tcp_loop(self):
        while not self.stop_evt.is_set():
            try:
                conn, _addr = self.tcp.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.tcp_accepts += 1
            threading.Thread(
                target=self._handle_tcp, args=(conn,), daemon=True
            ).start()

    def _handle_tcp(self, conn):
        conn.settimeout(15.0)
        try:
            hdr = _recv_exact(conn, 2)
            if hdr is None:
                with self.lock:
                    self.bad_frames += 1
                    self.bad_frame_reasons.append("eof in length prefix")
                return
            n = struct.unpack(">H", hdr)[0]
            if n == 0:
                with self.lock:
                    self.bad_frames += 1
                    self.bad_frame_reasons.append("zero length prefix")
                return
            data = _recv_exact(conn, n)
            if data is None:
                with self.lock:
                    self.bad_frames += 1
                    self.bad_frame_reasons.append(f"eof in body len={n}")
                return
            info = _parse_query(data)
            if info is None:
                with self.lock:
                    self.bad_frames += 1
                    self.bad_frame_reasons.append(f"unparseable query len={n}")
                return
            qname = info["qname"]
            qid = info["qid"]
            question = info["question"]
            self._count(self.tcp_counts, qname)
            self._record_edns(info, "tcp")
            if qname == "tcp_timeout.test":
                # Hold the connection open silently until the client closes it
                # (after its deadline); never send a response or EOF early, so
                # a loaded interpreter cannot observe a peer close before its
                # deadline expires.
                conn.settimeout(10.0)
                try:
                    while conn.recv(4096):
                        pass
                except OSError:
                    pass
                return
            if qname == "tcp_bad_prefix.test":
                conn.sendall(b"\x00")
                return
            if qname == "tcp_zero_length.test":
                conn.sendall(b"\x00\x00")
                return
            if qname == "tcp_trunc_body.test":
                conn.sendall(struct.pack(">H", 12) + b"\x81\x80\x00")
                return
            if qname == "tcp_peer_closed.test":
                return
            if qname == "tc.test":
                resp = _response(
                    question, qid, 0x8180,
                    [(1, 90, bytes([192, 0, 2, 77]))],
                )
                conn.sendall(struct.pack(">H", len(resp)) + resp)
                return
            resp = _response(
                question, qid, 0x8180,
                [(1, 60, bytes([192, 0, 2, 7]))],
            )
            conn.sendall(struct.pack(">H", len(resp)) + resp)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self):
        self.stop_evt.set()
        for sock in (self.udp, self.tcp):
            try:
                sock.close()
            except OSError:
                pass


class UdpOnlyDNS(threading.Thread):
    """UDP-only nameserver (no TCP listener) answering TC=1."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop_evt = threading.Event()
        self.udp = None
        for _ in range(50):
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            udp.bind(("127.0.0.1", 0))
            port = udp.getsockname()[1]
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
                probe.close()
                self.udp = udp
                self.port = port
                break
            except OSError:
                probe.close()
                udp.close()
        if self.udp is None:
            raise RuntimeError("could not reserve a free UDP-only port")
        self.udp.settimeout(0.05)
        self.queries = 0

    def run(self):
        while not self.stop_evt.is_set():
            try:
                data, addr = self.udp.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            info = _parse_query(data)
            if info is None:
                continue
            self.queries += 1
            try:
                self.udp.sendto(
                    _tc_response(info["question"], info["qid"]), addr
                )
            except OSError:
                pass

    def stop(self):
        self.stop_evt.set()
        try:
            self.udp.close()
        except OSError:
            pass


SOURCE_TEMPLATE = r'''(anl 1
  (module anio_dns_tcp_smoke)
  (import "@ANIO@" (only loop_new loop_free poll op_state op_result op_error
                          op_kind op_pending_count completion_count
                          clear_completions err_timeout loop_backend
                          loop_provider_requested loop_fallback_error))
  (import "@ANIO_DNS@" (only
                          edns_default_payload edns_min_payload edns_max_payload
                          build_query build_query_edns parse_response result_free
                          result_id result_rcode result_extended_rcode
                          result_edns_present result_edns_payload
                          result_edns_version result_edns_ext_rcode
                          result_edns_flags result_edns_do result_truncated
                          result_question_name result_answer_count
                          result_answer_ipv4 result_answer_ttl
                          qtype_a kind_query submit_query_edns take_result
                          resolve resolve_with last_errno
                          resolver_new resolver_free resolver_set_attempts
                          resolver_set_timeout_ms resolver_parse_text
                          resolver_edns_enabled resolver_set_edns
                          resolver_edns_payload resolver_set_edns_payload
                          resolver_tcp_fallback resolver_set_tcp_fallback
                          tcp_max_response tcp_err_timeout tcp_err_protocol
                          tcp_err_closed tcp_err_too_large tcp_error_name
                          query_tcp))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only length byte_at repeat println_string))
  (import "std/io.anl" (only println_i64 println_u64 println_u32))
  (import "std/errno.anl" (only einval econnrefused enosys))
  (import "std/env.anl" (only (get env_get)))

  (fn print_pass
    (params (name string)) (ret unit) (effects io alloc)
    (call println_string (str.concat "DNS_TCP_PASS case=" name))
    (return (const unit)))

  (fn smoke_wait_op
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (let running (const bool true))
    (while (and running (lt tries (const u64 1000))) (do
      (if (eq (call op_state loop op) (const u32 1))
        (do
          (let p (call poll loop (const i64 200)))
          (assert_true (ge p (const i64 0)))
          (set tries (add tries (const u64 1))))
        (do (set running (const bool false))))))
    (assert_false running)
    (assert_eq_u32 (call op_state loop op) (const u32 2))
    (return (const unit)))

  (fn check_wire
    (params) (ret unit) (effects io alloc abort)
    (assert_eq_u32 (cast wrap u32 (call edns_default_payload)) (const u32 1232))
    (assert_eq_u32 (cast wrap u32 (call edns_min_payload)) (const u32 512))
    (assert_eq_u32 (cast wrap u32 (call edns_max_payload)) (const u32 65535))
    (let plain (call build_query (const u16 4660) "example.com" (call qtype_a)))
    (assert_eq_u64 (call length plain) (const u64 29))
    (assert_eq_u64 (cast wrap u64 (call byte_at plain (const u64 10))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at plain (const u64 11))) (const u64 0))
    (let qe (call build_query_edns (const u16 4660) "example.com"
                (call qtype_a) (call edns_default_payload)))
    (assert_eq_u64 (call length qe) (const u64 40))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 10))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 11))) (const u64 1))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 29))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 30))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 31))) (const u64 41))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 32))) (const u64 4))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 33))) (const u64 208))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 34))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 35))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 36))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 37))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 38))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qe (const u64 39))) (const u64 0))
    (let q512 (call build_query_edns (const u16 1) "example.com"
                  (call qtype_a) (const u16 512)))
    (assert_eq_u64 (call length q512) (const u64 40))
    (assert_eq_u64 (cast wrap u64 (call byte_at q512 (const u64 32))) (const u64 2))
    (assert_eq_u64 (cast wrap u64 (call byte_at q512 (const u64 33))) (const u64 0))
    (assert_eq_string (call build_query_edns (const u16 1) "example.com"
                        (call qtype_a) (const u16 511)) "")
    (assert_eq_string (call build_query_edns (const u16 1) "example.com"
                        (call qtype_a) (const u16 0)) "")
    (assert_eq_u64 (call tcp_max_response) (const u64 65535))
    (assert_eq_i64 (call tcp_err_timeout) (call err_timeout))
    (assert_eq_i64 (call tcp_err_protocol) (const i64 100101))
    (assert_eq_i64 (call tcp_err_closed) (const i64 100102))
    (assert_eq_i64 (call tcp_err_too_large) (const i64 100103))
    (assert_eq_string (call tcp_error_name (const i64 0)) "success")
    (assert_eq_string (call tcp_error_name (const i64 110)) "timeout")
    (assert_eq_string (call tcp_error_name (const i64 111)) "connection_refused")
    (assert_eq_string (call tcp_error_name (const i64 100101)) "tcp_protocol")
    (assert_eq_string (call tcp_error_name (const i64 100102)) "tcp_peer_closed")
    (assert_eq_string (call tcp_error_name (const i64 100103)) "tcp_response_too_large")
    (return (const unit)))

  (fn check_resolver_config
    (params (port u32)) (ret unit) (effects io alloc abort)
    (let r (call resolver_new "127.0.0.1" port))
    (assert_true (gt r (const i64 0)))
    (assert_true (call resolver_edns_enabled r))
    (assert_eq_u32 (cast wrap u32 (call resolver_edns_payload r)) (const u32 1232))
    (assert_true (call resolver_tcp_fallback r))
    (assert_true (call resolver_set_edns_payload r (const u16 1400)))
    (assert_eq_u32 (cast wrap u32 (call resolver_edns_payload r)) (const u32 1400))
    (assert_false (call resolver_set_edns_payload r (const u16 511)))
    (assert_eq_u32 (cast wrap u32 (call resolver_edns_payload r)) (const u32 1400))
    (assert_true (call resolver_set_edns r (const bool false)))
    (assert_false (call resolver_edns_enabled r))
    (assert_true (call resolver_set_edns r (const bool true)))
    (assert_true (call resolver_edns_enabled r))
    (assert_true (call resolver_set_tcp_fallback r (const bool false)))
    (assert_false (call resolver_tcp_fallback r))
    (assert_true (call resolver_set_tcp_fallback r (const bool true)))
    (assert_true (call resolver_tcp_fallback r))
    (assert_false (call resolver_set_edns (const i64 0) (const bool true)))
    (assert_false (call resolver_set_edns_payload (const i64 0) (const u16 1232)))
    (assert_false (call resolver_set_tcp_fallback (const i64 0) (const bool true)))
    (call resolver_free r)
    (let rt (call resolver_parse_text "nameserver 127.0.0.1\n"))
    (assert_true (gt rt (const i64 0)))
    (assert_true (call resolver_edns_enabled rt))
    (assert_eq_u32 (cast wrap u32 (call resolver_edns_payload rt)) (const u32 1232))
    (assert_true (call resolver_tcp_fallback rt))
    (call resolver_free rt)
    (return (const unit)))

  (fn check_edns_async
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    ; direct async EDNS query with custom payload; response echoes OPT payload
    ; and reports extended rcode 1<<4 | 0 = 16 across OPT + header rcode.
    (let op (call submit_query_edns loop "127.0.0.1" port "edns0.test"
                (call qtype_a) (const u64 900) (const i64 20000)
                (const u16 1400)))
    (assert_true (gt op (const i64 0)))
    (assert_eq_u32 (call op_kind loop op) (call kind_query))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call smoke_wait_op loop op)
    (assert_eq_i64 (call op_error loop op) (const i64 0))
    (let r (call take_result loop op))
    (assert_true (gt r (const i64 0)))
    (assert_eq_u64 (call result_rcode r) (const u64 16))
    (assert_eq_u64 (call result_extended_rcode r) (const u64 16))
    (assert_eq_u64 (call result_edns_ext_rcode r) (const u64 1))
    (assert_true (call result_edns_present r))
    (assert_eq_u64 (call result_edns_payload r) (const u64 1400))
    (assert_eq_u64 (call result_edns_version r) (const u64 0))
    (assert_eq_u64 (call result_edns_flags r) (const u64 0))
    (assert_false (call result_edns_do r))
    (assert_eq_u64 (call result_answer_count r) (const u64 0))
    (call result_free r)
    (let cl0 (call clear_completions loop))

    ; header rcode 2 + extended high byte 1 => combined 18
    (let op2 (call submit_query_edns loop "127.0.0.1" port "edns0_ext.test"
                 (call qtype_a) (const u64 901) (const i64 20000)
                 (const u16 1232)))
    (assert_true (gt op2 (const i64 0)))
    (call smoke_wait_op loop op2)
    (let r2 (call take_result loop op2))
    (assert_true (gt r2 (const i64 0)))
    (assert_eq_u64 (call result_rcode r2) (const u64 18))
    (assert_eq_u64 (call result_extended_rcode r2) (const u64 18))
    (assert_eq_u64 (call result_edns_ext_rcode r2) (const u64 1))
    (assert_true (call result_edns_present r2))
    (assert_eq_u64 (call result_edns_payload r2) (const u64 1232))
    (call result_free r2)
    (let cl1 (call clear_completions loop))

    ; DO flag parsing
    (let op3 (call submit_query_edns loop "127.0.0.1" port "edns0_do.test"
                 (call qtype_a) (const u64 902) (const i64 20000)
                 (const u16 1232)))
    (assert_true (gt op3 (const i64 0)))
    (call smoke_wait_op loop op3)
    (let r3 (call take_result loop op3))
    (assert_true (gt r3 (const i64 0)))
    (assert_true (call result_edns_present r3))
    (assert_true (call result_edns_do r3))
    (assert_eq_u64 (call result_edns_flags r3) (const u64 32768))
    (call result_free r3)
    (let cl2 (call clear_completions loop))

    ; invalid EDNS payload rejected by submit_query_edns
    (assert_eq_i64 (call submit_query_edns loop "127.0.0.1" port "edns0.test"
                     (call qtype_a) (const u64 903) (const i64 20000)
                     (const u16 511)) (const i64 -1))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))

    ; resolver default EDNS payload 1232 and configured 1400 observed via echo
    (let rcfg (call resolver_new "127.0.0.1" port))
    (assert_true (gt rcfg (const i64 0)))
    (let rd (call resolve_with loop rcfg "edns0.test" (call qtype_a)
                (const i64 20000)))
    (assert_true (gt rd (const i64 0)))
    (assert_eq_u64 (call result_rcode rd) (const u64 16))
    (assert_true (call result_edns_present rd))
    (assert_eq_u64 (call result_edns_payload rd) (const u64 1232))
    (call result_free rd)
    (let cl3 (call clear_completions loop))
    (assert_true (call resolver_set_edns_payload rcfg (const u16 1400)))
    (let rc (call resolve_with loop rcfg "edns0.test" (call qtype_a)
                (const i64 20000)))
    (assert_true (gt rc (const i64 0)))
    (assert_eq_u64 (call result_edns_payload rc) (const u64 1400))
    (call result_free rc)
    (let cl4 (call clear_completions loop))
    ; EDNS disabled: no OPT in request, ordinary A answer still resolves
    (assert_true (call resolver_set_edns rcfg (const bool false)))
    (let rno (call resolve_with loop rcfg "edns_disabled.test" (call qtype_a)
                 (const i64 20000)))
    (assert_true (gt rno (const i64 0)))
    (assert_false (call result_edns_present rno))
    (assert_eq_u64 (call result_answer_count rno) (const u64 1))
    (assert_eq_string (call result_answer_ipv4 rno (const u64 0)) "192.0.2.7")
    (call result_free rno)
    (let cl5 (call clear_completions loop))
    (call resolver_free rcfg)
    (return (const unit)))

  (fn check_truncated_fallback
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    (let r (call resolver_new "127.0.0.1" port))
    (assert_true (gt r (const i64 0)))
    (assert_true (call resolver_set_attempts r (const u64 1)))
    (let res (call resolve_with loop r "tc.test" (call qtype_a)
                 (const i64 20000)))
    (assert_true (gt res (const i64 0)))
    (assert_eq_i64 (call last_errno) (const i64 0))
    (assert_eq_u64 (call result_rcode res) (const u64 0))
    (assert_false (call result_truncated res))
    (assert_eq_u64 (call result_answer_count res) (const u64 1))
    (assert_eq_string (call result_answer_ipv4 res (const u64 0)) "192.0.2.77")
    (assert_eq_u64 (call result_answer_ttl res (const u64 0)) (const u64 90))
    (assert_eq_string (call result_question_name res) "tc.test")
    (call result_free res)
    (let cl0 (call clear_completions loop))
    ; resolver with TCP fallback disabled keeps the truncated UDP reply
    (assert_true (call resolver_set_tcp_fallback r (const bool false)))
    (let rtc (call resolve_with loop r "tc.test" (call qtype_a)
                 (const i64 20000)))
    (assert_true (gt rtc (const i64 0)))
    (assert_true (call result_truncated rtc))
    (call result_free rtc)
    (let cl1 (call clear_completions loop))
    (call resolver_free r)
    (return (const unit)))

  (fn check_fallback_direct
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    ; direct resolve() path also uses default EDNS + TCP retry
    (let rd (call resolve loop "127.0.0.1" port "tc.test" (call qtype_a)
                (const i64 20000)))
    (assert_true (gt rd (const i64 0)))
    (assert_eq_i64 (call last_errno) (const i64 0))
    (assert_false (call result_truncated rd))
    (assert_eq_u64 (call result_answer_count rd) (const u64 1))
    (assert_eq_string (call result_answer_ipv4 rd (const u64 0)) "192.0.2.77")
    (call result_free rd)
    (let cl0 (call clear_completions loop))
    ; explicit query_tcp helper against the same nameserver
    (let qp (call build_query_edns (const u16 4321) "tc.test"
                  (call qtype_a) (call edns_default_payload)))
    (let trx (call query_tcp loop "127.0.0.1" port qp (const i64 20000)))
    (assert_true (gt (call length trx) (const u64 12)))
    (assert_eq_i64 (call last_errno) (const i64 0))
    (let pr (call parse_response trx))
    (assert_true (gt pr (const i64 0)))
    (assert_eq_u64 (call result_id pr) (const u64 4321))
    (assert_eq_string (call result_answer_ipv4 pr (const u64 0)) "192.0.2.77")
    (call result_free pr)
    (let cl1 (call clear_completions loop))
    (return (const unit)))

  (fn check_failure_timeout
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    ; TCP read timeout maps to err_timeout() (110) through the resolver
    (let rto (call resolver_new "127.0.0.1" port))
    (assert_true (gt rto (const i64 0)))
    (assert_true (call resolver_set_attempts rto (const u64 1)))
    (let res_to (call resolve_with loop rto "tcp_timeout.test" (call qtype_a)
                    (const i64 1000)))
    (assert_eq_i64 res_to (const i64 0))
    (assert_eq_i64 (call last_errno) (call err_timeout))
    (assert_eq_i64 (call last_errno) (const i64 110))
    (assert_eq_string (call tcp_error_name (call last_errno)) "timeout")
    (call resolver_free rto)
    (let cl0 (call clear_completions loop))
    ; truncated response body maps to err_protocol (100101)
    (let rpf (call resolver_new "127.0.0.1" port))
    (assert_true (gt rpf (const i64 0)))
    (assert_true (call resolver_set_attempts rpf (const u64 1)))
    (let res_tb (call resolve_with loop rpf "tcp_trunc_body.test" (call qtype_a)
                    (const i64 20000)))
    (assert_eq_i64 res_tb (const i64 0))
    (assert_eq_i64 (call last_errno) (call tcp_err_protocol))
    (assert_eq_i64 (call last_errno) (const i64 100101))
    (assert_eq_string (call tcp_error_name (call last_errno)) "tcp_protocol")
    (let cl1 (call clear_completions loop))
    ; query larger than the 2-byte length framing limit is rejected locally
    (let qp_dummy (call build_query (const u16 1) "a.test" (call qtype_a)))
    (let huge (call repeat "a" (const u64 65536)))
    (assert_eq_string (call query_tcp loop "127.0.0.1" port huge
                        (const i64 20000)) "")
    (assert_eq_i64 (call last_errno) (call tcp_err_too_large))
    (assert_eq_i64 (call last_errno) (const i64 100103))
    (assert_eq_string (call tcp_error_name (call last_errno)) "tcp_response_too_large")
    (let cl2 (call clear_completions loop))
    ; empty query and port > 65535 fail locally with EINVAL
    (assert_eq_string (call query_tcp loop "127.0.0.1" port ""
                        (const i64 20000)) "")
    (assert_eq_i64 (call last_errno) (call einval))
    (assert_eq_string (call query_tcp loop "127.0.0.1" (const u32 70000)
                        qp_dummy (const i64 20000)) "")
    (assert_eq_i64 (call last_errno) (call einval))
    (let cl3 (call clear_completions loop))
    (call resolver_free rpf)
    (return (const unit)))

  (fn check_failure_connect
    (params (loop i64) (port u32) (udp_only_port u32))
    (ret unit) (effects io alloc abort)
    ; TCP connect failure maps to ECONNREFUSED (111)
    (let rcr (call resolver_new "127.0.0.1" udp_only_port))
    (assert_true (gt rcr (const i64 0)))
    (assert_true (call resolver_set_attempts rcr (const u64 1)))
    (let res_cr (call resolve_with loop rcr "tcp_refused.test" (call qtype_a)
                    (const i64 20000)))
    (assert_eq_i64 res_cr (const i64 0))
    (assert_eq_i64 (call last_errno) (call econnrefused))
    (assert_eq_i64 (call last_errno) (const i64 111))
    (assert_eq_string (call tcp_error_name (call last_errno)) "connection_refused")
    (call resolver_free rcr)
    (let cl0 (call clear_completions loop))
    ; peer closes before sending any response byte maps to err_closed (100102)
    (let rpc (call resolver_new "127.0.0.1" port))
    (assert_true (gt rpc (const i64 0)))
    (assert_true (call resolver_set_attempts rpc (const u64 1)))
    (let res_pc (call resolve_with loop rpc "tcp_peer_closed.test" (call qtype_a)
                    (const i64 20000)))
    (assert_eq_i64 res_pc (const i64 0))
    (assert_eq_i64 (call last_errno) (call tcp_err_closed))
    (assert_eq_i64 (call last_errno) (const i64 100102))
    (assert_eq_string (call tcp_error_name (call last_errno)) "tcp_peer_closed")
    (let cl1 (call clear_completions loop))
    (call resolver_free rpc)
    (return (const unit)))

  (fn check_failure_frames
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    (let rpf (call resolver_new "127.0.0.1" port))
    (assert_true (gt rpf (const i64 0)))
    (assert_true (call resolver_set_attempts rpf (const u64 1)))
    ; short/zero length prefix maps to err_protocol (100101)
    (let res_bp (call resolve_with loop rpf "tcp_bad_prefix.test" (call qtype_a)
                    (const i64 20000)))
    (assert_eq_i64 res_bp (const i64 0))
    (assert_eq_i64 (call last_errno) (call tcp_err_protocol))
    (assert_eq_i64 (call last_errno) (const i64 100101))
    (assert_eq_string (call tcp_error_name (call last_errno)) "tcp_protocol")
    (let cl0 (call clear_completions loop))
    (let res_zl (call resolve_with loop rpf "tcp_zero_length.test" (call qtype_a)
                    (const i64 20000)))
    (assert_eq_i64 res_zl (const i64 0))
    (assert_eq_i64 (call last_errno) (call tcp_err_protocol))
    (assert_eq_i64 (call last_errno) (const i64 100101))
    (let cl1 (call clear_completions loop))
    (call resolver_free rpf)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let back (call loop_backend loop))
    (let reqd (call loop_provider_requested loop))
    (let fbe (call loop_fallback_error loop))
    (call println_string (str.concat "backend=" (str.from_u64 (cast wrap u64 back))))
    (call println_string (str.concat "requested=" (str.from_u64 (cast wrap u64 reqd))))
    (call println_string (str.concat "fallback=" (str.from_u64 (cast wrap u64 fbe))))
    (let dis (call env_get "ANIO_IO_URING_DISABLE"))
    (if (str.eq dis "1")
      (do
        (assert_eq_u32 (call loop_backend loop) (const u32 1))
        (assert_eq_u32 (call loop_provider_requested loop) (const u32 3))
        (assert_eq_i64 (call loop_fallback_error loop) (call enosys))
        (call print_pass "uring_disable_fallback"))
      (do
        (if (and (eq reqd (const u32 3)) (ne back (const u32 3)))
          (do
            (call println_string
              (str.concat "DNS_TCP_SKIP case=io_uring_unavailable errno="
                (str.from_u64 (cast wrap u64 fbe)))))
          (do))))
    (let scen (call env_get "ANIO_DNS_TCP_SCENARIO"))
    (if (or (str.eq scen "") (str.eq scen "wire_edns"))
      (do
        (call check_wire)
        (call check_resolver_config (const u32 @PORT@))
        (call print_pass "resolver_config")
        (call check_edns_async loop (const u32 @PORT@))
        (call print_pass "edns0_opt")
        (call print_pass "edns_extended_rcode")
        (call print_pass "edns_disabled"))
      (do))
    (if (or (str.eq scen "") (str.eq scen "fallback"))
      (do
        (call check_truncated_fallback loop (const u32 @PORT@))
        (call print_pass "truncated_fallback"))
      (do))
    (if (or (str.eq scen "") (str.eq scen "fallback_direct"))
      (do
        (call check_fallback_direct loop (const u32 @PORT@))
        (call print_pass "resolve_direct")
        (call print_pass "query_tcp_helper"))
      (do))
    (if (or (str.eq scen "") (str.eq scen "failure_timeout"))
      (do
        (call check_failure_timeout loop (const u32 @PORT@))
        (call print_pass "tcp_timeout")
        (call print_pass "tcp_truncated_body")
        (call print_pass "tcp_query_limit")
        (call print_pass "tcp_local_einval")
        (call print_pass "negative"))
      (do))
    (if (or (str.eq scen "") (str.eq scen "failure_connect"))
      (do
        (call check_failure_connect loop (const u32 @PORT@) (const u32 @UDP_ONLY_PORT@))
        (call print_pass "tcp_connect_failed")
        (call print_pass "tcp_peer_closed")
        (call print_pass "negative"))
      (do))
    (if (or (str.eq scen "") (str.eq scen "failure_frames"))
      (do
        (call check_failure_frames loop (const u32 @PORT@))
        (call print_pass "tcp_bad_prefix")
        (call print_pass "tcp_zero_length")
        (call print_pass "negative"))
      (do))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call loop_free loop)
    (call println_string (str.concat "anio dns tcp smoke ok scenario=" scen))
    (return (const u32 0))))
'''


def make_source(port, udp_only_port):
    return (
        SOURCE_TEMPLATE
        .replace("@ANIO@", str(ANIO))
        .replace("@ANIO_DNS@", str(ANIO_DNS))
        .replace("@PORT@", str(port))
        .replace("@UDP_ONLY_PORT@", str(udp_only_port))
        .replace("(assert_", "(call assert_")
    )


def normalize_output(out):
    """Drop the interpreter's trailing u32 return-value line, if present."""
    if out.endswith(b"\n0\n"):
        return out[:-2]
    if out == b"0\n":
        return b""
    return out


def run_checked(stage, cmd, env):
    proc = subprocess.run(
        cmd,
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
    )
    check_clean(stage, proc)
    return proc


def main():
    for path, label in (
        (ANLANG, "anlangc"),
        (STDLIB, "AnLang stdlib"),
        (ANIO, "anio module"),
        (ANIO_DNS, "anio dns module"),
        (ANIO_DNS_TCP, "anio dns tcp module"),
    ):
        if not path.exists():
            fail(f"{label} missing at {path}")

    base_env = os.environ.copy()
    old_inc = base_env.get("ANLANG_INCLUDE_PATH", "")
    base_env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    for key in ("ANIO_BACKEND", "ANIO_IO_URING_DISABLE"):
        base_env.pop(key, None)

    fake = FakeDNS()
    udp_only = UdpOnlyDNS()
    fake.start()
    udp_only.start()
    try:
        with tempfile.TemporaryDirectory(prefix="anio-dns-tcp-") as td:
            src = Path(td) / "anio_dns_tcp_smoke.anl"
            src.write_text(
                make_source(fake.port, udp_only.port), encoding="utf-8"
            )
            exe = Path(td) / "anio_dns_tcp_smoke"
            run_checked(
                "native build",
                [str(ANLANG), "build", str(src), "-o", str(exe)],
                base_env,
            )
            if not exe.exists():
                fail("native build did not produce executable")

            combos = (
                ("epoll", {"ANIO_BACKEND": "epoll"}, False, None),
                ("io_uring", {"ANIO_BACKEND": "io_uring"}, False, None),
                (
                    "io_uring_disabled",
                    {"ANIO_BACKEND": "io_uring", "ANIO_IO_URING_DISABLE": "1"},
                    True,
                    ("wire_edns", "fallback"),
                ),
            )
            scenarios = (
                (
                    "wire_edns",
                    (
                        "DNS_TCP_PASS case=resolver_config",
                        "DNS_TCP_PASS case=edns0_opt",
                        "DNS_TCP_PASS case=edns_extended_rcode",
                        "DNS_TCP_PASS case=edns_disabled",
                    ),
                ),
                (
                    "fallback",
                    ("DNS_TCP_PASS case=truncated_fallback",),
                ),
                (
                    "fallback_direct",
                    (
                        "DNS_TCP_PASS case=resolve_direct",
                        "DNS_TCP_PASS case=query_tcp_helper",
                    ),
                ),
                (
                    "failure_timeout",
                    (
                        "DNS_TCP_PASS case=tcp_timeout",
                        "DNS_TCP_PASS case=tcp_truncated_body",
                        "DNS_TCP_PASS case=tcp_query_limit",
                        "DNS_TCP_PASS case=tcp_local_einval",
                        "DNS_TCP_PASS case=negative",
                    ),
                ),
                (
                    "failure_connect",
                    (
                        "DNS_TCP_PASS case=tcp_connect_failed",
                        "DNS_TCP_PASS case=tcp_peer_closed",
                        "DNS_TCP_PASS case=negative",
                    ),
                ),
                (
                    "failure_frames",
                    (
                        "DNS_TCP_PASS case=tcp_bad_prefix",
                        "DNS_TCP_PASS case=tcp_zero_length",
                        "DNS_TCP_PASS case=negative",
                    ),
                ),
            )
            active_backends = []
            observed_markers = []
            seen_markers = set()

            def run_one(cname, combo_env, expect_fallback, scen, scen_markers,
                        mode, cmd):
                env = base_env.copy()
                env.update(combo_env)
                env["ANIO_DNS_TCP_SCENARIO"] = scen
                stage = f"{cname}/{scen}/{mode}"
                proc = run_checked(stage, cmd, env)
                out = proc.stdout.decode("utf-8", "replace")
                for marker in scen_markers + (
                    "anio dns tcp smoke ok scenario=" + scen,
                ):
                    if marker not in out:
                        return (stage, f"missing marker {marker}",
                                proc.stdout + proc.stderr, out, None)
                if "backend=1" in out:
                    backends = [1]
                else:
                    backends = []
                if "backend=3" in out:
                    backends.append(3)
                if expect_fallback:
                    if "DNS_TCP_PASS case=uring_disable_fallback" not in out:
                        return (stage, "missing uring_disable_fallback marker",
                                proc.stdout + proc.stderr, out, None)
                    if "backend=1" not in out:
                        return (stage, "did not fall back to epoll",
                                proc.stdout + proc.stderr, out, None)
                    if "requested=3" not in out or "fallback=38" not in out:
                        return (stage, "fallback errno != ENOSYS",
                                proc.stdout + proc.stderr, out, None)
                elif cname == "epoll":
                    if "backend=1" not in out:
                        return (stage, "expected epoll backend",
                                proc.stdout + proc.stderr, out, None)
                else:
                    if "backend=3" not in out:
                        if not (
                            "backend=1" in out
                            and "requested=3" in out
                            and "DNS_TCP_SKIP case=io_uring_unavailable errno="
                            in out
                        ):
                            return (stage, "neither io_uring nor fallback",
                                    proc.stdout + proc.stderr, out, None)
                return (stage, None, b"", out, backends)

            jobs = []
            for cname, base_combo_env, expect_fallback, only_scenarios in combos:
                for scen, scen_markers in scenarios:
                    if only_scenarios is not None and scen not in only_scenarios:
                        continue
                    for mode, cmd in (
                        ("interpreter", [str(ANLANG), "run", str(src)]),
                        ("native", [str(exe)]),
                    ):
                        jobs.append((cname, scen, mode, base_combo_env,
                                     expect_fallback, scen_markers, cmd))
            outputs = {}
            errors = []
            max_workers = min(8, max(1, os.cpu_count() or 1))
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers
            ) as pool:
                futures = {}
                for (cname, scen, mode, combo_env, expect_fallback,
                     scen_markers, cmd) in jobs:
                    fut = pool.submit(
                        run_one, cname, combo_env, expect_fallback, scen,
                        scen_markers, mode, cmd,
                    )
                    futures[fut] = (cname, scen, mode)
                for fut in concurrent.futures.as_completed(futures):
                    stage, err, extra, out, backends = fut.result()
                    cname, scen, mode = futures[fut]
                    if err is not None:
                        errors.append((stage, err, extra))
                        continue
                    outputs[(cname, scen, mode)] = out
                    if backends:
                        active_backends.extend(backends)
            if errors:
                stage, err, extra = errors[0]
                fail(f"{stage} {err}", extra)
            for cname, _combo_env, expect_fallback, only_scenarios in combos:
                for scen, scen_markers in scenarios:
                    if only_scenarios is not None and scen not in only_scenarios:
                        continue
                    interp_norm = normalize_output(
                        outputs[(cname, scen, "interpreter")].encode("utf-8")
                    ).decode("utf-8")
                    native_out = outputs[(cname, scen, "native")]
                    if interp_norm != native_out:
                        fail(
                            f"{cname}/{scen}: interpreter/native output mismatch",
                            (
                                interp_norm
                                + "\n---\n"
                                + native_out
                            ).encode(),
                        )
                    for marker in scen_markers:
                        if marker not in seen_markers:
                            seen_markers.add(marker)
                            observed_markers.append(marker)
                    if expect_fallback:
                        marker = "DNS_TCP_PASS case=uring_disable_fallback"
                        if marker not in seen_markers:
                            seen_markers.add(marker)
                            observed_markers.append(marker)
            for marker in observed_markers:
                print(marker)
    finally:
        fake.stop()
        udp_only.stop()
        fake.join(timeout=2.0)
        udp_only.join(timeout=2.0)
        fake.tcp_thread.join(timeout=2.0)

    # Validate observed wire requests from the fake nameservers.
    if fake.bad_frames:
        fail(
            f"fake TCP server saw {fake.bad_frames} bad length-prefixed frames: "
            + ", ".join(fake.bad_frame_reasons)
        )
    if fake.tcp_counts.get("tc.test", 0) == 0:
        fail("no TCP retry observed for tc.test", repr(fake.tcp_counts))
    if fake.udp_counts.get("tc.test", 0) == 0:
        fail("no UDP TC query observed for tc.test", repr(fake.udp_counts))
    for name in (
        "tcp_timeout.test",
        "tcp_bad_prefix.test",
        "tcp_zero_length.test",
        "tcp_trunc_body.test",
        "tcp_peer_closed.test",
    ):
        if fake.tcp_counts.get(name, 0) == 0:
            fail(f"no TCP query observed for {name}", repr(fake.tcp_counts))
    payloads = {
        rec["payload"] for rec in fake.edns_requests
        if rec["qname"] == "edns0.test" and rec["present"]
    }
    if 1232 not in payloads or 1400 not in payloads:
        fail(f"expected EDNS(0) payloads 1232 and 1400, saw {sorted(payloads)}")
    tc_tcp_edns = [
        rec for rec in fake.tcp_edns_requests if rec["qname"] == "tc.test"
    ]
    if not any(rec["present"] for rec in tc_tcp_edns):
        fail("TCP retry for tc.test did not carry the query OPT record")
    if any(not rec["present"] for rec in tc_tcp_edns):
        fail("unexpected TCP tc.test query without EDNS OPT", repr(tc_tcp_edns))
    if not fake.disabled_edns_requests:
        fail("edns_disabled.test request not observed")
    for rec in fake.disabled_edns_requests:
        if rec["present"] or rec["arcount"] != 0:
            fail("resolver EDNS disable still sent an OPT record")
    if udp_only.queries == 0:
        fail("UDP-only nameserver saw no connect-failure queries")

    uniq = sorted(set(active_backends))
    print(
        "anio dns tcp smoke ok "
        f"(interpreter + native, backends={uniq}, "
        f"tcp_tc_queries={fake.tcp_counts.get('tc.test', 0)}, "
        f"udp_edns_requests={len(fake.edns_requests)}, "
        f"udp_only_queries={udp_only.queries})"
    )
    print("DNS_TCP_OK")


if __name__ == "__main__":
    main()
