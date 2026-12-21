#!/usr/bin/env python3
"""Smoke-test AnLang anio.dns wire codec, cache, resolver config and async UDP queries.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes against a local Python UDP
DNS mock server.

Run from the repository root:
    python3 tests/anio_dns_smoke.py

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
ANIO_UDP = REPO / "src" / "anio_udp.anl"
ANIO_DNS = REPO / "src" / "anio_dns.anl"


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


def _answer_a(name_bytes, qid, rdata, ttl, rtype, flags=0x8180):
    header = struct.pack(">HHHHHH", qid, flags, 1, 1, 0, 0)
    ans = b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, ttl, len(rdata)) + rdata
    return header + name_bytes + ans


def _question(qname, qtype):
    wire = b""
    for lab in qname.split("."):
        b = lab.encode("ascii")
        wire += bytes([len(b)]) + b
    return wire + b"\x00" + struct.pack(">HH", qtype, 1)


class MockDNS(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.stop_evt = threading.Event()
        self.queries = 0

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

    def handle(self, data, addr):
        if len(data) < 12:
            return
        qid = struct.unpack(">H", data[0:2])[0]
        qname, qtype, off = _parse_qname(data)
        if qname is None:
            return
        self.queries += 1
        question = data[12:off + 4]
        if qname == "slow.test":
            return
        if qname == "bad.test":
            self.sock.sendto(b"\x12\x34\x81", addr)
            return
        if qname == "nx.test":
            self.sock.sendto(
                struct.pack(">HHHHHH", qid, 0x8183, 1, 0, 0, 0) + question, addr
            )
            return
        if qname == "tc.test":
            self.sock.sendto(
                struct.pack(">HHHHHH", qid, 0x8380, 1, 0, 0, 0) + question, addr
            )
            return
        if qname == "wrongid.test":
            bad_id = (qid + 1) & 0xFFFF
            self.sock.sendto(
                struct.pack(">HHHHHH", bad_id, 0x8180, 1, 1, 0, 0)
                + question
                + b"\xc0\x0c"
                + struct.pack(">HHIH", 1, 1, 30, 4)
                + bytes([192, 0, 2, 9]),
                addr,
            )
            return
        if qname == "a.test" or qtype == 1:
            rdata = bytes([192, 0, 2, 7])
            self.sock.sendto(_answer_a(question, qid, rdata, 60, 1), addr)
            return
        if qname == "aaaa.test" or qtype == 28:
            rdata = bytes.fromhex("20010db8000000000000000000000001")
            self.sock.sendto(_answer_a(question, qid, rdata, 120, 28), addr)
            return
        if qname == "cname.test" or qtype == 5:
            # question is 05 "cname" 04 "test" 00 ...; offset 18 points at "test"
            rdata = b"\x05alias\xc0\x12"
            self.sock.sendto(_answer_a(question, qid, rdata, 300, 5), addr)
            return
        rdata = bytes([127, 0, 0, 1])
        self.sock.sendto(_answer_a(question, qid, rdata, 30, 1), addr)

    def stop(self):
        self.stop_evt.set()
        try:
            self.sock.close()
        except OSError:
            pass


SOURCE_TEMPLATE = r'''(anl 1
  (module anio_dns_smoke)
  (import "@ANIO@" (only loop_new loop_free poll op_state op_kind op_token
                          op_result op_error op_aux op_cancel op_finish
                          op_pending_count completion_count completion_op
                          completion_kind completion_result completion_error
                          clear_completions err_timeout))
  (import "@ANIO_DNS@" (only build_query parse_response result_valid result_free
                              result_id result_rcode result_truncated
                              result_question_name result_question_type
                              result_question_class result_answer_count
                              result_answer_owner result_answer_type
                              result_answer_class result_answer_ttl
                              result_answer_rdata result_answer_ipv4
                              result_answer_ipv6 result_answer_cname
                              result_min_ttl qtype_a qtype_aaaa qtype_cname
                              qclass_in rcode_nxdomain kind_query
                              resolver_new resolver_parse_text resolver_load
                              resolver_ip resolver_port resolver_free
                              cache_new cache_free cache_count cache_capacity
                              cache_put cache_get cache_ttl cache_remove
                              cache_clear submit_query submit_query_with
                              op_response take_result resolve_with
                              max_udp_packet))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only length is_empty byte_at repeat println_string))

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

  (fn put_bytes
    (params (h i64) (s string)) (ret bool) (effects alloc)
    (return (bytes.append_str h s)))

  (fn put_qname_byte
    (params (h i64) (b u32)) (ret bool) (effects alloc)
    (return (bytes.append_u8 h b)))

  (fn put_ptr12
    (params (h i64)) (ret bool) (effects alloc)
    (let a (bytes.append_u8 h (const u32 192)))
    (let b (bytes.append_u8 h (const u32 12)))
    (return (and a b)))

  (fn put_ptr18
    (params (h i64)) (ret bool) (effects alloc)
    (let a (bytes.append_u8 h (const u32 192)))
    (let b (bytes.append_u8 h (const u32 18)))
    (return (and a b)))

  (fn finish_pkt
    (params (h i64)) (ret string) (effects alloc)
    (let s (bytes.to_string h))
    (bytes.free h)
    (return s))

  (fn build_a_resp
    (params (id u16) (ttl u64) (flags u32)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h flags)))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_bytes h "\u{01}a\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_ptr12 h)))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h ttl)))
    (set ok (and ok (call put_u16be h (const u32 4))))
    (set ok (and ok (call put_qname_byte h (const u32 192))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 2))))
    (set ok (and ok (call put_qname_byte h (const u32 7))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_aaaa_resp
    (params (id u16)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33024))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_bytes h "\u{04}aaaa\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 28))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_ptr12 h)))
    (set ok (and ok (call put_u16be h (const u32 28))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h (const u64 120))))
    (set ok (and ok (call put_u16be h (const u32 16))))
    (set ok (and ok (call put_qname_byte h (const u32 32))))
    (set ok (and ok (call put_qname_byte h (const u32 1))))
    (set ok (and ok (call put_qname_byte h (const u32 13))))
    (set ok (and ok (call put_qname_byte h (const u32 184))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 1))))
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
    (set ok (and ok (call put_bytes h "\u{05}cname\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 5))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_ptr12 h)))
    (set ok (and ok (call put_u16be h (const u32 5))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h (const u64 300))))
    (set ok (and ok (call put_u16be h (const u32 8))))
    (set ok (and ok (call put_qname_byte h (const u32 5))))
    (set ok (and ok (call put_bytes h "alias")))
    (set ok (and ok (call put_ptr18 h)))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_multi_resp
    (params (id u16)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 128)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33024))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 2))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_bytes h "\u{01}a\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    ; answer 1 ttl 60 192.0.2.1
    (set ok (and ok (call put_ptr12 h)))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h (const u64 60))))
    (set ok (and ok (call put_u16be h (const u32 4))))
    (set ok (and ok (call put_qname_byte h (const u32 192))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 2))))
    (set ok (and ok (call put_qname_byte h (const u32 1))))
    ; answer 2 ttl 30 192.0.2.2
    (set ok (and ok (call put_ptr12 h)))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u32be h (const u64 30))))
    (set ok (and ok (call put_u16be h (const u32 4))))
    (set ok (and ok (call put_qname_byte h (const u32 192))))
    (set ok (and ok (call put_qname_byte h (const u32 0))))
    (set ok (and ok (call put_qname_byte h (const u32 2))))
    (set ok (and ok (call put_qname_byte h (const u32 2))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_nx_resp
    (params (id u16)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 64)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33155))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_bytes h "\u{02}nx\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn build_tc_resp
    (params (id u16)) (ret string) (effects alloc abort)
    (let h (bytes.new (const u64 64)))
    (let ok (const bool true))
    (set ok (and ok (call put_u16be h (cast wrap u32 id))))
    (set ok (and ok (call put_u16be h (const u32 33664))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_u16be h (const u32 0))))
    (set ok (and ok (call put_bytes h "\u{02}tc\u{04}test\u{00}")))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (set ok (and ok (call put_u16be h (const u32 1))))
    (assert_true ok)
    (return (call finish_pkt h)))

  (fn check_bad
    (params (p string)) (ret unit) (effects alloc abort)
    (assert_eq_i64 (call parse_response p) (const i64 0))
    (return (const unit)))

  (fn wait_query
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (let running (const bool true))
    (while (and running (lt tries (const u64 300))) (do
      (if (eq (call op_state loop op) (const u32 1))
        (do
          (let p (call poll loop (const i64 10)))
          (set tries (add tries (const u64 1))))
        (do (set running (const bool false))))))
    (assert_true (lt tries (const u64 300)))
    (assert_eq_u32 (call op_state loop op) (const u32 2))
    (return (const unit)))

  (fn check_a_query
    (params (loop i64) (port u32) (tok u64) (use_resolver bool) (res i64))
    (ret unit) (effects io alloc abort)
    (let op (const i64 -1))
    (if use_resolver
      (do (set op (call submit_query_with loop res "a.test" (call qtype_a) tok (const i64 2000))))
      (do (set op (call submit_query loop "127.0.0.1" port "a.test" (call qtype_a) tok (const i64 2000)))))
    (assert_true (gt op (const i64 0)))
    (assert_eq_u32 (call op_kind loop op) (call kind_query))
    (assert_eq_u64 (call op_token loop op) tok)
    (assert_eq_u32 (call op_state loop op) (const u32 1))
    (assert_true (gt (call op_aux loop op (const u64 0)) (const u64 0)))
    (call wait_query loop op)
    (assert_eq_i64 (call op_error loop op) (const i64 0))
    (assert_true (gt (call op_result loop op) (const i64 0)))
    (assert_eq_u64 (call op_aux loop op (const u64 0)) (const u64 0))
    (let raw (call op_response loop op))
    (assert_true (gt (call length raw) (const u64 12)))
    (let r (call take_result loop op))
    (assert_true (gt r (const i64 0)))
    (assert_true (call result_valid r))
    (assert_eq_u64 (call result_id r)
      (band (cast wrap u64 op) (const u64 65535)))
    (assert_eq_u64 (call result_rcode r) (const u64 0))
    (assert_false (call result_truncated r))
    (assert_eq_string (call result_question_name r) "a.test")
    (assert_eq_u64 (call result_question_type r) (const u64 1))
    (assert_eq_u64 (call result_question_class r) (const u64 1))
    (assert_eq_u64 (call result_answer_count r) (const u64 1))
    (assert_eq_string (call result_answer_owner r (const u64 0)) "a.test")
    (assert_eq_u64 (call result_answer_type r (const u64 0)) (const u64 1))
    (assert_eq_u64 (call result_answer_class r (const u64 0)) (const u64 1))
    (assert_eq_u64 (call result_answer_ttl r (const u64 0)) (const u64 60))
    (assert_eq_string (call result_answer_ipv4 r (const u64 0)) "192.0.2.7")
    (assert_eq_string (call result_answer_ipv6 r (const u64 0)) "")
    (assert_eq_string (call result_answer_cname r (const u64 0)) "")
    (assert_eq_u64 (call result_min_ttl r) (const u64 60))
    (call result_free r)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    ; --- wire build vectors ---
    (let q (call build_query (const u16 4660) "example.com" (call qtype_a)))
    (assert_eq_u64 (call length q) (const u64 29))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 0))) (const u64 18))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 1))) (const u64 52))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 2))) (const u64 1))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 5))) (const u64 1))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 12))) (const u64 7))
    (assert_eq_string (str.slice q (const u64 13) (const u64 7)) "example")
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 20))) (const u64 3))
    (assert_eq_string (str.slice q (const u64 21) (const u64 3)) "com")
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 24))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 25))) (const u64 0))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 26))) (const u64 1))
    (assert_eq_u64 (cast wrap u64 (call byte_at q (const u64 28))) (const u64 1))
    (let qt_dot (call build_query (const u16 4660) "example.com." (call qtype_a)))
    (assert_eq_string qt_dot q)
    (let qaaaa (call build_query (const u16 1) "example.com" (call qtype_aaaa)))
    (assert_eq_u64 (cast wrap u64 (call byte_at qaaaa (const u64 26))) (const u64 28))
    (let qcname (call build_query (const u16 1) "example.com" (call qtype_cname)))
    (assert_eq_u64 (cast wrap u64 (call byte_at qcname (const u64 26))) (const u64 5))
    (assert_eq_string (call build_query (const u16 1) "" (call qtype_a)) "")
    (assert_eq_string (call build_query (const u16 1) "." (call qtype_a)) "")
    (assert_eq_string (call build_query (const u16 1) "a..b" (call qtype_a)) "")
    (assert_eq_string (call build_query (const u16 1) "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" (call qtype_a)) "")
    (assert_eq_string (call build_query (const u16 1) "example.com" (const u16 99)) "")
    (assert_eq_string (call build_query (const u16 1) (call repeat "a." (const u64 130)) (call qtype_a)) "")

    ; --- wire parse vectors (A, AAAA, CNAME, multi, rcode, TC) ---
    (let ra (call parse_response (call build_a_resp (const u16 4660) (const u64 60) (const u32 33024))))
    (assert_true (gt ra (const i64 0)))
    (assert_eq_u64 (call result_id ra) (const u64 4660))
    (assert_eq_u64 (call result_rcode ra) (const u64 0))
    (assert_false (call result_truncated ra))
    (assert_eq_string (call result_question_name ra) "a.test")
    (assert_eq_u64 (call result_answer_count ra) (const u64 1))
    (assert_eq_string (call result_answer_owner ra (const u64 0)) "a.test")
    (assert_eq_u64 (call result_answer_type ra (const u64 0)) (const u64 1))
    (assert_eq_u64 (call result_answer_ttl ra (const u64 0)) (const u64 60))
    (assert_eq_u64 (call length (call result_answer_rdata ra (const u64 0))) (const u64 4))
    (assert_eq_string (call result_answer_ipv4 ra (const u64 0)) "192.0.2.7")
    (assert_eq_string (call result_answer_owner ra (const u64 1)) "")
    (call result_free ra)
    (let raaaa (call parse_response (call build_aaaa_resp (const u16 7))))
    (assert_true (gt raaaa (const i64 0)))
    (assert_eq_u64 (call result_answer_type raaaa (const u64 0)) (const u64 28))
    (assert_eq_string (call result_answer_ipv6 raaaa (const u64 0)) "2001:db8::1")
    (assert_eq_string (call result_answer_ipv4 raaaa (const u64 0)) "")
    (call result_free raaaa)
    (let rc (call parse_response (call build_cname_resp (const u16 8))))
    (assert_true (gt rc (const i64 0)))
    (assert_eq_u64 (call result_answer_type rc (const u64 0)) (const u64 5))
    (assert_eq_string (call result_answer_cname rc (const u64 0)) "alias.test")
    (assert_eq_string (call result_answer_rdata rc (const u64 0)) "alias.test")
    (assert_eq_u64 (call result_answer_ttl rc (const u64 0)) (const u64 300))
    (call result_free rc)
    (let rm (call parse_response (call build_multi_resp (const u16 9))))
    (assert_true (gt rm (const i64 0)))
    (assert_eq_u64 (call result_answer_count rm) (const u64 2))
    (assert_eq_u64 (call result_answer_ttl rm (const u64 0)) (const u64 60))
    (assert_eq_string (call result_answer_ipv4 rm (const u64 0)) "192.0.2.1")
    (assert_eq_string (call result_answer_ipv4 rm (const u64 1)) "192.0.2.2")
    (assert_eq_u64 (call result_answer_ttl rm (const u64 1)) (const u64 30))
    (assert_eq_u64 (call result_min_ttl rm) (const u64 30))
    (call result_free rm)
    (let rnx (call parse_response (call build_nx_resp (const u16 10))))
    (assert_true (gt rnx (const i64 0)))
    (assert_eq_u64 (call result_rcode rnx) (cast wrap u64 (call rcode_nxdomain)))
    (assert_eq_u64 (call result_answer_count rnx) (const u64 0))
    (assert_eq_u64 (call result_min_ttl rnx) (const u64 0))
    (call result_free rnx)
    (let rtc (call parse_response (call build_tc_resp (const u16 11))))
    (assert_true (gt rtc (const i64 0)))
    (assert_true (call result_truncated rtc))
    (call result_free rtc)

    ; --- malformed packets ---
    (call check_bad "")
    (call check_bad "12345678901")
    ; header only, QR=0
    (let hb (bytes.new (const u64 32)))
    (let hok (const bool true))
    (set hok (and hok (call put_u16be hb (const u32 1))))
    (set hok (and hok (call put_u16be hb (const u32 256))))
    (set hok (and hok (call put_u16be hb (const u32 0))))
    (set hok (and hok (call put_u16be hb (const u32 0))))
    (set hok (and hok (call put_u16be hb (const u32 0))))
    (set hok (and hok (call put_u16be hb (const u32 0))))
    (assert_true hok)
    (let badq (call finish_pkt hb))
    (call check_bad badq)
    ; QR=1 qd=1 but truncated question name
    (let ht (bytes.new (const u64 64)))
    (let tok (const bool true))
    (set tok (and tok (call put_u16be ht (const u32 1))))
    (set tok (and tok (call put_u16be ht (const u32 33024))))
    (set tok (and tok (call put_u16be ht (const u32 1))))
    (set tok (and tok (call put_u16be ht (const u32 0))))
    (set tok (and tok (call put_u16be ht (const u32 0))))
    (set tok (and tok (call put_u16be ht (const u32 0))))
    (set tok (and tok (call put_bytes ht "\u{05}ab")))
    (assert_true tok)
    (let badt (call finish_pkt ht))
    (call check_bad badt)
    ; bad label type 0x40
    (let hl (bytes.new (const u64 64)))
    (let lok (const bool true))
    (set lok (and lok (call put_u16be hl (const u32 1))))
    (set lok (and lok (call put_u16be hl (const u32 33024))))
    (set lok (and lok (call put_u16be hl (const u32 1))))
    (set lok (and lok (call put_u16be hl (const u32 0))))
    (set lok (and lok (call put_u16be hl (const u32 0))))
    (set lok (and lok (call put_u16be hl (const u32 0))))
    (set lok (and lok (call put_qname_byte hl (const u32 64))))
    (assert_true lok)
    (let badl (call finish_pkt hl))
    (call check_bad badl)
    ; compression pointer out of range and loop
    (let hp (bytes.new (const u64 64)))
    (let pok (const bool true))
    (set pok (and pok (call put_u16be hp (const u32 1))))
    (set pok (and pok (call put_u16be hp (const u32 33024))))
    (set pok (and pok (call put_u16be hp (const u32 1))))
    (set pok (and pok (call put_u16be hp (const u32 0))))
    (set pok (and pok (call put_u16be hp (const u32 0))))
    (set pok (and pok (call put_u16be hp (const u32 0))))
    (set pok (and pok (call put_qname_byte hp (const u32 192))))
    (set pok (and pok (call put_qname_byte hp (const u32 255))))
    (assert_true pok)
    (let badp (call finish_pkt hp))
    (call check_bad badp)
    (let hl2 (bytes.new (const u64 64)))
    (let l2ok (const bool true))
    (set l2ok (and l2ok (call put_u16be hl2 (const u32 1))))
    (set l2ok (and l2ok (call put_u16be hl2 (const u32 33024))))
    (set l2ok (and l2ok (call put_u16be hl2 (const u32 1))))
    (set l2ok (and l2ok (call put_u16be hl2 (const u32 0))))
    (set l2ok (and l2ok (call put_u16be hl2 (const u32 0))))
    (set l2ok (and l2ok (call put_u16be hl2 (const u32 0))))
    (set l2ok (and l2ok (call put_qname_byte hl2 (const u32 192))))
    (set l2ok (and l2ok (call put_qname_byte hl2 (const u32 12))))
    (assert_true l2ok)
    (let badloop (call finish_pkt hl2))
    (call check_bad badloop)
    ; A answer with rdlength 3 (rdata truncated/invalid)
    (let ha (bytes.new (const u64 128)))
    (let aok (const bool true))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_u16be ha (const u32 33024))))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_u16be ha (const u32 0))))
    (set aok (and aok (call put_u16be ha (const u32 0))))
    (set aok (and aok (call put_bytes ha "\u{01}a\u{04}test\u{00}")))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_ptr12 ha)))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_u16be ha (const u32 1))))
    (set aok (and aok (call put_u32be ha (const u64 60))))
    (set aok (and aok (call put_u16be ha (const u32 3))))
    (set aok (and aok (call put_qname_byte ha (const u32 192))))
    (set aok (and aok (call put_qname_byte ha (const u32 0))))
    (set aok (and aok (call put_qname_byte ha (const u32 2))))
    (assert_true aok)
    (let bada (call finish_pkt ha))
    (call check_bad bada)
    ; answer count over the parser bound (513)
    (let hc (bytes.new (const u64 32)))
    (let cok (const bool true))
    (set cok (and cok (call put_u16be hc (const u32 1))))
    (set cok (and cok (call put_u16be hc (const u32 33024))))
    (set cok (and cok (call put_u16be hc (const u32 0))))
    (set cok (and cok (call put_u16be hc (const u32 513))))
    (set cok (and cok (call put_u16be hc (const u32 0))))
    (set cok (and cok (call put_u16be hc (const u32 0))))
    (assert_true cok)
    (let badc (call finish_pkt hc))
    (call check_bad badc)
    (assert_eq_u64 (call result_answer_count (const i64 0)) (const u64 0))
    (call result_free (const i64 0))

    ; --- resolver config ---
    (let rc1 (call resolver_new "127.0.0.1" (const u32 5353)))
    (assert_true (gt rc1 (const i64 0)))
    (assert_eq_string (call resolver_ip rc1) "127.0.0.1")
    (assert_eq_u32 (call resolver_port rc1) (const u32 5353))
    (call resolver_free rc1)
    (assert_eq_i64 (call resolver_new "" (const u32 53)) (const i64 0))
    (assert_eq_i64 (call resolver_new "999.1.1.1" (const u32 53)) (const i64 0))
    (assert_eq_i64 (call resolver_new "1.2.3" (const u32 53)) (const i64 0))
    (assert_eq_i64 (call resolver_new "1.2.3.4" (const u32 70000)) (const i64 0))
    (let rct (call resolver_parse_text "# comment\nsearch local\nnameserver 10.0.0.2\nnameserver 192.0.2.53\n"))
    (assert_true (gt rct (const i64 0)))
    (assert_eq_string (call resolver_ip rct) "10.0.0.2")
    (assert_eq_u32 (call resolver_port rct) (const u32 53))
    (call resolver_free rct)
    (let rct2 (call resolver_parse_text "nameserver 999.0.0.1 ; bad\nnameserver 127.0.0.53\n"))
    (assert_true (gt rct2 (const i64 0)))
    (assert_eq_string (call resolver_ip rct2) "127.0.0.53")
    (call resolver_free rct2)
    (assert_eq_i64 (call resolver_parse_text "options ndots:1\n") (const i64 0))
    (let rcf (call resolver_load "@RESOLV_PATH@"))
    (assert_true (gt rcf (const i64 0)))
    (assert_eq_string (call resolver_ip rcf) "198.51.100.1")
    (call resolver_free rcf)
    (assert_eq_i64 (call resolver_load "@MISSING_PATH@") (const i64 0))

    ; --- cache ---
    (assert_eq_i64 (call cache_new (const u64 0)) (const i64 0))
    (assert_eq_i64 (call cache_new (const u64 65)) (const i64 0))
    (let cache (call cache_new (const u64 2)))
    (assert_true (gt cache (const i64 0)))
    (assert_eq_u64 (call cache_capacity cache) (const u64 2))
    (assert_eq_u64 (call cache_count cache) (const u64 0))
    (let now (const u64 1000000000000))
    (assert_true (call cache_put cache "Example.COM." (call qtype_a) "resp-one" (const u64 10) now))
    (assert_eq_u64 (call cache_count cache) (const u64 1))
    (assert_eq_string (call cache_get cache "example.com" (call qtype_a) (add now (const u64 1000000000))) "resp-one")
    (assert_eq_string (call cache_get cache "example.com" (call qtype_aaaa) now) "")
    (assert_eq_string (call cache_get cache "other.com" (call qtype_a) now) "")
    (assert_eq_i64 (call cache_ttl cache "example.com" (call qtype_a) (add now (const u64 1000000000))) (const i64 9))
    (assert_eq_string (call cache_get cache "example.com" (call qtype_a) (add now (const u64 10000000000))) "")
    (assert_eq_i64 (call cache_ttl cache "example.com" (call qtype_a) (add now (const u64 10000000000))) (const i64 -1))
    (assert_true (call cache_put cache "example.com" (call qtype_a) "resp-two" (const u64 100) now))
    (assert_eq_u64 (call cache_count cache) (const u64 1))
    (assert_eq_string (call cache_get cache "example.com" (call qtype_a) (add now (const u64 2000000000))) "resp-two")
    (assert_true (call cache_put cache "k2.test" (call qtype_a) "resp-k2" (const u64 100) now))
    (assert_eq_u64 (call cache_count cache) (const u64 2))
    (assert_true (call cache_put cache "k3.test" (call qtype_a) "resp-k3" (const u64 100) now))
    (assert_eq_u64 (call cache_count cache) (const u64 2))
    (assert_eq_string (call cache_get cache "k3.test" (call qtype_a) (add now (const u64 3000000000))) "resp-k3")
    (assert_true (call cache_remove cache "k3.test" (call qtype_a)))
    (assert_false (call cache_remove cache "k3.test" (call qtype_a)))
    (assert_eq_u64 (call cache_count cache) (const u64 1))
    (call cache_clear cache)
    (assert_eq_u64 (call cache_count cache) (const u64 0))
    (call cache_free cache)

    ; --- async queries against the mock UDP resolver ---
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (call check_a_query loop (const u32 @PORT@) (const u64 701) (const bool false) (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_query))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let c0op (call completion_op loop (const u64 0)))
    (assert_true (gt c0op (const i64 0)))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))

    (let op_aaaa (call submit_query loop "127.0.0.1" (const u32 @PORT@) "aaaa.test" (call qtype_aaaa) (const u64 702) (const i64 2000)))
    (assert_true (gt op_aaaa (const i64 0)))
    (call wait_query loop op_aaaa)
    (let r6 (call take_result loop op_aaaa))
    (assert_true (gt r6 (const i64 0)))
    (assert_eq_string (call result_answer_ipv6 r6 (const u64 0)) "2001:db8::1")
    (assert_eq_u64 (call result_answer_ttl r6 (const u64 0)) (const u64 120))
    (call result_free r6)
    (let cl (call clear_completions loop))

    (let op_cn (call submit_query loop "127.0.0.1" (const u32 @PORT@) "cname.test" (call qtype_cname) (const u64 703) (const i64 2000)))
    (assert_true (gt op_cn (const i64 0)))
    (call wait_query loop op_cn)
    (let rcn (call take_result loop op_cn))
    (assert_true (gt rcn (const i64 0)))
    (assert_eq_string (call result_answer_cname rcn (const u64 0)) "alias.test")
    (call result_free rcn)
    (let cl2 (call clear_completions loop))

    (let op_nx (call submit_query loop "127.0.0.1" (const u32 @PORT@) "nx.test" (call qtype_a) (const u64 704) (const i64 2000)))
    (assert_true (gt op_nx (const i64 0)))
    (call wait_query loop op_nx)
    (let rnx2 (call take_result loop op_nx))
    (assert_true (gt rnx2 (const i64 0)))
    (assert_eq_u64 (call result_rcode rnx2) (cast wrap u64 (call rcode_nxdomain)))
    (call result_free rnx2)
    (let cl3 (call clear_completions loop))

    (let op_tc (call submit_query loop "127.0.0.1" (const u32 @PORT@) "tc.test" (call qtype_a) (const u64 705) (const i64 2000)))
    (assert_true (gt op_tc (const i64 0)))
    (call wait_query loop op_tc)
    (let rtc2 (call take_result loop op_tc))
    (assert_true (gt rtc2 (const i64 0)))
    (assert_true (call result_truncated rtc2))
    (call result_free rtc2)
    (let cl4 (call clear_completions loop))

    ; malformed response and transaction-id mismatch are rejected by take_result
    (let op_bad (call submit_query loop "127.0.0.1" (const u32 @PORT@) "bad.test" (call qtype_a) (const u64 706) (const i64 2000)))
    (assert_true (gt op_bad (const i64 0)))
    (call wait_query loop op_bad)
    (assert_eq_i64 (call op_error loop op_bad) (const i64 0))
    (assert_eq_i64 (call op_result loop op_bad) (const i64 3))
    (assert_eq_i64 (call take_result loop op_bad) (const i64 0))
    (let cl5 (call clear_completions loop))

    (let op_wid (call submit_query loop "127.0.0.1" (const u32 @PORT@) "wrongid.test" (call qtype_a) (const u64 707) (const i64 2000)))
    (assert_true (gt op_wid (const i64 0)))
    (call wait_query loop op_wid)
    (assert_eq_i64 (call op_error loop op_wid) (const i64 0))
    (assert_eq_i64 (call take_result loop op_wid) (const i64 0))
    (let cl6 (call clear_completions loop))

    ; deadline timeout via op model (err_timeout == 110)
    (let op_to (call submit_query loop "127.0.0.1" (const u32 @PORT@) "slow.test" (call qtype_a) (const u64 708) (const i64 60)))
    (assert_true (gt op_to (const i64 0)))
    (assert_true (gt (call op_aux loop op_to (const u64 0)) (const u64 0)))
    (let to_tries (const u64 0))
    (let to_run (const bool true))
    (while (and to_run (lt to_tries (const u64 100))) (do
      (if (eq (call op_state loop op_to) (const u32 1))
        (do
          (let tp (call poll loop (const i64 20)))
          (set to_tries (add to_tries (const u64 1))))
        (do (set to_run (const bool false))))))
    (assert_false to_run)
    (assert_eq_u32 (call op_state loop op_to) (const u32 2))
    (assert_eq_i64 (call op_error loop op_to) (call err_timeout))
    (assert_eq_i64 (call op_result loop op_to) (const i64 0))
    (assert_eq_i64 (call take_result loop op_to) (const i64 0))
    (assert_eq_u64 (call op_aux loop op_to (const u64 0)) (const u64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_op loop (const u64 0)) op_to)
    (let cl7 (call clear_completions loop))

    ; deterministic cancellation closes the owned socket and appends no completion
    (let op_cancel_q (call submit_query loop "127.0.0.1" (const u32 @PORT@) "slow.test" (call qtype_a) (const u64 709) (const i64 2000)))
    (assert_true (gt op_cancel_q (const i64 0)))
    (assert_eq_u32 (call op_state loop op_cancel_q) (const u32 1))
    (assert_true (gt (call op_aux loop op_cancel_q (const u64 0)) (const u64 0)))
    (assert_true (call op_cancel loop op_cancel_q))
    (assert_eq_u32 (call op_state loop op_cancel_q) (const u32 3))
    (assert_false (call op_cancel loop op_cancel_q))
    (assert_false (call op_finish loop op_cancel_q (const i64 0) (const i64 0)))
    (assert_eq_i64 (call take_result loop op_cancel_q) (const i64 0))
    (assert_eq_u64 (call op_aux loop op_cancel_q (const u64 0)) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (let cp (call poll loop (const i64 20)))
    (assert_eq_u64 (call completion_count loop) (const u64 0))

    ; resolver config handle integration + convenience resolve_with
    (let rcfg (call resolver_new "127.0.0.1" (const u32 @PORT@)))
    (assert_true (gt rcfg (const i64 0)))
    (call check_a_query loop (const u32 @PORT@) (const u64 710) (const bool true) rcfg)
    (let cl8 (call clear_completions loop))
    (let rconv (call resolve_with loop rcfg "a.test" (call qtype_a) (const i64 2000)))
    (assert_true (gt rconv (const i64 0)))
    (assert_eq_string (call result_answer_ipv4 rconv (const u64 0)) "192.0.2.7")
    (call result_free rconv)
    (let cl9 (call clear_completions loop))
    (call resolver_free rcfg)
    (assert_eq_i64 (call submit_query_with loop (const i64 0) "a.test" (call qtype_a) (const u64 711) (const i64 100)) (const i64 -1))
    (assert_eq_i64 (call submit_query loop "127.0.0.1" (const u32 @PORT@) "" (call qtype_a) (const u64 712) (const i64 100)) (const i64 -1))
    (assert_true (gt (call max_udp_packet) (const u64 512)))

    (call loop_free loop)
    (call println_string "anio dns smoke ok")
    (return (const u32 0))))
'''


def make_source(port, resolv_path, missing_path):
    return (
        SOURCE_TEMPLATE
        .replace("@ANIO@", str(ANIO))
        .replace("@ANIO_DNS@", str(ANIO_DNS))
        .replace("@PORT@", str(port))
        .replace("@RESOLV_PATH@", str(resolv_path))
        .replace("@MISSING_PATH@", str(missing_path))
        .replace("(assert_", "(call assert_")
    )


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")
    if not ANIO_DNS.exists():
        fail(f"anio dns module missing at {ANIO_DNS}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    mock = MockDNS()
    mock.start()
    try:
        with tempfile.TemporaryDirectory(prefix="anio-dns-") as td:
            resolv = Path(td) / "resolv.conf"
            resolv.write_text(
                "# test config\nsearch example.test\nnameserver 198.51.100.1\n",
                encoding="utf-8",
            )
            missing = Path(td) / "does-not-exist.conf"
            src = Path(td) / "anio_dns_smoke.anl"
            src.write_text(make_source(mock.port, resolv, missing), encoding="utf-8")

            interp = subprocess.run(
                [str(ANLANG), "run", str(src)],
                cwd=str(REPO),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            check_clean("interpreter", interp)
            if b"anio dns smoke ok" not in interp.stdout:
                fail("interpreter output missing marker", interp.stdout + interp.stderr)

            exe = Path(td) / "anio_dns_smoke"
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
            if b"anio dns smoke ok" not in native.stdout:
                fail("native output missing marker", native.stdout + native.stderr)
    finally:
        mock.stop()
        mock.join(timeout=1.0)

    print(f"anio dns smoke ok (interpreter + native, mock queries={mock.queries})")


if __name__ == "__main__":
    main()
