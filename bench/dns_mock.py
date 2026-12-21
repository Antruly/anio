#!/usr/bin/env python3
"""Local UDP DNS mock resolver for the anio DNS burst benchmark.

Listens on 127.0.0.1:<ephemeral> (or --port N), prints
`DNS_MOCK_PORT <port>` on stdout and answers every valid A query with one
A record (127.0.0.1) and TTL 60. The benchmark harness keeps this process on
a different CPU than the benchmark children when possible.
"""
import argparse
import signal
import socket
import struct
import sys


def question_end(data):
    if len(data) < 12:
        return None
    off = 12
    while off < len(data):
        ln = data[off]
        if ln == 0:
            off += 1
            break
        if ln & 0xC0:
            return None
        off += 1 + ln
        if off > len(data):
            return None
    if off + 4 > len(data):
        return None
    return off + 4


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--count-limit", type=int, default=0,
                        help="exit after N responses (0 = unlimited)")
    args = parser.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
    except OSError:
        pass
    sock.bind(("127.0.0.1", args.port))
    port = sock.getsockname()[1]
    print(f"DNS_MOCK_PORT {port}", flush=True)

    stop = False

    def on_signal(signum, frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    sock.settimeout(0.2)
    answered = 0
    while not stop:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError:
            break
        end = question_end(data)
        if end is None or len(data) < 12:
            continue
        qid = struct.unpack(">H", data[0:2])[0]
        question = data[12:end]
        answer = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + bytes(
            [127, 0, 0, 1]
        )
        resp = struct.pack(">HHHHHH", qid, 0x8180, 1, 1, 0, 0) + question + answer
        try:
            sock.sendto(resp, addr)
        except OSError:
            continue
        answered += 1
        if args.count_limit and answered >= args.count_limit:
            break
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
