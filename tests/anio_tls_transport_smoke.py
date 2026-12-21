#!/usr/bin/env python3
"""Smoke-test the anio.tls asynchronous TLS transport on real loopback TCP.

Runs a generated AnLang program through the interpreter (`anlangc run`) and
native (`anlangc build`) modes against local test servers:

- in-loop TLS client + server handshake, ALPN/SNI, multi-record echo, bounded
  max_len read buffering, and a read-op deadline timeout;
- external Python TLS server interop, session ticket resumption, close_notify
  EOF semantics, and hostname verification failure;
- raw TCP peers for handshake timeout (`err_timeout()`), deterministic cancel
  (wrapper and direct `op_cancel`), peer close during handshake, malformed TLS
  record failure, invalid handles/locals and provider error fallback.

Run from the repository root:
    python3 tests/anio_tls_transport_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import os
import socket
import ssl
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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_OP_TCP = REPO / "src" / "anio_op_tcp.anl"
ANIO_TLS = REPO / "src" / "anio_tls.anl"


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


def make_cert(tmp):
    cert = tmp / "cert.pem"
    key = tmp / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(key), "-out", str(cert), "-days", "2",
         "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


class ExternalTlsServer:
    """Loopback Python TLS server with echo/graceful-close/session tracking."""

    def __init__(self, cert, key):
        self.box = {"data": [], "info": [], "errors": [], "graceful": 0, "flood": 0}
        self.stop_ev = threading.Event()
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(str(cert), str(key))
        self.ctx.set_alpn_protocols(["http/1.1"])
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.handlers = []
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        while not self.stop_ev.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle, args=(conn,), daemon=True)
            self.handlers.append(t)
            t.start()

    def _handle(self, conn):
        try:
            conn.settimeout(5.0)
            with self.ctx.wrap_socket(conn, server_side=True) as s:
                self.box["info"].append({
                    "alpn": s.selected_alpn_protocol(),
                    "reused": s.session_reused,
                })
                while True:
                    data = s.recv(65536)
                    if not data:
                        break
                    self.box["data"].append(data)
                    if data == b"go-close":
                        s.sendall(b"close-ack")
                        self.box["graceful"] += 1
                        break
                    if data.startswith(b"flood"):
                        self.box["flood"] = self.box.get("flood", 0) + 1
                        total = len(data)
                        time.sleep(0.3)
                        try:
                            while True:
                                d2 = s.recv(65536)
                                if not d2:
                                    break
                                total += len(d2)
                        except (ssl.SSLError, OSError):
                            pass
                        self.box["flood_bytes"] = total
                        break
                    s.sendall(data)
        except Exception as exc:  # negative tests expect client aborts
            self.box["errors"].append(repr(exc))
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def finish(self):
        self.stop_ev.set()
        self.thread.join(timeout=2.0)
        for t in self.handlers:
            t.join(timeout=2.0)
        try:
            self.sock.close()
        except OSError:
            pass


class RawServer:
    """Raw TCP peer for silent/timeout, immediate-close and garbage cases."""

    def __init__(self, mode):
        self.mode = mode
        self.stop_ev = threading.Event()
        self.conns = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _client(self, conn):
        try:
            conn.settimeout(2.0)
            if self.mode == "silent":
                self.conns.append(conn)
                while not self.stop_ev.is_set():
                    time.sleep(0.05)
            elif self.mode == "closer":
                try:
                    conn.recv(4096)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass
            elif self.mode == "garbage":
                try:
                    conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    time.sleep(0.15)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass
        except Exception:
            pass

    def _run(self):
        while not self.stop_ev.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def finish(self):
        self.stop_ev.set()
        self.thread.join(timeout=2.0)
        for c in self.conns:
            try:
                c.close()
            except OSError:
                pass
        try:
            self.sock.close()
        except OSError:
            pass


def make_source(ports, cert, key, chunk):
    ext_port = ports["ext_port"]
    silent_port = ports["silent_port"]
    closer_port = ports["closer_port"]
    garbage_port = ports["garbage_port"]
    anio = str(ANIO)
    anio_tcp = str(ANIO_TCP)
    op_tcp = str(ANIO_OP_TCP)
    tls = str(ANIO_TLS)
    return f'''(anl 1
  (module anio_tls_transport_smoke)
  (import "{anio}"
    (only loop_new loop_free poll err_timeout clear_completions
          op_cancel completion_count completion_op completion_token completion_kind
          completion_result completion_error op_state op_kind op_result
          op_error op_pending_count))
  (import "{anio_tcp}" (only socket_v4 listen_v4 local_port (close tcp_close)))
  (import "{op_tcp}" (only submit_accept submit_connect))
  (import "{tls}"
    (only kind_handshake kind_read kind_write
          state_init state_handshaking state_established state_peer_closed
          state_closed state_failed state_invalid
          err_tls_invalid err_tls_handshake err_tls_verify
          err_tls_peer_closed err_tls_closed
          client_new client_new_ticket server_ctx_new server_ctx_free server_new
          handshake_start read_start write_start step cancel close op_data
          conn_state pending_op fd last_error provider_last_error error_name
          partial_writes would_block_count
          version cipher alpn_selected sni session_ticket session_set
          session_reused peer_cert_verified))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64
          assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only println_string))

  (fn wait_completions_n
    (params (loop i64) (target u64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) target)
                (lt tries (const u64 500))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (call assert_true (lt tries (const u64 500)))
    (call assert_eq_u64 (call completion_count loop) target)
    (return (const unit)))

  (fn wait_tls_op
    (params (loop i64) (conn i64) (op i64)) (ret i64)
    (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 800))) (do
      (let p (call poll loop (const i64 10)))
      (let st (call step loop conn))
      (set tries (add tries (const u64 1)))))
    (let st2 (call step loop conn))
    (call assert_true (ne (call op_state loop op) (const u32 1)))
    (return (call op_error loop op)))

  (fn drive_two
    (params (loop i64) (c i64) (s i64) (oc i64) (os i64)) (ret unit)
    (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (or (eq (call op_state loop oc) (const u32 1))
                    (eq (call op_state loop os) (const u32 1)))
                (lt tries (const u64 800))) (do
      (let p (call poll loop (const i64 10)))
      (let sc (call step loop c))
      (let ss (call step loop s))
      (set tries (add tries (const u64 1)))))
    (let sc2 (call step loop c))
    (let ss2 (call step loop s))
    (call assert_true (ne (call op_state loop oc) (const u32 1)))
    (call assert_true (ne (call op_state loop os) (const u32 1)))
    (return (const unit)))

  (fn connect_fd
    (params (loop i64) (port u32)) (ret i64) (effects io alloc abort)
    (let sock (call socket_v4))
    (call assert_true (gt sock (const i64 0)))
    (let op (call submit_connect loop sock "127.0.0.1" port
              (const u64 9001) (const i64 5000)))
    (call assert_true (gt op (const i64 0)))
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 500))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u32 (call op_state loop op) (const u32 2))
    (call assert_eq_i64 (call op_error loop op) (const i64 0))
    (return sock))

  (fn make_big
    (params (count u64)) (ret string) (effects alloc abort)
    (let sb (bytes.new (const u64 1024)))
    (call assert_true (gt sb (const i64 0)))
    (let bi (const u64 0))
    (while (lt bi count) (do
      (let ok (bytes.append_str sb "{chunk}"))
      (call assert_true ok)
      (set bi (add bi (const u64 1)))))
    (let out (bytes.slice_to_string sb (const u64 0) (bytes.len sb)))
    (bytes.free sb)
    (return out))

  (fn case_in_loop_echo
    (params (loop i64) (cert string) (key string)) (ret unit)
    (effects io alloc abort)
    (let listener (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (call assert_true (gt listener (const i64 0)))
    (let port_i (call local_port listener))
    (call assert_true (gt port_i (const i64 0)))
    (let port (cast wrap u32 port_i))
    (let cfd (call socket_v4))
    (call assert_true (gt cfd (const i64 0)))
    (let cleared0 (call clear_completions loop))
    (let oa (call submit_accept loop listener (const u64 1101) (const i64 5000)))
    (let oc (call submit_connect loop cfd "127.0.0.1" port
              (const u64 1102) (const i64 5000)))
    (call assert_true (gt oa (const i64 0)))
    (call assert_true (gt oc (const i64 0)))
    (call wait_completions_n loop (const u64 2))
    (call assert_eq_i64 (call op_error loop oa) (const i64 0))
    (call assert_eq_i64 (call op_error loop oc) (const i64 0))
    (let sfd (call op_result loop oa))
    (call assert_true (gt sfd (const i64 0)))
    (let cleared1 (call clear_completions loop))
    (let cconn (call client_new loop cfd "localhost" cert
                  (const bool true) "anio-tls,http/1.1"))
    (call assert_true (gt cconn (const i64 0)))
    (let sctx (call server_ctx_new cert key "anio-tls,http/1.1"))
    (call assert_true (gt sctx (const i64 0)))
    (let sconn (call server_new loop sfd sctx))
    (call assert_true (gt sconn (const i64 0)))
    (call server_ctx_free sctx)
    (call assert_eq_u64 (call conn_state cconn) (call state_init))
    (call assert_eq_u64 (call conn_state sconn) (call state_init))
    (call assert_eq_i64 (call pending_op cconn) (const i64 0))
    (call assert_eq_i64 (call fd cconn) cfd)
    (let hc (call handshake_start loop cconn (const u64 1201) (const i64 5000)))
    (let hs (call handshake_start loop sconn (const u64 1202) (const i64 5000)))
    (call assert_true (gt hc (const i64 0)))
    (call assert_true (gt hs (const i64 0)))
    (call assert_eq_u32 (call op_kind loop hc) (call kind_handshake))
    (call assert_eq_i64 (call pending_op cconn) hc)
    (call drive_two loop cconn sconn hc hs)
    (call assert_eq_u32 (call op_state loop hc) (const u32 2))
    (call assert_eq_i64 (call op_error loop hc) (const i64 0))
    (call assert_eq_u32 (call op_state loop hs) (const u32 2))
    (call assert_eq_i64 (call op_error loop hs) (const i64 0))
    (call assert_eq_u64 (call conn_state cconn) (call state_established))
    (call assert_eq_u64 (call conn_state sconn) (call state_established))
    (call assert_eq_i64 (call pending_op cconn) (const i64 0))
    (call assert_true (gt (str.len (call version cconn)) (const u64 0)))
    (call assert_true (gt (str.len (call cipher cconn)) (const u64 0)))
    (call assert_eq_string (call alpn_selected cconn) "anio-tls")
    (call assert_eq_string (call alpn_selected sconn) "anio-tls")
    (call assert_eq_string (call sni sconn) "localhost")
    (call assert_true (call peer_cert_verified cconn))

    ; Echo roundtrip.
    (let msg "hello-tls-in-loop")
    (let r1 (call read_start loop sconn (const u64 128) (const u64 1302)
               (const i64 5000)))
    (call assert_true (gt r1 (const i64 0)))
    (call assert_eq_u32 (call op_kind loop r1) (call kind_read))
    (let w1 (call write_start loop cconn msg (const u64 1301) (const i64 5000)))
    (call assert_true (gt w1 (const i64 0)))
    (call assert_eq_u32 (call op_kind loop w1) (call kind_write))
    (call drive_two loop cconn sconn w1 r1)
    (call assert_eq_i64 (call op_error loop w1) (const i64 0))
    (call assert_eq_i64 (call op_result loop w1)
      (cast wrap i64 (str.len msg)))
    (call assert_eq_i64 (call op_error loop r1) (const i64 0))
    (call assert_eq_i64 (call op_result loop r1)
      (cast wrap i64 (str.len msg)))
    (call assert_eq_string (call op_data loop r1) msg)

    ; Multi-record payload (> 16 KiB TLS record) roundtrip.
    (let big (call make_big (const u64 64)))
    (let r2 (call read_start loop sconn (const u64 131072) (const u64 1312)
               (const i64 5000)))
    (let w2 (call write_start loop cconn big (const u64 1311) (const i64 5000)))
    (call drive_two loop cconn sconn w2 r2)
    (call assert_eq_i64 (call op_error loop w2) (const i64 0))
    (call assert_eq_i64 (call op_result loop w2)
      (cast wrap i64 (str.len big)))
    (call assert_eq_i64 (call op_error loop r2) (const i64 0))
    (call assert_true (gt (call op_result loop r2) (const i64 0)))
    (call assert_true (le (call op_result loop r2) (const i64 131072)))
    (let acc (bytes.new (const u64 0)))
    (call assert_true (gt acc (const i64 0)))
    (let first_r2 (call op_data loop r2))
    (call assert_true (gt (str.len first_r2) (const u64 0)))
    (call assert_true (bytes.append_str acc first_r2))
    (let got (str.len first_r2))
    (let guard (const u64 0))
    (while (and (lt got (str.len big)) (lt guard (const u64 32))) (do
      (let rr (call read_start loop sconn (const u64 131072) (const u64 1400)
                 (const i64 5000)))
      (let er (call wait_tls_op loop sconn rr))
      (call assert_eq_i64 er (const i64 0))
      (let chunkstr (call op_data loop rr))
      (call assert_true (gt (str.len chunkstr) (const u64 0)))
      (let appok (bytes.append_str acc chunkstr))
      (call assert_true appok)
      (set got (add got (str.len chunkstr)))
      (set guard (add guard (const u64 1)))))
    (call assert_eq_u64 got (str.len big))
    (call assert_eq_string
      (bytes.slice_to_string acc (const u64 0) (bytes.len acc)) big)
    (bytes.free acc)
    (let pw (call partial_writes cconn))
    (let wb (call would_block_count cconn))
    (call assert_true (gt wb (const u64 0)))

    ; Bounded max_len reads split one application message across ops.
    (let small "abcdefghij")
    (let r3 (call read_start loop sconn (const u64 4) (const u64 1322)
               (const i64 5000)))
    (let w3 (call write_start loop cconn small (const u64 1321) (const i64 5000)))
    (call drive_two loop cconn sconn w3 r3)
    (call assert_eq_i64 (call op_error loop w3) (const i64 0))
    (call assert_eq_i64 (call op_error loop r3) (const i64 0))
    (call assert_eq_i64 (call op_result loop r3) (const i64 4))
    (call assert_eq_string (call op_data loop r3) "abcd")
    (let r4 (call read_start loop sconn (const u64 4) (const u64 1323)
               (const i64 0)))
    (call assert_eq_u32 (call op_state loop r4) (const u32 2))
    (call assert_eq_i64 (call op_error loop r4) (const i64 0))
    (call assert_eq_i64 (call op_result loop r4) (const i64 4))
    (call assert_eq_string (call op_data loop r4) "efgh")
    (let r5 (call read_start loop sconn (const u64 4) (const u64 1324)
               (const i64 0)))
    (call assert_eq_i64 (call op_error loop r5) (const i64 0))
    (call assert_eq_i64 (call op_result loop r5) (const i64 2))
    (call assert_eq_string (call op_data loop r5) "ij")

    ; Read deadline while peer is idle: err_timeout() and failed state.
    (let cleared2 (call clear_completions loop))
    (let rto (call read_start loop cconn (const u64 64) (const u64 1331)
                (const i64 70)))
    (call assert_true (gt rto (const i64 0)))
    (let err_to (call wait_tls_op loop cconn rto))
    (call assert_eq_i64 err_to (call err_timeout))
    (call assert_eq_i64 err_to (const i64 110))
    (call assert_eq_u32 (call op_state loop rto) (const u32 2))
    (call assert_eq_i64 (call op_result loop rto) (const i64 0))
    (call assert_eq_u64 (call conn_state cconn) (call state_failed))
    (call assert_eq_i64 (call last_error cconn) (call err_timeout))
    (call assert_eq_i64 (call pending_op cconn) (const i64 0))
    (let st_after (call step loop cconn))
    (call assert_eq_i64 st_after (const i64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) rto)
    (call assert_eq_u64 (call completion_token loop (const u64 0))
      (const u64 1331))
    (call assert_eq_u32 (call completion_kind loop (const u64 0))
      (call kind_read))
    (call assert_eq_i64 (call completion_result loop (const u64 0))
      (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0))
      (call err_timeout))
    (call assert_eq_string (call op_data loop rto) "")
    (let cleared3 (call clear_completions loop))

    (call close loop cconn)
    (call assert_eq_u64 (call conn_state cconn) (call state_invalid))
    (call assert_eq_string (call op_data loop r1) "")
    (call close loop sconn)
    (call tcp_close cfd)
    (call tcp_close sfd)
    (call tcp_close listener)
    (return (const unit)))

  (fn case_external_tls
    (params (loop i64) (cert string) (port u32)) (ret unit)
    (effects io alloc abort)
    (let cleared0 (call clear_completions loop))
    (let fd1 (call connect_fd loop port))
    (let conn1 (call client_new loop fd1 "localhost" cert
                  (const bool true) "http/1.1"))
    (call assert_true (gt conn1 (const i64 0)))
    (let hop (call handshake_start loop conn1 (const u64 2101)
                (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 hop) (const i64 0))
    (call assert_eq_u64 (call conn_state conn1) (call state_established))
    (call assert_eq_string (call alpn_selected conn1) "http/1.1")
    (let w1 (call write_start loop conn1 "external-hello" (const u64 2102)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 w1) (const i64 0))
    (let r1 (call read_start loop conn1 (const u64 128) (const u64 2103)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 r1) (const i64 0))
    (call assert_eq_string (call op_data loop r1) "external-hello")
    (let ticket (call session_ticket conn1))
    (call assert_true (gt (str.len ticket) (const u64 0)))
    ; Ask the server to close gracefully (TLS close_notify).
    (let w2 (call write_start loop conn1 "go-close" (const u64 2104)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 w2) (const i64 0))
    (let r2 (call read_start loop conn1 (const u64 128) (const u64 2105)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 r2) (const i64 0))
    (call assert_eq_string (call op_data loop r2) "close-ack")
    (let r3 (call read_start loop conn1 (const u64 128) (const u64 2106)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 r3) (const i64 0))
    (call assert_eq_i64 (call op_result loop r3) (const i64 0))
    (call assert_eq_u64 (call conn_state conn1) (call state_peer_closed))
    (let r4 (call read_start loop conn1 (const u64 128) (const u64 2107)
               (const i64 0)))
    (call assert_eq_u32 (call op_state loop r4) (const u32 2))
    (call assert_eq_i64 (call op_error loop r4) (const i64 0))
    (call assert_eq_i64 (call op_result loop r4) (const i64 0))
    (let wclose (call write_start loop conn1 "x" (const u64 2108)
                   (const i64 0)))
    (call assert_eq_u32 (call op_state loop wclose) (const u32 2))
    (call assert_eq_i64 (call op_error loop wclose) (call err_tls_closed))
    (call assert_eq_i64 (call op_result loop wclose) (const i64 -1))
    (call close loop conn1)
    (call tcp_close fd1)

    ; Session resumption using the saved ticket.
    (let fd2 (call connect_fd loop port))
    (let conn2 (call client_new_ticket loop fd2 "localhost" cert
                  (const bool true) "http/1.1" ticket))
    (call assert_true (gt conn2 (const i64 0)))
    (let hop2 (call handshake_start loop conn2 (const u64 2201)
                 (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn2 hop2) (const i64 0))
    (call assert_eq_u64 (call conn_state conn2) (call state_established))
    (call assert_true (call session_reused conn2))
    (let w3 (call write_start loop conn2 "resumed-ping" (const u64 2202)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn2 w3) (const i64 0))
    (let r5 (call read_start loop conn2 (const u64 128) (const u64 2203)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn2 r5) (const i64 0))
    (call assert_eq_string (call op_data loop r5) "resumed-ping")
    (let w4 (call write_start loop conn2 "go-close" (const u64 2204)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn2 w4) (const i64 0))
    (let r6 (call read_start loop conn2 (const u64 128) (const u64 2205)
               (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn2 r6) (const i64 0))
    (call assert_eq_string (call op_data loop r6) "close-ack")
    (call close loop conn2)
    (call tcp_close fd2)

    ; Hostname verification failure.
    (let fd3 (call connect_fd loop port))
    (let conn3 (call client_new loop fd3 "wrong.example" cert
                  (const bool true) "http/1.1"))
    (call assert_true (gt conn3 (const i64 0)))
    (let hop3 (call handshake_start loop conn3 (const u64 2301)
                 (const i64 5000)))
    (let verr (call wait_tls_op loop conn3 hop3))
    (call assert_eq_i64 verr (call err_tls_verify))
    (call assert_eq_u32 (call op_state loop hop3) (const u32 2))
    (call assert_eq_i64 (call op_result loop hop3) (const i64 -1))
    (call assert_eq_u64 (call conn_state conn3) (call state_failed))
    (call close loop conn3)
    (call tcp_close fd3)
    (return (const unit)))

  (fn case_backpressure
    (params (loop i64) (cert string) (port u32)) (ret unit)
    (effects io alloc abort)
    (let cleared0 (call clear_completions loop))
    (let fd1 (call connect_fd loop port))
    (let conn1 (call client_new loop fd1 "localhost" cert
                  (const bool true) "http/1.1"))
    (call assert_true (gt conn1 (const i64 0)))
    (let hop (call handshake_start loop conn1 (const u64 7001)
                (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 hop) (const i64 0))
    (let big (call make_big (const u64 1024)))
    (let trig (call write_start loop conn1 "flood" (const u64 7002)
                 (const i64 5000)))
    (call assert_eq_i64 (call wait_tls_op loop conn1 trig) (const i64 0))
    (let pw0 (call partial_writes conn1))
    (let wb0 (call would_block_count conn1))
    (let wi (const u64 0))
    (while (lt wi (const u64 8)) (do
      (let tok (add (const u64 7100) wi))
      (let w (call write_start loop conn1 big tok (const i64 5000)))
      (call assert_true (gt w (const i64 0)))
      (call assert_eq_i64 (call wait_tls_op loop conn1 w) (const i64 0))
      (call assert_eq_i64 (call op_result loop w)
        (cast wrap i64 (str.len big)))
      (set wi (add wi (const u64 1)))))
    (let pw1 (call partial_writes conn1))
    (let wb1 (call would_block_count conn1))
    (call assert_true (or (gt pw1 pw0) (gt wb1 wb0)))
    (call close loop conn1)
    (call tcp_close fd1)
    (return (const unit)))

  (fn case_timeout_cancel_error
    (params (loop i64) (cert string) (silent_port u32) (closer_port u32)
            (garbage_port u32)) (ret unit)
    (effects io alloc abort)
    ; Handshake deadline timeout against a silent TCP peer.
    (let cleared0 (call clear_completions loop))
    (let fd1 (call connect_fd loop silent_port))
    (let cleared1 (call clear_completions loop))
    (let conn1 (call client_new loop fd1 "localhost" cert
                  (const bool false) "http/1.1"))
    (call assert_true (gt conn1 (const i64 0)))
    (let t0 (call monotonic_ns))
    (let op1 (call handshake_start loop conn1 (const u64 3101)
                (const i64 70)))
    (call assert_true (gt op1 (const i64 0)))
    (call assert_eq_u64 (call conn_state conn1) (call state_handshaking))
    (call assert_eq_i64 (call pending_op conn1) op1)
    (let e1 (call wait_tls_op loop conn1 op1))
    (let t1 (call monotonic_ns))
    (call assert_true (lt (sub t1 t0) (const u64 2000000000)))
    (call assert_eq_i64 e1 (call err_timeout))
    (call assert_eq_i64 (call op_result loop op1) (const i64 0))
    (call assert_eq_u32 (call op_state loop op1) (const u32 2))
    (call assert_eq_u64 (call conn_state conn1) (call state_failed))
    (call assert_eq_i64 (call last_error conn1) (call err_timeout))
    (call assert_eq_i64 (call pending_op conn1) (const i64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) op1)
    (call assert_eq_u64 (call completion_token loop (const u64 0))
      (const u64 3101))
    (call assert_eq_u32 (call completion_kind loop (const u64 0))
      (call kind_handshake))
    (call assert_eq_i64 (call completion_result loop (const u64 0))
      (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0))
      (call err_timeout))
    (call close loop conn1)
    (call tcp_close fd1)

    ; Wrapper cancellation: no completion, closed state, fd cleanup.
    (let fd2 (call connect_fd loop silent_port))
    (let cleared2 (call clear_completions loop))
    (let conn2 (call client_new loop fd2 "localhost" cert
                  (const bool false) "http/1.1"))
    (let op2 (call handshake_start loop conn2 (const u64 3201)
                (const i64 0)))
    (call assert_true (gt op2 (const i64 0)))
    (let p2 (call poll loop (const i64 10)))
    (call assert_true (call cancel loop conn2))
    (call assert_eq_u32 (call op_state loop op2) (const u32 3))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_u64 (call conn_state conn2) (call state_closed))
    (call assert_eq_i64 (call pending_op conn2) (const i64 0))
    (call assert_false (call cancel loop conn2))
    (let p3 (call poll loop (const i64 20)))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (let st2 (call step loop conn2))
    (call assert_eq_i64 st2 (const i64 0))
    (call close loop conn2)
    (call tcp_close fd2)

    ; Direct op_cancel followed by step finalizes the connection to closed.
    (let fd3 (call connect_fd loop silent_port))
    (let cleared3 (call clear_completions loop))
    (let conn3 (call client_new loop fd3 "localhost" cert
                  (const bool false) "http/1.1"))
    (let op3 (call handshake_start loop conn3 (const u64 3301)
                (const i64 0)))
    (call assert_true (gt op3 (const i64 0)))
    (call assert_true (call op_cancel loop op3))
    (call assert_eq_u32 (call op_state loop op3) (const u32 3))
    (call assert_eq_u64 (call conn_state conn3) (call state_handshaking))
    (let st3 (call step loop conn3))
    (call assert_eq_i64 st3 (const i64 0))
    (call assert_eq_u64 (call conn_state conn3) (call state_closed))
    (call assert_eq_i64 (call pending_op conn3) (const i64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call close loop conn3)
    (call tcp_close fd3)

    ; Peer closes before handshake completes.
    (let fd4 (call connect_fd loop closer_port))
    (let conn4 (call client_new loop fd4 "localhost" cert
                  (const bool false) "http/1.1"))
    (let op4 (call handshake_start loop conn4 (const u64 3401)
                (const i64 3000)))
    (let e4 (call wait_tls_op loop conn4 op4))
    (call assert_eq_i64 e4 (call err_tls_peer_closed))
    (call assert_eq_i64 (call op_result loop op4) (const i64 -1))
    (call assert_eq_u64 (call conn_state conn4) (call state_failed))
    (call close loop conn4)
    (call tcp_close fd4)

    ; Malformed plaintext peer fails the TLS handshake (provider code 4).
    (let fd5 (call connect_fd loop garbage_port))
    (let conn5 (call client_new loop fd5 "localhost" cert
                  (const bool false) "http/1.1"))
    (let op5 (call handshake_start loop conn5 (const u64 3501)
                (const i64 3000)))
    (let e5 (call wait_tls_op loop conn5 op5))
    (call assert_eq_i64 e5 (call err_tls_handshake))
    (call assert_eq_i64 (call op_result loop op5) (const i64 -1))
    (call assert_eq_u64 (call conn_state conn5) (call state_failed))
    (call close loop conn5)
    (call tcp_close fd5)

    ; Wrong-state operations, invalid/forged handles and idempotent close.
    (let fd6 (call connect_fd loop silent_port))
    (let conn6 (call client_new loop fd6 "localhost" cert
                  (const bool false) "http/1.1"))
    (call assert_true (gt conn6 (const i64 0)))
    (let badr (call read_start loop conn6 (const u64 64) (const u64 3601)
                 (const i64 0)))
    (call assert_eq_u32 (call op_state loop badr) (const u32 2))
    (call assert_eq_i64 (call op_error loop badr) (call err_tls_invalid))
    (call assert_eq_i64 (call op_result loop badr) (const i64 -1))
    (let badw (call write_start loop conn6 "x" (const u64 3602)
                 (const i64 0)))
    (call assert_eq_u32 (call op_state loop badw) (const u32 2))
    (call assert_eq_i64 (call op_error loop badw) (call err_tls_invalid))
    (call assert_eq_i64 (call op_result loop badw) (const i64 -1))
    (call assert_eq_u64 (call conn_state (const i64 0)) (call state_invalid))
    (call assert_eq_u64 (call conn_state (const i64 999999)) (call state_invalid))
    (call assert_eq_i64 (call pending_op (const i64 0)) (const i64 0))
    (call assert_eq_i64 (call fd (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call last_error (const i64 0)) (const i64 0))
    (call assert_eq_string (call version (const i64 0)) "")
    (call assert_eq_string (call op_data loop (const i64 0)) "")
    (call assert_eq_i64 (call step loop (const i64 0)) (const i64 -1))
    (call assert_false (call cancel loop (const i64 0)))
    (call close loop (const i64 0))
    (call close loop (const i64 999999))
    (call assert_eq_i64 (call handshake_start loop (const i64 0)
                           (const u64 1) (const i64 0)) (const i64 -1))
    (call close loop conn6)
    (call close loop conn6)
    (call assert_eq_u64 (call conn_state conn6) (call state_invalid))
    (call assert_eq_i64 (call pending_op conn6) (const i64 0))
    (call tcp_close fd6)

    ; Provider error fallback and error names.
    (let badca (call client_new loop (const i64 0) "localhost"
                  "/nonexistent/anio-tls-ca.pem" (const bool true) ""))
    (call assert_eq_i64 badca (const i64 0))
    (call assert_eq_i64 (call provider_last_error) (const i64 5))
    (let badhost (call client_new loop (const i64 0) "" cert
                    (const bool true) ""))
    (call assert_eq_i64 badhost (const i64 0))
    (call assert_eq_i64 (call provider_last_error) (const i64 1))
    (call assert_eq_i64 (call client_new (const i64 0) (const i64 0)
                           "localhost" cert (const bool false) "")
      (const i64 0))
    (call assert_eq_i64 (call client_new loop (const i64 -1) "localhost"
                           cert (const bool false) "") (const i64 0))
    (call assert_eq_string (call error_name (const i64 0)) "ok")
    (call assert_eq_string (call error_name (const i64 110)) "timeout")
    (call assert_eq_string (call error_name (const i64 100001))
      "tls_invalid_argument")
    (call assert_eq_string (call error_name (const i64 100004))
      "tls_handshake_failed")
    (call assert_eq_string (call error_name (const i64 100005))
      "tls_verify_failed")
    (call assert_eq_string (call error_name (const i64 100007))
      "tls_peer_closed")
    (call assert_eq_string (call error_name (const i64 100009)) "tls_closed")
    (call assert_eq_string (call error_name (const i64 999)) "unknown")
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (call case_in_loop_echo loop "{cert}" "{key}")
    (call case_external_tls loop "{cert}" (const u32 {ext_port}))
    (call case_backpressure loop "{cert}" (const u32 {ext_port}))
    (call case_timeout_cancel_error loop "{cert}"
      (const u32 {silent_port}) (const u32 {closer_port})
      (const u32 {garbage_port}))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call loop_free loop)
    (call println_string "anio tls transport smoke ok")
    (return (const u32 0))))
'''


def run_mode(native, cert, key, tmp):
    ext = ExternalTlsServer(cert, key)
    silent = RawServer("silent")
    closer = RawServer("closer")
    garbage = RawServer("garbage")
    try:
        chunk = "0123456789abcdef" * 64
        source = make_source(
            {"ext_port": ext.port, "silent_port": silent.port,
             "closer_port": closer.port, "garbage_port": garbage.port},
            str(cert), str(key), chunk)
        src = tmp / ("anio_tls_transport_native.anl" if native
                     else "anio_tls_transport_interp.anl")
        src.write_text(source, encoding="utf-8")
        env = os.environ.copy()
        old_inc = env.get("ANLANG_INCLUDE_PATH", "")
        env["ANLANG_INCLUDE_PATH"] = (
            f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB))
        if native:
            exe = tmp / "anio_tls_transport_native"
            build = subprocess.run(
                [str(ANLANG), "build", str(src), "-o", str(exe)],
                cwd=str(REPO), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE)
            check_clean("native build", build)
            if not exe.exists():
                fail("native build did not produce executable")
            cmd = [str(exe)]
        else:
            cmd = [str(ANLANG), "run", str(src)]
        proc = subprocess.run(cmd, cwd=str(REPO), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=120)
        stage = "native run" if native else "interpreter"
        check_clean(stage, proc)
        if b"anio tls transport smoke ok" not in proc.stdout:
            fail(f"{stage} output missing marker",
                 proc.stdout + proc.stderr)
        # Give handler threads a moment to observe final closes.
        time.sleep(0.1)
        if ext.box["graceful"] < 2:
            fail(f"{stage}: expected 2 graceful closes, got {ext.box}")
        if not any(i["alpn"] == "http/1.1" for i in ext.box["info"]):
            fail(f"{stage}: ALPN not negotiated on Python server: {ext.box}")
        if len(ext.box["info"]) < 2 or not ext.box["info"][1]["reused"]:
            fail(f"{stage}: TLS session was not resumed: {ext.box}")
        if ext.box.get("flood", 0) < 1:
            fail(f"{stage}: backpressure flood connection not seen: {ext.box}")
    finally:
        ext.finish()
        silent.finish()
        closer.finish()
        garbage.finish()


def main():
    for path, label in ((ANLANG, "anlangc"),
                        (ANIO, "anio module"),
                        (ANIO_TCP, "anio tcp module"),
                        (ANIO_OP_TCP, "anio op tcp module"),
                        (ANIO_TLS, "anio tls module")):
        if not path.exists():
            fail(f"{label} missing at {path}")
    if not (STDLIB / "std" / "tls.anl").exists():
        fail(f"std.tls missing at {STDLIB / 'tls.anl'}")
    with tempfile.TemporaryDirectory(prefix="anio-tls-transport-") as td:
        tmp = Path(td)
        cert, key = make_cert(tmp)
        run_mode(False, cert, key, tmp)
        run_mode(True, cert, key, tmp)
    print("anio tls transport smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
