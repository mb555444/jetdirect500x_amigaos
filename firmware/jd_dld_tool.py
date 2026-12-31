#!/usr/bin/env python3
"""Verify, patch strings in, and fix checksums for HP JetDirect 68k .DLD firmware.

Checksum algorithm recovered from HP JetDirect 610N Boot Block (0x1380..0x13d4)
and verified 160/160 against J0805FE.DLD (JetDirect 500X / J3265A).
"""

import argparse
import struct
import sys

MAGIC = b"\x01\x23\x45\x67\xfe\xdc\xba\x98\xbb\x44\x88\x22"
HEADER_SIZE = 0x200
NUM_CHUNKS = 32


def rol32(x: int, n: int) -> int:
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def hp_jd_crc32(buf: bytes, endian: str = ">") -> int:
    """Compute HP JetDirect Boot ROM 32-bit chunk checksum (big-endian for 68k)."""
    if len(buf) % 4 != 0:
        raise ValueError(f"Chunk length must be a multiple of 4, got {len(buf)}")
    crc = 0
    for (w,) in struct.iter_unpack(endian + "I", buf):
        crc ^= w
        flag = crc & 0x40000000
        r1 = rol32(crc, 1)
        crc ^= r1
        r1 = rol32(r1, 1)
        crc ^= r1
        r1 = rol32(r1, 2) & 2
        crc ^= r1
        if flag:
            crc ^= 6
    return crc


def parse_partitions(data: bytes):
    """Walk all partitions starting at offset 0x200."""
    parts = []
    pos = HEADER_SIZE
    while pos < len(data):
        if data[pos : pos + 12] != MAGIC:
            raise ValueError(f"Missing partition magic at {pos:#x}")
        hdr_len, ptype, hwid, proto, load_addr, length, entry = struct.unpack(
            ">7I", data[pos + 12 : pos + 40]
        )
        if length % 1024 != 0 or pos + length > len(data):
            raise ValueError(f"Invalid partition length {length:#x} at {pos:#x}")
        chunk_size = (length >> 5) - 4
        if chunk_size % 4 != 0:
            raise ValueError(f"Chunk size {chunk_size:#x} is not 4-byte aligned at {pos:#x}")
        build_str = data[pos + 0x70 : pos + 0xF0].split(b"\x00", 1)[0].decode("ascii", "replace")
        parts.append(
            {
                "start": pos,
                "length": length,
                "end": pos + length,
                "type": ptype,
                "hwid": hwid,
                "proto": proto,
                "load": load_addr,
                "entry": entry,
                "chunk_size": chunk_size,
                "build": build_str,
            }
        )
        pos += length
    return parts


def verify_data(data: bytes, verbose: bool = True) -> int:
    parts = parse_partitions(data)
    bad = 0
    for idx, p in enumerate(parts):
        cs = p["chunk_size"]
        ok = 0
        mismatches = []
        for k in range(NUM_CHUNKS):
            c_start = p["start"] + k * cs
            chunk = data[c_start : c_start + cs]
            slot = p["end"] - 4 * (k + 1)
            stored = struct.unpack(">I", data[slot : slot + 4])[0]
            calc = hp_jd_crc32(chunk, ">")
            if calc == stored:
                ok += 1
            else:
                bad += 1
                mismatches.append((k, slot, stored, calc))
        if verbose:
            kind = "SS" if p["type"] == 2 else ("CI" if p["type"] == 4 else f"T{p['type']}")
            print(
                f"[{idx}] {kind} {p['start']:#08x}..{p['end']:#08x} "
                f"len={p['length']:#08x} proto={p['proto']:#04x} "
                f"cs={cs:#06x}  {ok}/{NUM_CHUNKS} OK"
            )
            for k, slot, stored, calc in mismatches:
                print(
                    f"    BAD chunk {k:2d} (slot {slot:#08x}): "
                    f"stored={stored:#010x} calc={calc:#010x}"
                )
    return bad


def fix_checksums(buf: bytearray) -> int:
    """Recompute and update any mismatched 32-bit chunk checksums in-place."""
    parts = parse_partitions(buf)
    updated = 0
    for idx, p in enumerate(parts):
        cs = p["chunk_size"]
        for k in range(NUM_CHUNKS):
            c_start = p["start"] + k * cs
            chunk = buf[c_start : c_start + cs]
            slot = p["end"] - 4 * (k + 1)
            stored = struct.unpack(">I", buf[slot : slot + 4])[0]
            calc = hp_jd_crc32(chunk, ">")
            if calc != stored:
                buf[slot : slot + 4] = struct.pack(">I", calc)
                print(
                    f"Updated partition {idx} chunk {k:2d} "
                    f"(slot {slot:#08x}): {stored:#010x} -> {calc:#010x}"
                )
                updated += 1
    return updated


def cmd_verify(args):
    with open(args.file, "rb") as f:
        data = f.read()
    bad = verify_data(data, verbose=True)
    if bad:
        print(f"\nFAIL: {bad} mismatched chunk checksum(s).")
        sys.exit(1)
    print("\nPASS: all chunk checksums valid.")


def cmd_fix(args):
    with open(args.input, "rb") as f:
        buf = bytearray(f.read())
    updated = fix_checksums(buf)
    with open(args.output, "wb") as f:
        f.write(buf)
    print(f"Wrote {args.output} ({updated} checksum slot(s) updated).")


def cmd_replace(args):
    old_b = args.old.encode("latin-1")
    new_b = args.new.encode("latin-1")
    if len(new_b) > len(old_b):
        print(
            f"ERROR: replacement ({len(new_b)} bytes) is longer than original ({len(old_b)} bytes).",
            file=sys.stderr,
        )
        sys.exit(1)
    if len(new_b) < len(old_b):
        pad = b"\x00" if args.nul_pad else b" "
        new_b = new_b + pad * (len(old_b) - len(new_b))

    with open(args.input, "rb") as f:
        buf = bytearray(f.read())

    offsets = []
    pos = 0
    while True:
        pos = buf.find(old_b, pos)
        if pos == -1:
            break
        if args.offset is None or pos == args.offset:
            offsets.append(pos)
        pos += 1

    if not offsets:
        print(f"ERROR: string not found{'' if args.offset is None else f' at {args.offset:#x}'}.", file=sys.stderr)
        sys.exit(1)

    for off in offsets:
        buf[off : off + len(old_b)] = new_b
        print(f"Patched offset {off:#08x}: {old_b!r} -> {new_b!r}")

    updated = fix_checksums(buf)
    with open(args.output, "wb") as f:
        f.write(buf)
    print(f"Wrote {args.output} ({len(offsets)} occurrence(s) patched, {updated} checksum slot(s) updated).")


def main():
    ap = argparse.ArgumentParser(description="HP JetDirect 68k .DLD string patcher & checksum tool")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ver = sub.add_parser("verify", help="Verify all partition chunk checksums")
    p_ver.add_argument("file")
    p_ver.set_defaults(func=cmd_verify)

    p_fix = sub.add_parser("fix", help="Recalculate checksums after editing in a hex editor")
    p_fix.add_argument("input")
    p_fix.add_argument("output")
    p_fix.set_defaults(func=cmd_fix)

    p_rep = sub.add_parser("replace", help="Replace a string (same length or shorter) and fix checksums")
    p_rep.add_argument("input")
    p_rep.add_argument("output")
    p_rep.add_argument("old")
    p_rep.add_argument("new")
    p_rep.add_argument("--offset", type=lambda s: int(s, 0), default=None, help="Only patch exact file offset (e.g. 0x158796)")
    p_rep.add_argument("--nul-pad", action="store_true", help="Pad shorter replacements with 0x00 instead of spaces")
    p_rep.set_defaults(func=cmd_replace)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
