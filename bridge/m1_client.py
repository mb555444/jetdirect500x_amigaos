#!/usr/bin/env python3
"""Host-side client for the M1 fast binary TCP bridge on HP JetDirect 500X (J3265A)."""

import hashlib
import os
import socket
import struct
import sys
import time

from pathlib import Path

DEFAULT_HOST = os.environ.get("JETDIRECT_HOST", "192.0.0.192")
DEFAULT_PORT = int(os.environ.get("JETDIRECT_PORT", "23"))
BRIDGE_ADDR  = 0x008E0000
BRIDGE_BIN   = str(Path(__file__).resolve().parent.parent / "build" / "m1_bridge.bin")

CMD_PING  = 0x01
CMD_WRITE = 0x02
CMD_READ  = 0x03
CMD_CALL  = 0x04
CMD_QUIT  = 0x05


def read_until_prompt(sock, timeout=4.0):
    sock.settimeout(timeout)
    out = b""
    end = time.time() + timeout
    while time.time() < end:
        try:
            chunk = sock.recv(4096)
            if not chunk:
                break
            out += chunk
            if out.rstrip().endswith(b">"):
                break
        except socket.timeout:
            break
    return out


def recv_exact(sock, n, timeout=15.0):
    sock.settimeout(timeout)
    buf = bytearray()
    end = time.time() + timeout
    while len(buf) < n:
        if time.time() > end:
            raise TimeoutError(f"recv_exact timed out at {len(buf)}/{n} bytes")
        chunk = sock.recv(min(65536, n - len(buf)))
        if not chunk:
            raise ConnectionError(f"connection closed at {len(buf)}/{n} bytes")
        buf.extend(chunk)
    return bytes(buf)


def connect_and_start(host=DEFAULT_HOST, port=DEFAULT_PORT, bridge_bin=BRIDGE_BIN):
    data = open(bridge_bin, "rb").read()
    s = socket.create_connection((host, port), timeout=5)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    read_until_prompt(s, 3.0)

    # Upload bridge in <=56-byte mwr chunks
    t0 = time.monotonic()
    for off in range(0, len(data), 56):
        chunk = data[off : off + 56]
        s.sendall(f"mwr {BRIDGE_ADDR + off:x} {chunk.hex()}\r\n".encode())
        resp = read_until_prompt(s, 3.0)
        if b"OK" not in resp:
            s.close()
            raise RuntimeError(f"mwr failed at {off:#x}: {resp!r}")
    print(f"Uploaded bridge ({len(data)} B) to {BRIDGE_ADDR:#x} in {time.monotonic()-t0:.2f}s")

    # Launch bridge and wait for RDY1 marker
    s.sendall(f"jmp {BRIDGE_ADDR:x}\r\n".encode())
    rdy = recv_exact(s, 4, timeout=5.0)
    if rdy != b"RDY1":
        raise RuntimeError(f"expected RDY1, got {rdy!r}")
    return s


def cmd_ping(s):
    s.sendall(bytes([CMD_PING]))
    rep = recv_exact(s, 4, timeout=5.0)
    if rep != b"PONG":
        raise RuntimeError(f"bad PING reply: {rep!r}")


def cmd_write(s, addr, payload):
    hdr = struct.pack(">BII", CMD_WRITE, addr, len(payload))
    s.sendall(hdr)
    s.sendall(payload)
    rep = recv_exact(s, 6, timeout=30.0)
    tag, got = struct.unpack(">2sI", rep)
    if tag != b"OK" or got != len(payload):
        raise RuntimeError(f"bad WRITE reply: {rep!r}")


def cmd_read(s, addr, length):
    s.sendall(struct.pack(">BII", CMD_READ, addr, length))
    return recv_exact(s, length, timeout=30.0)


def cmd_call(s, addr, arg=0):
    s.sendall(struct.pack(">BII", CMD_CALL, addr, arg))
    rep = recv_exact(s, 6, timeout=30.0)
    tag, ret = struct.unpack(">2sI", rep)
    if tag != b"OK":
        raise RuntimeError(f"bad CALL reply: {rep!r}")
    return ret


def cmd_quit(s):
    s.sendall(bytes([CMD_QUIT]))
    rep = recv_exact(s, 4, timeout=5.0)
    if rep != b"BYE\n":
        raise RuntimeError(f"bad QUIT reply: {rep!r}")
    tail = read_until_prompt(s, 3.0)
    s.sendall(b"exit\r\n")
    time.sleep(0.2)
    s.close()
    return tail.decode("ascii", "replace").strip()


def selftest():
    TEST_ADDR = 0x00880000
    s = connect_and_start()
    try:
        cmd_ping(s)
        print("PING -> PONG OK")

        for size in (1024, 65536, 262144):
            payload = os.urandom(size)
            sha_tx = hashlib.sha256(payload).hexdigest()

            t0 = time.monotonic()
            cmd_write(s, TEST_ADDR, payload)
            tw = time.monotonic() - t0

            t0 = time.monotonic()
            got = cmd_read(s, TEST_ADDR, size)
            tr = time.monotonic() - t0

            sha_rx = hashlib.sha256(got).hexdigest()
            assert sha_tx == sha_rx, f"SHA mismatch for {size} B: {sha_tx} != {sha_rx}"
            print(
                f"{size//1024:3d} KiB @ {TEST_ADDR:#x}: "
                f"WRITE {tw:.3f}s ({size/1024/tw:6.1f} KiB/s), "
                f"READ {tr:.3f}s ({size/1024/tr:6.1f} KiB/s), "
                f"SHA256 OK"
            )

        # Also prove fast ROM read (64 KiB Boot ROM J.07.15)
        t0 = time.monotonic()
        rom = cmd_read(s, 0x00000000, 65536)
        tr = time.monotonic() - t0
        rom_md5 = hashlib.md5(rom).hexdigest()
        print(f"ROM 64 KiB read: {tr:.3f}s ({64/tr:.1f} KiB/s), md5={rom_md5}")

        tail = cmd_quit(s)
        print("QUIT OK ->", tail.replace("\r\n", " | "))
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    if len(sys.argv) == 1 or sys.argv[1] == "selftest":
        selftest()
    else:
        raise SystemExit(f"usage: {sys.argv[0]} [selftest]")
