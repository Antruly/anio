#!/usr/bin/env python3
"""Smoke-test anio.dns cache, resolv.conf multi-nameserver fallback and wire safety.

Runs the generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes against a local Python UDP DNS mock plus a silent UDP
peer used for timeout/fallback/retry checks. Both Linux loop backends are
exercised via ANIO_BACKEND=epoll and ANIO_BACKEND=io_uring (with the documented
epoll fallback + SKIP marker when io_uring is unavailable).

Coverage:
- wire query/response codec for A, AAAA, CNAME, NXDOMAIN and TC
- malformed packet rejection (bounds, labels, compression pointers/loops,
  rdlength mismatch, CNAME rdata mismatch, question/authority/additional
  bounds, oversize packet)
- resolver config handles, resolv.conf multi-nameserver + options parsing,
  duplicate/max nameserver rules and file loading
- bounded TTL/LRU cache: expiry, purge/live counts, capacity eviction,
  LRU touch, configurable negative cache and entry kinds
- async A/AAAA/CNAME query paths, CNAME chain following with loop protection
- timeout (op deadline), deterministic cancellation, malformed/wrong-id
  replies, multi-nameserver fallback on timeout and attempt retries
- resolve_with_cache positive TTL caching, NXDOMAIN negative caching and
  disabled-negative behaviour

Run from the repository root:
    python3 tests/anio_dns_cache_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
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
        fail(f"{stage} failed rc={proc.returncode}", proc.stdout + proc.stderr)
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


def _encode_name(name):
    out = b""
    for lab in name.split("."):
        b = lab.encode("ascii")
        out += bytes([len(b)]) + b
    return out + b"\x00"


def _response(question, qid, flags, answers):
    header = struct.pack(">HHHHHH", qid, flags, 1, len(answers), 0, 0)
    body = b""
    for rtype, ttl, rdata in answers:
        body += b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, ttl, len(rdata)) + rdata
    return header + question + body


class MockDNS(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.stop_evt = threading.Event()
        self.queries = 0
        self.per_host = {}
        self.dropped = 0

    def reset(self):
        self.queries = 0
        self.per_host = {}
        self.dropped = 0

    def run(self):
        while not self.stop_evt.is_set():
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self.handle(data, addr)
            except Exception:
                pass

    def count(self, name):
        self.per_host[name] = self.per_host.get(name, 0) + 1
        return self.per_host[name]

    def handle(self, data, addr):
        if len(data) < 12:
            return
        qid = struct.unpack(">H", data[0:2])[0]
        qname, qtype, off = _parse_qname(data)
        if qname is None:
            return
        self.queries += 1
        question = data[12:off + 4]

        if qname.startswith("flaky"):
            n = self.count(qname)
            if n == 1:
                self.dropped += 1
                return
            self.sock.sendto(
                _response(question, qid, 0x8180,
                          [(1, 60, bytes([192, 0, 2, 71]))]),
                addr,
            )
            return
        if qname == "slow.test":
            self.dropped += 1
            return
        if qname == "badpkt.test":
            self.sock.sendto(b"\x12\x34\x81", addr)
            return
        if qname == "wrongid.test":
            self.sock.sendto(
                _response(question, (qid + 1) & 0xFFFF, 0x8180,
                          [(1, 30, bytes([192, 0, 2, 9]))]),
                addr,
            )
            return
        if qname == "nx.test":
            self.sock.sendto(
                struct.pack(">HHHHHH", qid, 0x8183, 1, 0, 0, 0) + question,
                addr,
            )
            return
        if qname.startswith("negcache"):
            n = self.count(qname)
            if n == 1:
                self.sock.sendto(
                    struct.pack(">HHHHHH", qid, 0x8183, 1, 0, 0, 0) + question,
                    addr,
                )
            else:
                self.sock.sendto(
                    _response(question, qid, 0x8180,
                              [(1, 60, bytes([192, 0, 2, 55]))]),
                    addr,
                )
            return
        if qname.startswith("cached"):
            n = self.count(qname)
            octet = 10 + (n % 200)
            self.sock.sendto(
                _response(question, qid, 0x8180,
                          [(1, 60, bytes([192, 0, 2, octet]))]),
                addr,
            )
            return
        if qname == "aaaa.test":
            rdata = bytes.fromhex("20010db8000000000000000000000001")
            self.sock.sendto(_response(question, qid, 0x8180, [(28, 120, rdata)]), addr)
            return
        if qname == "cname.test":
            self.sock.sendto(
                _response(question, qid, 0x8180, [(5, 300, _encode_name("alias.test"))]),
                addr,
            )
            return
        if qname == "chain.test":
            self.sock.sendto(
                _response(question, qid, 0x8180, [(5, 60, _encode_name("target.test"))]),
                addr,
            )
            return
        if qname == "target.test":
            self.sock.sendto(
                _response(question, qid, 0x8180, [(1, 60, bytes([192, 0, 2, 99]))]),
                addr,
            )
            return
        if qname == "loop1.test":
            self.sock.sendto(
                _response(question, qid, 0x8180, [(5, 60, _encode_name("loop2.test"))]),
                addr,
            )
            return
        if qname == "loop2.test":
            self.sock.sendto(
                _response(question, qid, 0x8180, [(5, 60, _encode_name("loop1.test"))]),
                addr,
            )
            return
        self.sock.sendto(
            _response(question, qid, 0x8180, [(1, 60, bytes([192, 0, 2, 7]))]),
            addr,
        )

    def stop(self):
        self.stop_evt.set()
        try:
            self.sock.close()
        except OSError:
            pass


class SilentDNS(threading.Thread):
    """UDP peer that receives and drops every query (for timeout/fallback)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.stop_evt = threading.Event()
        self.queries = 0

    def reset(self):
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
  (module anio_dns_cache_smoke)
  (import "@ANIO@" (only loop_new loop_free poll op_state op_kind op_token
                          op_result op_error op_aux op_cancel op_finish
                          op_pending_count completion_count completion_op
                          completion_kind completion_result completion_error
                          clear_completions err_timeout loop_backend
                          loop_fallback_error loop_provider_requested))
  (import "@ANIO_DNS@" (only build_query parse_response result_valid result_free
                              result_id result_rcode result_truncated
                              result_question_name result_question_type
                              result_question_class result_answer_count
                              result_answer_owner result_answer_type
                              result_answer_class result_answer_ttl
                              result_answer_rdata result_answer_ipv4
                              result_answer_ipv6 result_answer_cname
                              result_min_ttl qtype_a qtype_aaaa qtype_cname
                              qclass_in rcode_noerror rcode_nxdomain kind_query
                              resolver_new resolver_free resolver_ip resolver_port
                              resolver_parse_text resolver_load
                              resolver_add_nameserver resolver_nameserver_count
                              resolver_nameserver_ip resolver_nameserver_port
                              resolver_set_attempts resolver_attempts
                              resolver_set_timeout_ms resolver_timeout_ms
                              resolver_set_rotate resolver_rotate
                              resolver_max_attempts resolver_max_nameservers
                              cache_new cache_free cache_count cache_capacity
                              cache_clear cache_put cache_get cache_ttl
                              cache_remove cache_set_negative_ttl
                              cache_negative_ttl cache_put_negative
                              cache_entry_kind cache_purge_expired
                              cache_live_count cache_entry_positive
                              cache_entry_negative cache_max_negative_ttl
                              submit_query submit_query_with
                              submit_query_with_index op_response take_result
                              resolve resolve_with resolve_follow
                              resolve_with_cache max_udp_packet))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only length is_empty byte_at repeat println_string))
  (import "std/io.anl" (only println_i64))
  (import "std/env.anl" (only (get env_get)))

  (fn put_u16be
    (params (h i64) (v u32)) (ret bool) (effects alloc)
    (let o1 (bytes.append_u8 h (cast wrap u32 (band (shr v (const u32 8)) (const u32 255)))))
    (let o2 (bytes.append_u8 h (cast wrap u32 (band v (const u32 255)))))
    (return (and o1 o2)))

  (fn put_u32be
    (params (h i64) (v u64)) (ret bool) (effects alloc)
    (let o1 (bytes.append_u8 h (cast wrap u32 (band (shr v (const u64 24)) (const u64 255)))))
    (let o2 (bytes.append_u8 h (cast wrap u32 (band (shr v (const u64 16)) (const u64 255)))))
    (let o3 (bytes.append_u8 h (cast wrap u32 (band (shr v (const u64 8)) (const u64 255)))))
    (let o4 (bytes.append_u8 h (cast wrap u32 (band v (const u64 255)))))
    (return (and (and o1 o2) (and o3 o4))))

  (fn put_byte
    (params (h i64) (b u32)) (ret bool) (effects alloc)
    (return (bytes.append_u8 h b)))

  (fn finish_pkt
    (params (h i64)) (ret string) (effects alloc)
    (let s (bytes.to_string h))
    (bytes.free h)
    (return s))

  (fn make_pkt
    (params (flags u32) (qd u32) (an u32) (ns u32) (ar u32) (tail string))
    (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h flags)))
    (set ok (and ok (call put_u16be h qd)))
    (set ok (and ok (call put_u16be h an)))
    (set ok (and ok (call put_u16be h ns)))
    (set ok (and ok (call put_u16be h ar)))
    (set ok (and ok (bytes.append_str h tail)))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_a_resp
    (params (id u16) (ttl u64)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33024))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (bytes.append_str h "\u{01}a\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_byte h (const u32 192))))
    (set ok (and ok (call put_byte h (const u32 12))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h ttl)))
    (set ok (and ok (call put_u16be h (const u32 4))))
    (set ok (and ok (call put_byte h (const u32 192))))
    (set ok (and ok (call put_byte h (const u32 0))))
    (set ok (and ok (call put_byte h (const u32 2))))
    (set ok (and ok (call put_byte h (const u32 7))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_aaaa_resp
    (params (id u16) (mode u32)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33024))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (bytes.append_str h "\u{04}aaaa\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 28))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_byte h (const u32 192))))
    (set ok (and ok (call put_byte h (const u32 12))))
    (set ok (and ok (call put_u16be h (const u32 28))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h (const u64 120))))
    (set ok (and ok (call put_u16be h (const u32 16))))
    (if (eq mode (const u32 0))
      (do
        (let i (const u64 0))
        (while (lt i (const u64 16)) (do
          (set ok (and ok (call put_byte h (const u32 0))))
          (set i (add i (const u64 1))))))
      (do
        (set ok (and ok (call put_byte h (const u32 32))))
        (set ok (and ok (call put_byte h (const u32 1))))
        (set ok (and ok (call put_byte h (const u32 13))))
        (set ok (and ok (call put_byte h (const u32 184))))
        (let j (const u64 0))
        (while (lt j (const u64 8)) (do
          (set ok (and ok (call put_byte h (const u32 0))))
          (set j (add j (const u64 1)))))
        (set ok (and ok (call put_byte h (const u32 0))))
        (set ok (and ok (call put_byte h (const u32 2))))
        (set ok (and ok (call put_byte h (const u32 0))))
        (set ok (and ok (call put_byte h (const u32 1))))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_cname_resp
    (params (id u16)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33024))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (bytes.append_str h "\u{05}cname\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 5))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_byte h (const u32 192))))
    (set ok (and ok (call put_byte h (const u32 12))))
    (set ok (and ok (call put_u16be h (const u32 5))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h (const u64 300))))
    (set ok (and ok (call put_u16be h (const u32 8))))
    (set ok (and ok (call put_byte h (const u32 5))))
    (set ok (and ok (bytes.append_str h "alias")))
    (set ok (and ok (call put_byte h (const u32 192))))
    (set ok (and ok (call put_byte h (const u32 18))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn check_bad
    (params (p string)) (ret unit) (effects alloc abort)
    (assert_eq_i64 (call parse_response p) (const i64 0))
    (return (const unit)))

  (fn wait_op
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (let running (const bool true))
    (while (and running (lt tries (const u64 400))) (do
      (if (eq (call op_state loop op) (const u32 1))
        (do
          (let p (call poll loop (const i64 10)))
          (assert_true (ge p (const i64 0)))
          (set tries (add tries (const u64 1))))
        (do (set running (const bool false))))))
    (assert_false running)
    (assert_eq_u32 (call op_state loop op) (const u32 2))
    (return (const unit)))

  (fn check_async_basics
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    (let op6 (call submit_query loop "127.0.0.1" port "aaaa.test"
                (call qtype_aaaa) (const u64 801) (const i64 1000)))
    (assert_true (gt op6 (const i64 0)))
    (assert_eq_u32 (call op_kind loop op6) (call kind_query))
    (call wait_op loop op6)
    (assert_eq_i64 (call op_error loop op6) (const i64 0))
    (let r6 (call take_result loop op6))
    (assert_true (gt r6 (const i64 0)))
    (assert_eq_string (call result_question_name r6) "aaaa.test")
    (assert_eq_u64 (call result_question_type r6) (cast wrap u64 (call qtype_aaaa)))
    (assert_eq_u64 (call result_answer_type r6 (const u64 0)) (const u64 28))
    (assert_eq_string (call result_answer_ipv6 r6 (const u64 0)) "2001:db8::1")
    (assert_eq_u64 (call result_answer_ttl r6 (const u64 0)) (const u64 120))
    (call result_free r6)
    (let cl0 (call clear_completions loop))

    (let opc (call submit_query loop "127.0.0.1" port "cname.test"
                (call qtype_cname) (const u64 802) (const i64 1000)))
    (assert_true (gt opc (const i64 0)))
    (call wait_op loop opc)
    (let rc (call take_result loop opc))
    (assert_true (gt rc (const i64 0)))
    (assert_eq_u64 (call result_answer_type rc (const u64 0)) (const u64 5))
    (assert_eq_string (call result_answer_cname rc (const u64 0)) "alias.test")
    (assert_eq_u64 (call result_answer_ttl rc (const u64 0)) (const u64 300))
    (call result_free rc)
    (let cl1 (call clear_completions loop))

    ; op deadline timeout path
    (let opt (call submit_query loop "127.0.0.1" port "slow.test"
                (call qtype_a) (const u64 803) (const i64 60)))
    (assert_true (gt opt (const i64 0)))
    (assert_true (gt (call op_aux loop opt (const u64 0)) (const u64 0)))
    (call wait_op loop opt)
    (assert_eq_i64 (call op_error loop opt) (call err_timeout))
    (assert_eq_i64 (call op_result loop opt) (const i64 0))
    (assert_eq_i64 (call take_result loop opt) (const i64 0))
    (assert_eq_u64 (call op_aux loop opt (const u64 0)) (const u64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (let cl2 (call clear_completions loop))

    ; deterministic cancel path
    (let opx (call submit_query loop "127.0.0.1" port "slow.test"
                (call qtype_a) (const u64 804) (const i64 1000)))
    (assert_true (gt opx (const i64 0)))
    (assert_eq_u32 (call op_state loop opx) (const u32 1))
    (assert_true (gt (call op_aux loop opx (const u64 0)) (const u64 0)))
    (assert_true (call op_cancel loop opx))
    (assert_eq_u32 (call op_state loop opx) (const u32 3))
    (assert_false (call op_cancel loop opx))
    (assert_false (call op_finish loop opx (const i64 0) (const i64 0)))
    (assert_eq_u64 (call op_aux loop opx (const u64 0)) (const u64 0))
    (assert_eq_i64 (call take_result loop opx) (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (let pp (call poll loop (const i64 20)))
    (assert_eq_u64 (call completion_count loop) (const u64 0))

    ; malformed response and wrong-id response are rejected
    (let opb (call submit_query loop "127.0.0.1" port "badpkt.test"
                (call qtype_a) (const u64 805) (const i64 1000)))
    (assert_true (gt opb (const i64 0)))
    (call wait_op loop opb)
    (assert_eq_i64 (call op_error loop opb) (const i64 0))
    (assert_eq_i64 (call op_result loop opb) (const i64 3))
    (assert_eq_i64 (call take_result loop opb) (const i64 0))
    (let cl3 (call clear_completions loop))
    (let opw (call submit_query loop "127.0.0.1" port "wrongid.test"
                (call qtype_a) (const u64 806) (const i64 1000)))
    (assert_true (gt opw (const i64 0)))
    (call wait_op loop opw)
    (assert_eq_i64 (call take_result loop opw) (const i64 0))
    (let cl4 (call clear_completions loop))
    (return (const unit)))

  (fn check_fallback
    (params (loop i64) (port u32) (silent_port u32)) (ret unit)
    (effects io alloc abort)
    ; multi-nameserver fallback: silent first, live second
    (let rfb (call resolver_new "127.0.0.1" silent_port))
    (assert_true (gt rfb (const i64 0)))
    (assert_true (call resolver_add_nameserver rfb "127.0.0.1" port))
    (assert_eq_u64 (call resolver_nameserver_count rfb) (const u64 2))
    (assert_true (call resolver_set_attempts rfb (const u64 1)))
    (assert_true (call resolver_set_timeout_ms rfb (const i64 1000)))
    (assert_true (call resolver_set_rotate rfb (const bool false)))
    (let rf (call resolve_with loop rfb "a.test" (call qtype_a) (const i64 1000)))
    (assert_true (gt rf (const i64 0)))
    (assert_eq_string (call result_answer_ipv4 rf (const u64 0)) "192.0.2.7")
    (call result_free rf)
    (let cl0 (call clear_completions loop))
    ; direct async submit to nameserver index 1 bypasses silent server
    (let opi (call submit_query_with_index loop rfb (const u64 1) "a.test"
                (call qtype_a) (const u64 820) (const i64 500)))
    (assert_true (gt opi (const i64 0)))
    (assert_eq_i64 (call submit_query_with_index loop rfb (const u64 2) "a.test"
                     (call qtype_a) (const u64 821) (const i64 500))
                   (const i64 -1))
    (call wait_op loop opi)
    (let ri (call take_result loop opi))
    (assert_true (gt ri (const i64 0)))
    (assert_eq_string (call result_answer_ipv4 ri (const u64 0)) "192.0.2.7")
    (call result_free ri)
    (let cl1 (call clear_completions loop))
    (call resolver_free rfb)

    ; retry on timeout: first query to flaky.test is dropped, second succeeds
    (let rfl (call resolver_new "127.0.0.1" port))
    (assert_true (gt rfl (const i64 0)))
    (assert_true (call resolver_set_attempts rfl (const u64 2)))
    (assert_true (call resolver_set_timeout_ms rfl (const i64 1000)))
    (let rft (call resolve_with loop rfl "flaky.test" (call qtype_a)
                (const i64 1000)))
    (assert_true (gt rft (const i64 0)))
    (assert_eq_string (call result_answer_ipv4 rft (const u64 0)) "192.0.2.71")
    (call result_free rft)
    (let cl2 (call clear_completions loop))
    (call resolver_free rfl)

    ; timeout with no live nameserver returns 0 (bounded deadline)
    (let rso (call resolver_new "127.0.0.1" silent_port))
    (assert_true (gt rso (const i64 0)))
    (assert_true (call resolver_set_attempts rso (const u64 1)))
    (assert_true (call resolver_set_timeout_ms rso (const i64 1000)))
    (assert_eq_i64 (call resolve_with loop rso "slow.test" (call qtype_a)
                     (const i64 1000))
                   (const i64 0))
    (let cl3 (call clear_completions loop))
    (call resolver_free rso)
    (return (const unit)))

  (fn check_resolve_paths
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    (let rm (call resolver_new "127.0.0.1" port))
    (assert_true (gt rm (const i64 0)))
    (assert_eq_u64 (call resolver_attempts rm) (const u64 2))
    (assert_eq_i64 (call resolver_timeout_ms rm) (const i64 0))
    (assert_false (call resolver_rotate rm))

    ; AAAA / CNAME / A full resolve path
    (let ra6 (call resolve_with loop rm "aaaa.test" (call qtype_aaaa)
                (const i64 1000)))
    (assert_true (gt ra6 (const i64 0)))
    (assert_eq_string (call result_answer_ipv6 ra6 (const u64 0)) "2001:db8::1")
    (call result_free ra6)
    (let rcn (call resolve_with loop rm "cname.test" (call qtype_cname)
                (const i64 1000)))
    (assert_true (gt rcn (const i64 0)))
    (assert_eq_string (call result_answer_cname rcn (const u64 0)) "alias.test")
    (call result_free rcn)
    (let cl0 (call clear_completions loop))

    ; CNAME chain following and loop protection
    (let rch (call resolve_follow loop rm "chain.test" (call qtype_a)
                (const i64 1000) (const u64 8)))
    (assert_true (gt rch (const i64 0)))
    (assert_eq_u64 (call result_answer_type rch (const u64 0)) (const u64 1))
    (assert_eq_string (call result_answer_ipv4 rch (const u64 0)) "192.0.2.99")
    (call result_free rch)
    (assert_eq_i64 (call resolve_follow loop rm "loop1.test" (call qtype_a)
                     (const i64 1000) (const u64 2))
                   (const i64 0))
    (let cl1 (call clear_completions loop))
    (call resolver_free rm)
    (return (const unit)))

  (fn check_cache_integration
    (params (loop i64) (port u32)) (ret unit) (effects io alloc abort)
    (let rm (call resolver_new "127.0.0.1" port))
    (assert_true (gt rm (const i64 0)))
    ; positive cache integration (mock varies the answer per query)
    (let cache (call cache_new (const u64 4)))
    (assert_true (gt cache (const i64 0)))
    (assert_true (call cache_set_negative_ttl cache (const u64 30)))
    (assert_eq_u64 (call cache_negative_ttl cache) (const u64 30))
    (let now (const u64 5000000000000))
    (let r1 (call resolve_with_cache loop rm cache "cached.test" (call qtype_a)
              (const i64 1000) now))
    (assert_true (gt r1 (const i64 0)))
    (let ip1 (call result_answer_ipv4 r1 (const u64 0)))
    (assert_true (gt (str.len ip1) (const u64 0)))
    (call result_free r1)
    (assert_eq_u64 (call cache_entry_kind cache "cached.test" (call qtype_a) now)
                   (call cache_entry_positive))
    (let r2 (call resolve_with_cache loop rm cache "cached.test" (call qtype_a)
              (const i64 1000) (add now (const u64 1000000000))))
    (assert_true (gt r2 (const i64 0)))
    (let ip2 (call result_answer_ipv4 r2 (const u64 0)))
    (assert_true (str.eq ip1 ip2))
    (call result_free r2)
    (let r3 (call resolve_with_cache loop rm cache "cached.test" (call qtype_a)
              (const i64 1000) (add now (const u64 61000000000))))
    (assert_true (gt r3 (const i64 0)))
    (let ip3 (call result_answer_ipv4 r3 (const u64 0)))
    (assert_false (str.eq ip1 ip3))
    (call result_free r3)
    (let cl2 (call clear_completions loop))

    ; negative cache integration (mock returns NXDOMAIN once, then A)
    (let rn1 (call resolve_with_cache loop rm cache "negcache.test" (call qtype_a)
                (const i64 1000) now))
    (assert_true (gt rn1 (const i64 0)))
    (assert_eq_u64 (call result_rcode rn1) (cast wrap u64 (call rcode_nxdomain)))
    (call result_free rn1)
    (assert_eq_u64 (call cache_entry_kind cache "negcache.test" (call qtype_a) now)
                   (call cache_entry_negative))
    (let rn2 (call resolve_with_cache loop rm cache "negcache.test" (call qtype_a)
                (const i64 1000) (add now (const u64 1000000000))))
    (assert_true (gt rn2 (const i64 0)))
    (assert_eq_u64 (call result_rcode rn2) (cast wrap u64 (call rcode_nxdomain)))
    (call result_free rn2)
    (let rn3 (call resolve_with_cache loop rm cache "negcache.test" (call qtype_a)
                (const i64 1000) (add now (const u64 31000000000))))
    (assert_true (gt rn3 (const i64 0)))
    (assert_eq_u64 (call result_rcode rn3) (cast wrap u64 (call rcode_noerror)))
    (assert_eq_string (call result_answer_ipv4 rn3 (const u64 0)) "192.0.2.55")
    (call result_free rn3)
    (let cl3 (call clear_completions loop))

    ; negative caching disabled: NXDOMAIN is not stored
    (call cache_clear cache)
    (assert_true (call cache_set_negative_ttl cache (const u64 0)))
    (let rnd (call resolve_with_cache loop rm cache "nx.test" (call qtype_a)
                (const i64 1000) now))
    (assert_true (gt rnd (const i64 0)))
    (assert_eq_u64 (call result_rcode rnd) (cast wrap u64 (call rcode_nxdomain)))
    (call result_free rnd)
    (assert_eq_u64 (call cache_entry_kind cache "nx.test" (call qtype_a) now)
                   (const u64 0))
    (assert_eq_u64 (call cache_count cache) (const u64 0))
    (let cl4 (call clear_completions loop))
    (call cache_free cache)
    (call resolver_free rm)
    (return (const unit)))

  (fn run_unit_tests (params) (ret unit) (effects io alloc abort)
    ; --- wire build / parse vectors ---
    (let qa (call build_query (const u16 4660) "example.com" (call qtype_a)))
    (assert_eq_u64 (call length qa) (const u64 29))
    (assert_eq_u64 (cast wrap u64 (call byte_at qa (const u64 0))) (const u64 18))
    (assert_eq_u64 (cast wrap u64 (call byte_at qa (const u64 25))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qa (const u64 26))) (const u64 1))
    (assert_eq_u64 (cast wrap u64 (call byte_at qa (const u64 27))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at qa (const u64 28))) (const u64 1))
    (let q6 (call build_query (const u16 1) "example.com" (call qtype_aaaa)))
    (assert_eq_u64 (cast wrap u64 (call byte_at q6 (const u64 26))) (const u64 28))
    (let qc (call build_query (const u16 1) "example.com" (call qtype_cname)))
    (assert_eq_u64 (cast wrap u64 (call byte_at qc (const u64 26))) (const u64 5))
    (assert_eq_string (call build_query (const u16 1) "" (call qtype_a)) "")
    (assert_eq_string (call build_query (const u16 1) "a..b" (call qtype_a)) "")
    (assert_eq_string (call build_query (const u16 1) "example.com" (const u16 99)) "")

    (let ra (call parse_response (call build_a_resp (const u16 4660) (const u64 60))))
    (assert_true (gt ra (const i64 0)))
    (assert_eq_u64 (call result_id ra) (const u64 4660))
    (assert_eq_u64 (call result_rcode ra) (const u64 0))
    (assert_false (call result_truncated ra))
    (assert_eq_string (call result_question_name ra) "a.test")
    (assert_eq_u64 (call result_question_type ra) (const u64 1))
    (assert_eq_u64 (call result_question_class ra) (const u64 1))
    (assert_eq_u64 (call result_answer_count ra) (const u64 1))
    (assert_eq_string (call result_answer_owner ra (const u64 0)) "a.test")
    (assert_eq_u64 (call result_answer_type ra (const u64 0)) (const u64 1))
    (assert_eq_u64 (call result_answer_class ra (const u64 0)) (const u64 1))
    (assert_eq_u64 (call result_answer_ttl ra (const u64 0)) (const u64 60))
    (assert_eq_string (call result_answer_ipv4 ra (const u64 0)) "192.0.2.7")
    (assert_eq_u64 (call result_min_ttl ra) (const u64 60))
    (call result_free ra)

    (let r6a (call parse_response (call build_aaaa_resp (const u16 7) (const u32 1))))
    (assert_true (gt r6a (const i64 0)))
    (assert_eq_u64 (call result_answer_type r6a (const u64 0)) (const u64 28))
    (assert_eq_string (call result_answer_ipv6 r6a (const u64 0)) "2001:db8::2:1")
    (assert_eq_string (call result_answer_ipv4 r6a (const u64 0)) "")
    (call result_free r6a)
    (let r6z (call parse_response (call build_aaaa_resp (const u16 8) (const u32 0))))
    (assert_true (gt r6z (const i64 0)))
    (assert_eq_string (call result_answer_ipv6 r6z (const u64 0)) "::")
    (call result_free r6z)
    (let r6m (call parse_response (call build_aaaa_resp (const u16 9) (const u32 2))))
    (assert_true (gt r6m (const i64 0)))
    (assert_eq_string (call result_answer_ipv6 r6m (const u64 0)) "2001:db8::2:1")
    (call result_free r6m)

    (let rc (call parse_response (call build_cname_resp (const u16 10))))
    (assert_true (gt rc (const i64 0)))
    (assert_eq_u64 (call result_answer_type rc (const u64 0)) (const u64 5))
    (assert_eq_string (call result_answer_cname rc (const u64 0)) "alias.test")
    (assert_eq_u64 (call result_answer_ttl rc (const u64 0)) (const u64 300))
    (call result_free rc)

    (let rnx (call parse_response (call make_pkt (const u32 33155) (const u32 1)
                                     (const u32 0) (const u32 0) (const u32 0)
                                     "\u{02}nx\u{04}test\u{00}\u{00}\u{01}\u{00}\u{01}")))
    (assert_true (gt rnx (const i64 0)))
    (assert_eq_u64 (call result_rcode rnx) (cast wrap u64 (call rcode_nxdomain)))
    (call result_free rnx)
    (let rtc (call parse_response (call make_pkt (const u32 33664) (const u32 1)
                                     (const u32 0) (const u32 0) (const u32 0)
                                     "\u{02}tc\u{04}test\u{00}\u{00}\u{01}\u{00}\u{01}")))
    (assert_true (gt rtc (const i64 0)))
    (assert_true (call result_truncated rtc))
    (call result_free rtc)

    ; --- malformed packet protection ---
    (call check_bad "")
    (call check_bad "12345678901")
    (call check_bad (call make_pkt (const u32 256) (const u32 0) (const u32 0)
                       (const u32 0) (const u32 0) ""))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{05}ab"))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{40}"))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{c0}\u{ff}"))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{c0}\u{0c}"))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{c0}\u{00}"))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{01}a\u{c0}\u{0c}"))
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 0)
                       (const u32 0) (const u32 0) "\u{01}a\u{c0}"))
    ; A answer with rdlength 3 (rdata truncated/invalid)
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 1)
                       (const u32 0) (const u32 0)
                       "\u{01}a\u{04}test\u{00}\u{00}\u{01}\u{00}\u{01}\u{c0}\u{0c}\u{00}\u{01}\u{00}\u{01}\u{00}\u{00}\u{00}\u{3c}\u{00}\u{03}\u{c0}\u{00}\u{02}"))
    ; CNAME rdata name does not consume rdlength exactly
    (call check_bad (call make_pkt (const u32 33024) (const u32 1) (const u32 1)
                       (const u32 0) (const u32 0)
                       "\u{01}c\u{04}test\u{00}\u{00}\u{05}\u{00}\u{01}\u{c0}\u{0c}\u{00}\u{05}\u{00}\u{01}\u{00}\u{00}\u{00}\u{3c}\u{00}\u{04}\u{01}a\u{00}\u{00}"))
    ; section count bounds
    (call check_bad (call make_pkt (const u32 33024) (const u32 17) (const u32 0)
                       (const u32 0) (const u32 0) ""))
    (call check_bad (call make_pkt (const u32 33024) (const u32 0) (const u32 513)
                       (const u32 0) (const u32 0) ""))
    (call check_bad (call make_pkt (const u32 33024) (const u32 0) (const u32 0)
                       (const u32 513) (const u32 0) ""))
    (call check_bad (call make_pkt (const u32 33024) (const u32 0) (const u32 0)
                       (const u32 0) (const u32 513) ""))
    ; missing authority / additional records with nonzero counts
    (call check_bad (call make_pkt (const u32 33024) (const u32 0) (const u32 0)
                       (const u32 1) (const u32 0) ""))
    (call check_bad (call make_pkt (const u32 33024) (const u32 0) (const u32 0)
                       (const u32 0) (const u32 1) ""))
    ; oversize payload rejected before parsing
    (call check_bad (call repeat "a" (const u64 65536)))
    (assert_eq_u64 (call result_answer_count (const i64 0)) (const u64 0))
    (call result_free (const i64 0))

    ; --- resolver config + resolv.conf parsing ---
    (let r (call resolver_new "127.0.0.1" (const u32 5353)))
    (assert_true (gt r (const i64 0)))
    (assert_eq_u64 (call resolver_nameserver_count r) (const u64 1))
    (assert_eq_string (call resolver_ip r) "127.0.0.1")
    (assert_eq_u32 (call resolver_port r) (const u32 5353))
    (assert_eq_u64 (call resolver_attempts r) (const u64 2))
    (assert_false (call resolver_set_attempts r (const u64 0)))
    (assert_true (call resolver_set_attempts r (call resolver_max_attempts)))
    (assert_false (call resolver_set_attempts r (const u64 9)))
    (assert_true (call resolver_set_attempts r (const u64 4)))
    (assert_eq_u64 (call resolver_attempts r) (const u64 4))
    (assert_false (call resolver_set_timeout_ms r (const i64 -1)))
    (assert_false (call resolver_set_timeout_ms r (const i64 600001)))
    (assert_true (call resolver_set_timeout_ms r (const i64 150)))
    (assert_eq_i64 (call resolver_timeout_ms r) (const i64 150))
    (assert_true (call resolver_set_rotate r (const bool true)))
    (assert_true (call resolver_rotate r))
    (assert_true (call resolver_set_rotate r (const bool false)))
    (assert_false (call resolver_add_nameserver r "127.0.0.1" (const u32 5353)))
    (assert_false (call resolver_add_nameserver r "999.0.0.1" (const u32 53)))
    (assert_false (call resolver_add_nameserver r "10.0.0.1" (const u32 70000)))
    (assert_true (call resolver_add_nameserver r "192.0.2.1" (const u32 53)))
    (assert_eq_u64 (call resolver_nameserver_count r) (const u64 2))
    (assert_eq_string (call resolver_nameserver_ip r (const u64 1)) "192.0.2.1")
    (assert_eq_u32 (call resolver_nameserver_port r (const u64 1)) (const u32 53))
    (assert_true (call resolver_add_nameserver r "10.0.0.1" (const u32 53)))
    (assert_true (call resolver_add_nameserver r "10.0.0.2" (const u32 53)))
    (assert_true (call resolver_add_nameserver r "10.0.0.3" (const u32 53)))
    (assert_true (call resolver_add_nameserver r "10.0.0.4" (const u32 53)))
    (assert_true (call resolver_add_nameserver r "10.0.0.5" (const u32 53)))
    (assert_true (call resolver_add_nameserver r "10.0.0.6" (const u32 53)))
    (assert_eq_u64 (call resolver_nameserver_count r) (const u64 8))
    (assert_false (call resolver_add_nameserver r "10.0.0.7" (const u32 53)))
    (assert_eq_string (call resolver_ip r) "127.0.0.1")
    (assert_eq_u32 (call resolver_port r) (const u32 5353))
    (call resolver_free r)

    (let rp (call resolver_parse_text "  # comment\r\nnameserver 10.0.0.2\r\nnameserver 999.0.0.1 ; bad\nnameserver 192.0.2.53 # c2\nnameserver 10.0.0.2\noptions attempts:3 timeout:2 rotate ndots:5\n"))
    (assert_true (gt rp (const i64 0)))
    (assert_eq_u64 (call resolver_nameserver_count rp) (const u64 2))
    (assert_eq_string (call resolver_ip rp) "10.0.0.2")
    (assert_eq_string (call resolver_nameserver_ip rp (const u64 1)) "192.0.2.53")
    (assert_eq_u32 (call resolver_port rp) (const u32 53))
    (assert_eq_u64 (call resolver_attempts rp) (const u64 3))
    (assert_eq_i64 (call resolver_timeout_ms rp) (const i64 2000))
    (assert_true (call resolver_rotate rp))
    (call resolver_free rp)
    (let rd (call resolver_parse_text "nameserver 1.2.3.4\nnameserver 1.2.3.4\n"))
    (assert_true (gt rd (const i64 0)))
    (assert_eq_u64 (call resolver_nameserver_count rd) (const u64 1))
    (call resolver_free rd)
    (let rbadopt (call resolver_parse_text "nameserver 1.2.3.4\noptions attempts:0 timeout:0 ndots:1\n"))
    (assert_true (gt rbadopt (const i64 0)))
    (assert_eq_u64 (call resolver_attempts rbadopt) (const u64 2))
    (assert_eq_i64 (call resolver_timeout_ms rbadopt) (const i64 0))
    (call resolver_free rbadopt)
    (assert_eq_i64 (call resolver_parse_text "options ndots:1\n") (const i64 0))
    (assert_eq_i64 (call resolver_parse_text "nameserver 999.0.0.1\n") (const i64 0))
    (let rf (call resolver_load "@RESOLV_PATH@"))
    (assert_true (gt rf (const i64 0)))
    (assert_eq_u64 (call resolver_nameserver_count rf) (const u64 2))
    (assert_eq_string (call resolver_ip rf) "198.51.100.1")
    (assert_eq_string (call resolver_nameserver_ip rf (const u64 1)) "203.0.113.53")
    (assert_eq_u64 (call resolver_attempts rf) (const u64 4))
    (assert_eq_i64 (call resolver_timeout_ms rf) (const i64 1000))
    (call resolver_free rf)
    (assert_eq_i64 (call resolver_load "@MISSING_PATH@") (const i64 0))

    ; --- cache unit: TTL, LRU, capacity, negative config, purge ---
    (assert_eq_i64 (call cache_new (const u64 0)) (const i64 0))
    (assert_eq_i64 (call cache_new (const u64 65)) (const i64 0))
    (let cache2 (call cache_new (const u64 2)))
    (assert_true (gt cache2 (const i64 0)))
    (assert_eq_u64 (call cache_capacity cache2) (const u64 2))
    (assert_eq_u64 (call cache_count cache2) (const u64 0))
    (assert_eq_u64 (call cache_negative_ttl cache2) (const u64 0))
    (assert_false (call cache_put_negative cache2 "n.test" (call qtype_a)
                    "nx" (const u64 5) (const u64 1000)))
    (assert_false (call cache_set_negative_ttl cache2
                    (add (call cache_max_negative_ttl) (const u64 1))))
    (assert_true (call cache_set_negative_ttl cache2 (const u64 5)))
    (let now (const u64 1000000000000))
    (assert_true (call cache_put cache2 "Example.COM." (call qtype_a) "resp-a"
                   (const u64 10) now))
    (assert_eq_u64 (call cache_count cache2) (const u64 1))
    (assert_eq_string (call cache_get cache2 "example.com" (call qtype_a)
                        (add now (const u64 1000000000))) "resp-a")
    (assert_eq_string (call cache_get cache2 "example.com" (call qtype_aaaa) now) "")
    (assert_eq_u64 (call cache_entry_kind cache2 "example.com" (call qtype_a)
                    (add now (const u64 1000000000)))
                   (call cache_entry_positive))
    (assert_eq_i64 (call cache_ttl cache2 "example.com" (call qtype_a)
                     (add now (const u64 1000000000))) (const i64 9))
    (assert_eq_string (call cache_get cache2 "example.com" (call qtype_a)
                        (add now (const u64 10000000000))) "")
    (assert_eq_i64 (call cache_ttl cache2 "example.com" (call qtype_a)
                     (add now (const u64 10000000000))) (const i64 -1))
    (assert_eq_u64 (call cache_count cache2) (const u64 0))
    (assert_true (call cache_put cache2 "a.test" (call qtype_a) "resp-a2"
                   (const u64 100) now))
    (assert_true (call cache_put cache2 "b.test" (call qtype_a) "resp-b"
                   (const u64 100) now))
    (assert_eq_string (call cache_get cache2 "a.test" (call qtype_a)
                        (add now (const u64 1000000000))) "resp-a2")
    (assert_true (call cache_put cache2 "c.test" (call qtype_a) "resp-c"
                   (const u64 100) (add now (const u64 2000000000))))
    (assert_eq_u64 (call cache_count cache2) (const u64 2))
    (assert_eq_string (call cache_get cache2 "b.test" (call qtype_a)
                        (add now (const u64 3000000000))) "")
    (assert_eq_string (call cache_get cache2 "a.test" (call qtype_a)
                        (add now (const u64 3000000000))) "resp-a2")
    (assert_eq_string (call cache_get cache2 "c.test" (call qtype_a)
                        (add now (const u64 3000000000))) "resp-c")
    (call cache_clear cache2)
    ; expired entry is preferred over live LRU for reuse
    (assert_true (call cache_put cache2 "live.test" (call qtype_a) "live"
                   (const u64 100) now))
    (assert_true (call cache_put cache2 "dead.test" (call qtype_a) "dead"
                   (const u64 1) now))
    (assert_true (call cache_put cache2 "new.test" (call qtype_a) "new"
                   (const u64 100) (add now (const u64 2000000000))))
    (assert_eq_u64 (call cache_count cache2) (const u64 2))
    (assert_eq_string (call cache_get cache2 "live.test" (call qtype_a)
                        (add now (const u64 2000000000))) "live")
    (assert_eq_string (call cache_get cache2 "new.test" (call qtype_a)
                        (add now (const u64 2000000000))) "new")
    (assert_eq_string (call cache_get cache2 "dead.test" (call qtype_a)
                        (add now (const u64 2000000000))) "")
    (call cache_clear cache2)
    (assert_eq_u64 (call cache_count cache2) (const u64 0))
    ; negative entry kind, TTL cap and expiry
    (assert_true (call cache_put_negative cache2 "neg.test" (call qtype_a) "nxresp"
                   (const u64 0) now))
    (assert_eq_u64 (call cache_entry_kind cache2 "neg.test" (call qtype_a) now)
                   (call cache_entry_negative))
    (assert_eq_i64 (call cache_ttl cache2 "neg.test" (call qtype_a)
                     (add now (const u64 1000000000))) (const i64 4))
    (assert_true (call cache_put_negative cache2 "neg.test" (call qtype_a) "nxresp2"
                   (const u64 100) now))
    (assert_eq_i64 (call cache_ttl cache2 "neg.test" (call qtype_a) now)
                     (const i64 5))
    (assert_eq_string (call cache_get cache2 "neg.test" (call qtype_a)
                        (add now (const u64 5000000000))) "")
    (assert_true (call cache_set_negative_ttl cache2 (const u64 0)))
    (assert_false (call cache_put_negative cache2 "neg2.test" (call qtype_a)
                    "nx" (const u64 0) now))
    (assert_eq_u64 (call cache_count cache2) (const u64 0))
    (call cache_free cache2)

    ; purge/live count and independent cache handles
    (let c1 (call cache_new (const u64 3)))
    (let c2 (call cache_new (const u64 3)))
    (assert_true (gt c1 (const i64 0)))
    (assert_true (gt c2 (const i64 0)))
    (assert_true (call cache_put c1 "e1.test" (call qtype_a) "e1"
                   (const u64 1) now))
    (assert_true (call cache_put c1 "e2.test" (call qtype_a) "e2"
                   (const u64 10) now))
    (assert_true (call cache_put c2 "e1.test" (call qtype_a) "other"
                   (const u64 10) now))
    (assert_eq_u64 (call cache_purge_expired c1 (add now (const u64 2000000000)))
                   (const u64 1))
    (assert_eq_u64 (call cache_count c1) (const u64 1))
    (assert_eq_u64 (call cache_live_count c1 (add now (const u64 2000000000)))
                   (const u64 1))
    (assert_eq_string (call cache_get c1 "e1.test" (call qtype_a) now) "")
    (assert_eq_string (call cache_get c2 "e1.test" (call qtype_a) now) "other")
    (assert_true (call cache_remove c2 "e1.test" (call qtype_a)))
    (assert_false (call cache_remove c2 "e1.test" (call qtype_a)))
    (call cache_free c1)
    (call cache_free c2)
    (return (const unit)))

  (fn run_loop_scenario
    (params (scen string) (port u32) (silent_port u32)) (ret unit)
    (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let back (call loop_backend loop))
    (let req (call loop_provider_requested loop))
    (if (eq back (const u32 3))
      (do (call println_string "backend=3"))
      (do (call println_string "backend=1")))
    (if (and (eq req (const u32 3)) (ne back (const u32 3)))
      (do
        (call println_string "SKIP io_uring unavailable errno")
        (call println_i64 (call loop_fallback_error loop)))
      (do))
    (if (str.eq scen "async_core")
      (do (call check_async_basics loop port))
      (do))
    (if (str.eq scen "resolve_paths")
      (do (call check_resolve_paths loop port))
      (do))
    (if (str.eq scen "fallback")
      (do (call check_fallback loop port silent_port))
      (do))
    (if (str.eq scen "cache_integration")
      (do (call check_cache_integration loop port))
      (do))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let scen (call env_get "ANIO_DNS_CACHE_SCENARIO"))
    (if (or (str.eq scen "") (str.eq scen "unit"))
      (do (call run_unit_tests))
      (do (call run_loop_scenario scen (const u32 @PORT@) (const u32 @SILENT_PORT@))))
    (call println_string "anio dns cache smoke ok")
    (return (const u32 0))))
'''


def make_source(port, silent_port, resolv_path, missing_path):
    return (
        SOURCE_TEMPLATE
        .replace("@ANIO@", str(ANIO))
        .replace("@ANIO_DNS@", str(ANIO_DNS))
        .replace("@PORT@", str(port))
        .replace("@SILENT_PORT@", str(silent_port))
        .replace("@RESOLV_PATH@", str(resolv_path))
        .replace("@MISSING_PATH@", str(missing_path))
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
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")
    if not ANIO_DNS.exists():
        fail(f"anio dns module missing at {ANIO_DNS}")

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
        with tempfile.TemporaryDirectory(prefix="anio-dns-cache-") as td:
            resolv = Path(td) / "resolv.conf"
            resolv.write_text(
                "# test config\nsearch example.test\n"
                "nameserver 198.51.100.1\n"
                "nameserver 203.0.113.53\n"
                "options attempts:4 timeout:1\n",
                encoding="utf-8",
            )
            missing = Path(td) / "does-not-exist.conf"
            src = Path(td) / "anio_dns_cache_smoke.anl"
            src.write_text(
                make_source(mock.port, silent.port, resolv, missing),
                encoding="utf-8",
            )

            exe = Path(td) / "anio_dns_cache_smoke"
            run_checked(
                "native build",
                [str(ANLANG), "build", str(src), "-o", str(exe)],
                base_env,
            )
            if not exe.exists():
                fail("native build did not produce executable")

            active_backends = []
            total_queries = 0
            total_dropped = 0
            total_silent = 0
            scenarios = (
                ("unit", ("epoll",)),
                ("async_core", ("epoll", "io_uring")),
                ("resolve_paths", ("epoll", "io_uring")),
                ("fallback", ("epoll", "io_uring")),
                ("cache_integration", ("epoll", "io_uring")),
            )
            for scenario, backends in scenarios:
                for backend in backends:
                    for mode, cmd in (
                        ("interpreter", [str(ANLANG), "run", str(src)]),
                        ("native", [str(exe)]),
                    ):
                        env = base_env.copy()
                        env["ANIO_BACKEND"] = backend
                        env["ANIO_DNS_CACHE_SCENARIO"] = scenario
                        mock.reset()
                        silent.reset()
                        proc = run_checked(
                            f"{scenario}/{backend}/{mode}", cmd, env
                        )
                        total_queries += mock.queries
                        total_dropped += mock.dropped
                        total_silent += silent.queries
                        out = proc.stdout.decode("utf-8", "replace")
                        if "anio dns cache smoke ok" not in out:
                            fail(f"{scenario}/{backend}/{mode} missing success marker",
                                 proc.stdout + proc.stderr)
                        if scenario == "unit":
                            continue
                        if "backend=1" not in out and "backend=3" not in out:
                            fail(f"{scenario}/{backend}/{mode} missing backend marker",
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
                                fail("io_uring run neither used backend 3 nor reported skip",
                                     proc.stdout + proc.stderr)
    finally:
        mock.stop()
        mock.join(timeout=1.0)
        silent.stop()
        silent.join(timeout=1.0)

    uniq = sorted(set(active_backends))
    print(
        "anio dns cache smoke ok "
        f"(interpreter + native, backends={uniq}, mock queries={total_queries}, "
        f"dropped={total_dropped}, silent queries={total_silent})"
    )


if __name__ == "__main__":
    main()
