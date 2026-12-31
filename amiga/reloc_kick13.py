#!/usr/bin/env python3
"""Instruction-aware relocator & paravirtualizer for Kickstart 1.3 (34.5) -> J3265A.

Fixes the false-positive bug from raw-byte scanning (e.g. `andi.w #$00ff,d0; rts`,
`cmpi.b #$ff,d0; beq`, `andi.l #$00ffffff,d1`) by:
  1. Using an exact whitelist of 68000 opcodes/prefixes whose following longword is
     a real address/pointer (never byte/word immediates like andi.b/cmpi.b/andi.w).
  2. Never relocating 0x00FFFFFF (24-bit mask) or odd addresses (except known strings).
  3. Explicitly relocating all 24 RomTag headers and known exec pointer tables.
4. Applying M3 surgical exec.library cold-boot patches + bsr.w SysBase trampolines.
5. Optionally using the exact, hash-checked SKick 3.46 RTB instead of the broad
   ordinary ROM-pointer heuristic.
"""

import argparse
import hashlib
import json
import struct
from pathlib import Path
from capstone import Cs, CS_ARCH_M68K, CS_MODE_BIG_ENDIAN, CS_MODE_M68K_000

HERE            = Path(__file__).resolve().parent
BUILD_DIR       = HERE.parent / "build"
SRC_ROM         = HERE / "roms" / "kick13.rom"
OUT_REPORT      = BUILD_DIR / "reloc_report.json"
RTB_PATH        = HERE / "roms" / "kick34005.A500.RTB"
RUNTIME_PATCHES = BUILD_DIR / "kick13_runtime_patches.bin"
TRAMP_OUT       = BUILD_DIR / "tramp_89ff00.bin"

OLD_ROM_BASE = 0x00FC0000
ROM_SIZE     = 0x00040000
NEW_ROM_BASE = 0x008A0000
ROM_DELTA    = NEW_ROM_BASE - OLD_ROM_BASE  # -0x720000

CHIP_BASE    = 0x00820000
SYSBASE_ADDR = CHIP_BASE + 4
VCUSTOM_BASE = 0x008E9000
VCIAA_BASE   = 0x008E9200
VCIAB_BASE   = 0x008E9300

CIA_MAP = {
    0x00BFE001: VCIAA_BASE + 0x00,
    0x00BFE201: VCIAA_BASE + 0x02,
    0x00BFE601: VCIAA_BASE + 0x06,
    0x00BFE701: VCIAA_BASE + 0x07,
    0x00BFEC01: VCIAA_BASE + 0x0C,
    0x00BFED01: VCIAA_BASE + 0x0D,
    0x00BFEE01: VCIAA_BASE + 0x0E,
    0x00BFEF01: VCIAA_BASE + 0x0F,
    0x00BFD000: VCIAB_BASE + 0x00,
    0x00BFD100: VCIAB_BASE + 0x01,
    0x00BFDA00: VCIAB_BASE + 0x0A,
    0x00BFDD00: VCIAB_BASE + 0x0D,
    0x00BFDF00: VCIAB_BASE + 0x0F,
}

# SKick 3.46 kick34005.A500.RTB was generated for this exact, checksum-valid
# Kickstart 1.3 (34.5) image. Refuse to apply its offsets to patched ROMs.
SKICK_KICK13_MD5 = "82a21c1890cae844b3df741f2762d48d"
SKICK_KICK13_RTB_MD5 = "7eb13d974af0992d672b67c317a7e0a1"


def load_skick_rtb(path: Path):
    """Decode SKick's delta-compressed relocation offsets and BCPL offset list."""
    data = path.read_bytes()
    rtb_md5 = hashlib.md5(data).hexdigest()
    if rtb_md5 != SKICK_KICK13_RTB_MD5:
        raise ValueError(
            f"{path}: unexpected SKick RTB MD5 {rtb_md5}; "
            f"expected {SKICK_KICK13_RTB_MD5}"
        )
    if len(data) < 16:
        raise ValueError(f"{path}: RTB is too short")

    pos = 8  # Four-byte RTB checksum, then the first absolute relocation offset.
    address = struct.unpack_from(">I", data, 4)[0]
    normal = [address]

    def read_u8():
        nonlocal pos
        if pos >= len(data):
            raise ValueError(f"{path}: truncated RTB at {pos:#x}")
        value = data[pos]
        pos += 1
        return value

    def read_u32():
        return (read_u8() << 24) | (read_u8() << 16) | (read_u8() << 8) | read_u8()

    while True:
        delta = read_u8()
        if delta:
            address += delta
            normal.append(address)
            continue

        # Zero introduces a word/long delta. Padding bytes are ignored.
        if (pos - 4) & 1:
            read_u8()
        high = read_u8()
        if high:
            address += (high << 8) | read_u8()
            normal.append(address)
            continue

        while (pos - 4) & 3:
            read_u8()
        long_delta = read_u32()
        if long_delta == 0xFFFFFFFF:
            break  # The following longs are the separate BCPL relocation list.
        if long_delta == 0:
            raise ValueError(f"{path}: unexpected end marker before BCPL table")
        address += long_delta
        normal.append(address)

    bcpl = []
    while True:
        offset = read_u32()
        if offset == 0:
            break
        bcpl.append(offset)

    if any(data[pos:]):
        raise ValueError(f"{path}: nonzero data after the BCPL table")
    for label, offsets in (("normal", normal), ("BCPL", bcpl)):
        if offsets != sorted(set(offsets)):
            raise ValueError(f"{path}: {label} offsets are not strictly increasing")
        if any(offset + 4 > ROM_SIZE for offset in offsets):
            raise ValueError(f"{path}: {label} offset lies outside a 256 KiB ROM")
    if any(offset & 1 for offset in normal + bcpl):
        raise ValueError(f"{path}: unaligned relocation offset")
    return normal, bcpl


# Byte/word immediate opcodes whose next word is 0x00FC..0x00FF (NOT a 32-bit pointer!)
BYTE_WORD_IMM_OPS = {
    # andi.b/w, subi.b/w, addi.b/w, eori.b/w, cmpi.b/w
    # (NOTE: 0x0000..0x007F `ori.b/w` intentionally omitted outside exec because
    #  data-table fields like 0x0000/0x0001/0x0002/0x000A precede real ROM pointers!)
    *(0x0200 + m for m in range(0x00, 0x80)),
    *(0x0400 + m for m in range(0x00, 0x80)),
    *(0x0600 + m for m in range(0x00, 0x80)),
    *(0x0A00 + m for m in range(0x00, 0x80)),
    *(0x0C00 + m for m in range(0x00, 0x80)),
    # btst/bchg/bclr/bset #imm
    *(0x0800 + m for m in range(0x00, 0xC0)),
}

# Explicit 32-bit pointer values that are MASKS, never ROM pointers
MASK_SKIP = {0x00FFFFFF, 0x00FFFFFE, 0x00FFFFFC}


def imm_l_kind(op: int) -> bool:
    """True if `op` is a 68000 immediate longword instruction whose 32-bit immediate
    follows at +2: move.l/movea.l #imm and ori/andi/subi/addi/eori/cmpi.l #imm,Dn."""
    if (op & 0xF1FF) in (0x203C, 0x207C):
        return True
    return (op & 0xF000) == 0x0000 \
        and (op & 0x0F00) in (0x0000, 0x0200, 0x0400, 0x0600, 0x0A00, 0x0C00) \
        and ((op >> 6) & 3) == 2 and (op & 0x38) == 0


def is_imm_l_tail(rom: bytes, off_cur: int) -> bool:
    """True when the 32-bit window at off_cur is the tail of a .l immediate followed by
    the next opcode word, e.g. `andi.l #$ff,dN` = 02 8N 00 00 00 FF | next...
    or `move.l #$fc,d0` = 20 3C 00 00 00 FC | next...
    The raw scanner reads `00 FC..FF xxxx` there and mistakes it for a ROM pointer,
    rewriting the immediate to #$8a..#$8d.
    Only immediates with high word 0000/FFFF qualify: a high word like 4EB9/227C is
    really a `jsr`/`movea.l` whose 00FC..FFxxxx operand IS a ROM pointer."""
    if off_cur < 4 or not (0x00FC <= struct.unpack_from(">H", rom, off_cur)[0] <= 0x00FF):
        return False
    if rom[off_cur - 2 : off_cur] not in (b"\x00\x00", b"\xff\xff"):
        return False
    return imm_l_kind(struct.unpack_from(">H", rom, off_cur - 4)[0])


def find_romtags(rom: bytes):
    tags = []
    for off in range(0, len(rom) - 26, 2):
        if struct.unpack_from(">H", rom, off)[0] == 0x4AFC:
            mv, es, flg, ver, nt, pri, nva, iva, init = struct.unpack_from(
                ">IIBBBbIII", rom, off + 2
            )
            if mv == OLD_ROM_BASE + off and OLD_ROM_BASE <= es <= OLD_ROM_BASE + ROM_SIZE:
                end = rom.find(b"\x00", nva - OLD_ROM_BASE, nva - OLD_ROM_BASE + 64)
                nm = rom[nva - OLD_ROM_BASE : end].decode("ascii", "replace")
                tags.append((off, es - OLD_ROM_BASE, nm, mv, es, nva, iva, init))
    tags.sort()
    return tags


def is_rom_ptr(v: int) -> bool:
    return OLD_ROM_BASE <= v < OLD_ROM_BASE + ROM_SIZE and v not in MASK_SKIP


def encode_runtime_patches(base: bytes, patched: bytes):
    """Encode sparse post-relocation adaptation writes as an M4PT manifest."""
    records = []
    off = 0
    while off < len(base):
        if base[off] == patched[off]:
            off += 1
            continue
        start = off
        off += 1
        while off < len(base) and base[off] != patched[off] and off - start < 0xFFFF:
            off += 1
        records.append((start, patched[start:off]))

    if len(records) > 0xFFFF:
        raise ValueError(f"runtime patch manifest has too many records: {len(records)}")
    out = bytearray(b"M4PT" + struct.pack(">HHI", 1, len(records), 0))
    for start, data in records:
        out += struct.pack(">IH", start, len(data))
        out += data
    struct.pack_into(">I", out, 8, len(out))
    return bytes(out), len(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-rom", type=Path, default=SRC_ROM,
                        help="input Kickstart image (default: %(default)s)")
    parser.add_argument("--output-rom", type=Path,
                        help="optional prepatched output, for offline comparison only")
    parser.add_argument("--report", type=Path, default=OUT_REPORT,
                        help="JSON report path (default: %(default)s)")
    parser.add_argument("--rtb", type=Path, default=RTB_PATH,
                        help="SKick relocation table (default: %(default)s)")
    parser.add_argument("--no-rtb", action="store_true",
                        help="use the legacy heuristic instead of the default RTB")
    parser.add_argument("--runtime-patches", type=Path, default=RUNTIME_PATCHES,
                        help="write sparse runtime hardware-patch records (default: %(default)s)")
    args = parser.parse_args()

    rom_orig = args.source_rom.read_bytes()
    assert len(rom_orig) == ROM_SIZE
    rtb_normal = rtb_bcpl = None
    rtb_path = None if args.no_rtb else args.rtb
    if rtb_path:
        image_md5 = hashlib.md5(rom_orig).hexdigest()
        if image_md5 != SKICK_KICK13_MD5:
            raise SystemExit(
                f"Refusing SKick RTB: {args.source_rom} has MD5 {image_md5}, "
                f"expected exact Kickstart 1.3 image {SKICK_KICK13_MD5}"
            )
        rtb_normal, rtb_bcpl = load_skick_rtb(rtb_path)
        print(f"Using SKick RTB: {len(rtb_normal)} normal and {len(rtb_bcpl)} BCPL offsets")
    else:
        print(f"Using legacy heuristic relocation for {args.source_rom}")
    buf = bytearray(rom_orig)
    md = Cs(CS_ARCH_M68K, CS_MODE_BIG_ENDIAN | CS_MODE_M68K_000)

    tags = find_romtags(rom_orig)
    print(f"Found {len(tags)} RomTags in {args.source_rom.name}")

    # Build a set of byte offsets that are guaranteed NOT 32-bit pointer slots
    # (byte/word immediate operands immediately following opcodes like andi.b/w, cmpi.b/w!)
    protected_imm_offs = set()
    # Linear sweep over exec.library (0x00D2..0x3276) with capstone to mark EXACT operand offsets!
    # Also mark 0xFC0000..0xFFFFFF opcodes via BYTE_WORD_IMM_OPS heuristic outside exec.
    exec_rom_ptr_offs = set()
    exec_cust_offs = set()
    exec_cia_offs = set()
    pos = 0x00D2
    while pos < 0x3276:
        # Data gaps inside exec.library (handled explicitly below)
        if pos in (0x02D2, 0x04CC, 0x07B4):
            if pos == 0x02D2: pos = 0x033E
            elif pos == 0x04CC: pos = 0x0500
            elif pos == 0x07B4: pos = 0x07E0  # skip vector table words if any
            continue
        insns = list(md.disasm(rom_orig[pos : min(0x3276, pos + 16)], OLD_ROM_BASE + pos, count=1))
        if not insns:
            pos += 2
            continue
        i = insns[0]
        # Scan inside this instruction's extension words (offset +2 .. +size-4) ONLY for real 32-bit operands
        if i.size >= 6:
            # Skip opcode word (+0); if byte/word immediate instruction (00xx/02xx/04xx/06xx/08xx/0Axx/0Cxx
            # with size != .l = bits 7..6 != 10), its FIRST extension word (+2) is an immediate, NOT an address!
            opw = struct.unpack_from(">H", rom_orig, pos)[0]
            start_ext = 2
            if opw in BYTE_WORD_IMM_OPS and ((opw >> 6) & 3) != 2:
                start_ext = 4
            # Check remaining extension bytes for 4-byte address values
            ext = start_ext
            while ext <= i.size - 4:
                if ext == 4 and start_ext == 2 and imm_l_kind(opw):
                    # .l immediate-to-Dn/An occupies +2..+5: the window at +4 straddles into
                    # the next opcode (see is_imm_l_tail) and is never an address operand.
                    ext = 6
                    continue
                v = struct.unpack_from(">I", rom_orig, pos + ext)[0]
                if is_rom_ptr(v):
                    exec_rom_ptr_offs.add(pos + ext)
                    ext += 4
                elif 0x00DFF000 <= v <= 0x00DFF1FF:
                    exec_cust_offs.add(pos + ext)
                    ext += 4
                elif v in CIA_MAP:
                    exec_cia_offs.add(pos + ext)
                    ext += 4
                else:
                    ext += 2
        elif i.size == 4:
            # Protect entire instruction from heuristic scanner
            protected_imm_offs.add(pos + 2)
        # Protect any extension word of byte/word imm ops even if size >= 6 (like andi.b #$fe, $bfe001)
        opw = struct.unpack_from(">H", rom_orig, pos)[0]
        if opw in BYTE_WORD_IMM_OPS and ((opw >> 6) & 3) != 2 and i.size >= 4:
            protected_imm_offs.add(pos + 2)
        pos += max(2, i.size)

    # 1a. Explicitly relocate exec.library's known data pointer tables & header
    explicit_ptrs = {
        0x0004,  # Kickstart entry PC
        0x00B8, 0x00BC, 0x00C4, 0x00C8, 0x00CC,  # exec RomTag
        0x030E, 0x031C,  # exec InitTable / name / idstring
        0x04E4, 0x04EC,  # exec Kickstart scan range
    }
    exec_rom_ptr_offs |= explicit_ptrs

    # Also relocate ALL 24 RomTag headers explicitly
    for off_t, *_ in tags:
        for field_off in (2, 6, 14, 18, 22):
            v = struct.unpack_from(">I", rom_orig, off_t + field_off)[0]
            if is_rom_ptr(v):
                if off_t + field_off < 0x3276:
                    exec_rom_ptr_offs.add(off_t + field_off)

    # Apply ordinary ROM pointer relocations. In RTB mode, SKick's exact
    # per-image list replaces both the exec whitelist and the broad pointer scan.
    n_exec_rom = 0
    n_rtb_rom = 0
    n_rtb_skipped = 0
    if rtb_normal is not None:
        for off_p in rtb_normal:
            v = struct.unpack_from(">I", rom_orig, off_p)[0]
            if is_rom_ptr(v):
                struct.pack_into(">I", buf, off_p, v + ROM_DELTA)
                n_rtb_rom += 1
                if off_p < 0x3276:
                    n_exec_rom += 1
            else:
                n_rtb_skipped += 1
        print(f"SKick RTB relocated {n_rtb_rom} ordinary ROM pointers")
    else:
        for off_p in sorted(exec_rom_ptr_offs):
            v = struct.unpack_from(">I", rom_orig, off_p)[0]
            if is_rom_ptr(v):
                struct.pack_into(">I", buf, off_p, v + ROM_DELTA)
                n_exec_rom += 1
    rtb_base = bytearray(buf) if rtb_normal is not None else None
    n_exec_cust = 0
    for off_p in sorted(exec_cust_offs):
        v = struct.unpack_from(">I", rom_orig, off_p)[0]
        struct.pack_into(">I", buf, off_p, VCUSTOM_BASE + (v - 0x00DFF000))
        n_exec_cust += 1
    n_exec_cia = 0
    for off_p in sorted(exec_cia_offs):
        v = struct.unpack_from(">I", rom_orig, off_p)[0]
        struct.pack_into(">I", buf, off_p, CIA_MAP[v])
        n_exec_cia += 1

    # Also explicitly catch exec's entry/data custom/CIA refs in 0x0000..0x0240 (entry 0x00D2..0x023F)
    # and double-check 0x30A4 (`andi.b #$fe, $bfe001` -> opcode 0239 00fe 00bfe001!)
    assert buf[0x30A2:0x30A6] == b"\x02\x39\x00\xfe", f"0x30a2 unexpected: {buf[0x30a2:0x30aa].hex()}"
    assert struct.unpack_from(">I", buf, 0x30A6)[0] == CIA_MAP[0x00BFE001], f"0x30a6 unexpected: {buf[0x30a6:0x30aa].hex()}"
    # Double-check the previously corrupted instructions in exec.library are 100% intact!
    assert buf[0x117E:0x1184] == rom_orig[0x117E:0x1184], "0x117E corrupted!"
    assert buf[0x1FD2:0x1FD8] == rom_orig[0x1FD2:0x1FD8], "0x1FD2 corrupted!"
    assert buf[0x2008:0x200E] == rom_orig[0x2008:0x200E], "0x2008 corrupted!"
    assert buf[0x0BE0:0x0BE6] == rom_orig[0x0BE0:0x0BE6], "0x0BE0 corrupted!"
    assert buf[0x0BF4:0x0BFA] == rom_orig[0x0BF4:0x0BFA], "0x0BF4 corrupted!"
    assert buf[0x0C28:0x0C2E] == rom_orig[0x0C28:0x0C2E], "0x0C28 corrupted!"
    assert buf[0x2B6E:0x2B74] == rom_orig[0x2B6E:0x2B74], "0x2B6E corrupted!"

    print(f"exec.library (0x0000..0x3276) EXACT reloc: {n_exec_rom} ROM, {n_exec_cust} Custom, {n_exec_cia} CIA (0 false positives!)")

    # 1b. Relocate remaining ROM (0x3276..0x40000), skipping byte/word imm ops & 0x00FFFFFF masks!
    def is_move_bw_imm(off_cur: int, prev_w: int) -> bool:
        if (prev_w & 0xF03F) == 0x103C:
            return True  # move.b #$fc..$ff, <ea> (41/41 exact in kick13.rom!)
        if (prev_w & 0xF03F) == 0x303C:
            # Exclude pointer tables where prev_w is low word of a 0x00FC..0x00FF pointer
            pp = struct.unpack_from(">H", rom_orig, off_cur - 4)[0]
            return pp not in (0x00FC, 0x00FD, 0x00FE, 0x00FF)
        if ((prev_w & 0xF0FF) == 0x6000) or ((prev_w & 0xF1F8) == 0x41E8) or prev_w in (
            0x41FA, 0x43FA, 0x45FA, 0x47FA, 0x49FA, 0x4BFA, 0x4DFA, 0x4FFA,
            0x487A, 0x4EBA, 0x4EFA, 0x48E7, 0x4CDF, 0x48A7, 0x4C9F,
        ):
            # 16-bit branch.w / lea/pea/jsr/jmp d16(pc) or lea d16(aN), aM with disp 0x00FC..0x00FF!
            # Skip if flanked by ROM pointers (e.g. FuncTable after "resource\0" = 0x6500)
            pp = struct.unpack_from(">H", rom_orig, off_cur - 4)[0]
            nxt4 = struct.unpack_from(">I", rom_orig, off_cur + 4)[0] if off_cur + 8 <= ROM_SIZE else 0
            return (pp not in (0x00FC, 0x00FD, 0x00FE, 0x00FF)) and (not is_rom_ptr(nxt4))
        if ((prev_w & 0xC000) == 0) and ((prev_w & 0x3000) != 0):
            # move.{b,w,l} with d16(aN) src or dst (excluding abs/imm src 0x38..0x3C)
            src_d16 = (prev_w & 0x0038) == 0x0028
            dst_d16 = ((prev_w & 0x01C0) == 0x0140) and ((prev_w & 0x0038) != 0x0038)
            if src_d16 or dst_d16:
                pp = struct.unpack_from(">H", rom_orig, off_cur - 4)[0]
                nxt4 = struct.unpack_from(">I", rom_orig, off_cur + 4)[0] if off_cur + 8 <= ROM_SIZE else 0
                return (pp not in (0x00FC, 0x00FD, 0x00FE, 0x00FF)) and (not is_rom_ptr(nxt4))
        if (prev_w & 0xF038) in (0x9028, 0xB028, 0xD028):
            # sub/cmp/add d16(aN), Dn/An (e.g. dos.library 0x37328: add.l $fc(a1), d1)
            pp = struct.unpack_from(">H", rom_orig, off_cur - 4)[0]
            nxt4 = struct.unpack_from(">I", rom_orig, off_cur + 4)[0] if off_cur + 8 <= ROM_SIZE else 0
            return (pp not in (0x00FC, 0x00FD, 0x00FE, 0x00FF)) and (not is_rom_ptr(nxt4))
        return False

    n_rest_rom = 0
    n_rest_cust = 0
    n_rest_cia = 0
    off = 0x3276
    while off <= ROM_SIZE - 4:
        v = struct.unpack_from(">I", rom_orig, off)[0]
        prev = struct.unpack_from(">H", rom_orig, off - 2)[0]
        if rtb_normal is None and is_rom_ptr(v) and not (prev in BYTE_WORD_IMM_OPS and ((prev >> 6) & 3) != 2) \
                and not is_move_bw_imm(off, prev) and not is_imm_l_tail(rom_orig, off):
            struct.pack_into(">I", buf, off, v + ROM_DELTA)
            n_rest_rom += 1
            off += 4
        elif 0x00DFF000 <= v <= 0x00DFF1FF:
            struct.pack_into(">I", buf, off, VCUSTOM_BASE + (v - 0x00DFF000))
            n_rest_cust += 1
            off += 4
        elif v in CIA_MAP:
            struct.pack_into(">I", buf, off, CIA_MAP[v])
            n_rest_cia += 1
            off += 4
        else:
            off += 2
    if rtb_normal is not None:
        n_rest_rom = n_rtb_rom - n_exec_rom
    print(f"Rest of ROM (0x3276..0x40000): {n_rest_rom} ROM, {n_rest_cust} Custom, {n_rest_cia} CIA")

    # Regression: every .l immediate with high word 0000/FFFF ending in 00FF (a mask such
    # as #$000000FF) must survive intact -- it is never a ROM pointer.
    n_imm_l = 0
    for p in range(0, ROM_SIZE - 6, 2):
        if imm_l_kind(struct.unpack_from(">H", rom_orig, p)[0]) \
                and rom_orig[p + 4 : p + 6] == b"\x00\xff" \
                and rom_orig[p + 2 : p + 4] in (b"\x00\x00", b"\xff\xff"):
            assert buf[p : p + 6] == rom_orig[p : p + 6], \
                f".l immediate corrupted by heuristic at {OLD_ROM_BASE + p:#x}: {buf[p:p+6].hex(' ')}"
            n_imm_l += 1
    assert n_imm_l == 17, f"expected 17 masked .l immediates in kick13.rom, found {n_imm_l}"
    print(f"Verified {n_imm_l} .l immediates (#$000000FF) are unrelocated (0 false positives)")

    # Legacy heuristic mode needed these explicit tables; SKick already lists
    # these exact pointer slots in RTB mode.
    n_autoinits = 0
    if rtb_normal is None:
        for off_t, _, nm, *_ in tags:
            rt_flags = rom_orig[off_t + 10]
            if rt_flags & 0x80:  # RTF_AUTOINIT
                init_va = struct.unpack_from(">I", rom_orig, off_t + 22)[0]
                if is_rom_ptr(init_va):
                    ioff = init_va - OLD_ROM_BASE
                    for fld in (4, 8, 12):  # FuncTable, DataTable, InitFn
                        pv = struct.unpack_from(">I", rom_orig, ioff + fld)[0]
                        if is_rom_ptr(pv):
                            struct.pack_into(">I", buf, ioff + fld, pv + ROM_DELTA)
                            n_autoinits += 1
    print(f"Explicitly relocated {n_autoinits} RTF_AUTOINIT InitTable pointer(s)")

    # Also explicitly relocate intuition.library's 12 gadget ImageData pointers (0xFD5F7C..0xFD6058)
    # where Image.Depth (0x0001/0x0002) looks like ori.b opcode to the heuristic filter!
    n_img = 0
    if rtb_normal is None:
        for img_off in range(0x15F7C, 0x16060, 0x14):
            pv = struct.unpack_from(">I", rom_orig, img_off)[0]
            if is_rom_ptr(pv):
                struct.pack_into(">I", buf, img_off, pv + ROM_DELTA)
                n_img += 1
    print(f"Explicitly relocated {n_img} intuition.library ImageData pointer(s)")

    # 1c. Redirect ALL absolute-long `0x00000004` (AbsExecBase.l) -> `0x00820004`!
    #     Matches any `move.l $4.l, <dst>` (0x2039..0x2F39..0x2FF9: (op & 0xF03F) == 0x2039)
    n_abs4l = 0
    for off in range(0x3276, ROM_SIZE - 6, 2):
        op = struct.unpack_from(">H", rom_orig, off)[0]
        if (op & 0xF03F) == 0x2039:
            if struct.unpack_from(">I", rom_orig, off + 2)[0] == 0x00000004:
                struct.pack_into(">I", buf, off + 2, SYSBASE_ADDR)
                n_abs4l += 1
    print(f"Redirected {n_abs4l} AbsExecBase.l (0x00000004.l -> {SYSBASE_ADDR:#x}) sites")

    # 2. Build exec trampolines at 0x89FF00
    tramp_va = NEW_ROM_BASE - 0x100  # 0x89FF00
    CHIP_FREE_VA = CHIP_BASE + 0x900
    VEC_BASE_VA  = CHIP_BASE + 0x008
    M3_READY_VA  = 0x008F0010
    M3_IDLE_VA   = 0x008F0018

    tramp_blob = bytearray()
    def emit_tramp(raw: bytes) -> int:
        addr = tramp_va + len(tramp_blob)
        tramp_blob.extend(raw)
        return addr

    t_get_a6   = emit_tramp(bytes.fromhex("2c79") + struct.pack(">I", SYSBASE_ADDR) + bytes.fromhex("4e75"))
    t_get_a0   = emit_tramp(bytes.fromhex("2079") + struct.pack(">I", SYSBASE_ADDR) + bytes.fromhex("4e75"))
    t_get_d0   = emit_tramp(bytes.fromhex("2039") + struct.pack(">I", SYSBASE_ADDR) + bytes.fromhex("4e75"))
    t_set_a6   = emit_tramp(bytes.fromhex("23ce") + struct.pack(">I", SYSBASE_ADDR) + bytes.fromhex("4e75"))
    t_chip_a0  = emit_tramp(bytes.fromhex("41f9") + struct.pack(">I", CHIP_FREE_VA) + bytes.fromhex("4e75"))
    t_vec_a2   = emit_tramp(bytes.fromhex("45f9") + struct.pack(">I", VEC_BASE_VA)  + bytes.fromhex("4e75"))
    t_hal_idle = emit_tramp(bytes.fromhex("4ef9") + struct.pack(">I", M3_IDLE_VA))
    # AddTask initial SR=0x2000 (keep tasks in supervisor mode -> no TRAP #0 needed)
    # Replaces `fc1cde: clr.w -(a0) ; move.l a2, -(a0)` (4 bytes)
    t_task_sr  = emit_tramp(bytes.fromhex("313c2000210a4e75"))
    # Supervisor-mode task context save (replaces fc0f20..fc0f28, NOPs fc0f3e..fc0f46)
    # & launch (replaces fc0fe2..fc0ff2) — every task runs on its OWN real tc_SPReg stack!
    # Scratch regs at 0x89FFE0 (a5, sr, pc saved safely away from task stack!)
    SCR_A5 = 0x0089FFE0
    SCR_SR = 0x0089FFE4
    SCR_PC = 0x0089FFE6
    t_save_task = emit_tramp(
        bytes.fromhex("23cd") + struct.pack(">I", SCR_A5) +         # move.l a5, SCR_A5
        bytes.fromhex("33df") + struct.pack(">I", SCR_SR) +         # move.w (sp)+, SCR_SR
        bytes.fromhex("23df") + struct.pack(">I", SCR_PC) +         # move.l (sp)+, SCR_PC
        bytes.fromhex("2a4f") +                                     # movea.l sp, a5 (task's real SP!)
        bytes.fromhex("2e7c") + struct.pack(">I", 0x0089FE00) +     # movea.l #0x89FE00, sp (Dispatch stack)
        bytes.fromhex("48e5fffe") +                                 # movem.l d0-d7/a0-a6, -(a5)
        bytes.fromhex("2b79") + struct.pack(">I", SCR_A5) + bytes.fromhex("0034") +  # move.l SCR_A5, 0x34(a5)
        bytes.fromhex("3b39") + struct.pack(">I", SCR_SR) +         # move.w SCR_SR, -(a5)
        bytes.fromhex("2b39") + struct.pack(">I", SCR_PC) +         # move.l SCR_PC, -(a5)
        bytes.fromhex("4ef9") + struct.pack(">I", NEW_ROM_BASE + 0x0F28)  # jmp 0x8A0F28 (exec SaveTask tail!)
    )
    t_launch_task = emit_tramp(
        bytes.fromhex("23dd") + struct.pack(">I", SCR_PC) +         # move.l (a5)+, SCR_PC
        bytes.fromhex("33dd") + struct.pack(">I", SCR_SR) +         # move.w (a5)+, SCR_SR
        bytes.fromhex("4fed003c") +                                 # lea 0x3C(a5), sp (task's exact SP!)
        bytes.fromhex("4cd57fff") +                                 # movem.l (a5), d0-d7/a0-a6 (NO overlap!)
        bytes.fromhex("2f39") + struct.pack(">I", SCR_PC) +         # move.l SCR_PC, -(sp)
        bytes.fromhex("3f39") + struct.pack(">I", SCR_SR) +         # move.w SCR_SR, -(sp)
        bytes.fromhex("4e73")                                       # rte -> sp = exact task_sp!
    )
    assert len(tramp_blob) <= 0xE0, f"tramp_blob too large: {len(tramp_blob)}"

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    TRAMP_OUT.write_bytes(tramp_blob)
    tramps = {
        ("movea.l", "$4.w, a6"): t_get_a6,
        ("movea.l", "$4.w, a0"): t_get_a0,
        ("move.l",  "$4.w, d0"): t_get_d0,
        ("move.l",  "a6, $4.w"): t_set_a6,
    }

    def patch_bsr_w(rom_off: int, tgt_va: int):
        pc_va = NEW_ROM_BASE + rom_off + 2
        disp = tgt_va - pc_va
        assert -32768 <= disp <= 32767, f"disp out of range: {rom_off:#x} -> {tgt_va:#x}: {disp}"
        struct.pack_into(">Hh", buf, rom_off, 0x6100, disp)

    # Patch all 26 SysBase ($4.w) instructions in exec.library + 8 reachable in graphics.library
    sysbase_sites = []
    pos = 0x00D2
    while pos < 0x108B8:
        if 0x3276 <= pos < 0x53E4:
            pos = 0x53E4
            continue
        insns = list(md.disasm(rom_orig[pos : min(0x108B8, pos + 16)], OLD_ROM_BASE + pos, count=1))
        if not insns:
            pos += 2
            continue
        i = insns[0]
        if "$4.w" in i.op_str:
            sysbase_sites.append((pos, i.size, i.mnemonic, i.op_str))
        pos += max(2, i.size)

    patched_sys = 0
    for off_s, sz, m, ops in sysbase_sites:
        if (m, ops) in tramps and sz == 4:
            patch_bsr_w(off_s, tramps[(m, ops)])
            patched_sys += 1
        else:
            print(f"  UNPATCHED SysBase: {OLD_ROM_BASE+off_s:#x} ({sz}B) {m} {ops}")
    print(f"Patched {patched_sys}/{len(sysbase_sites)} exec SysBase ($4.w) sites")

    # M3 surgical exec cold-boot patches
    buf[0x02A8:0x02AC] = bytes.fromhex("70004e71")          # skip CPU probe -> 68000 (d0=0)
    patch_bsr_w(0x03A0, t_chip_a0)                          # Chip RAM free start -> 0x820900
    patch_bsr_w(0x03D2, t_vec_a2)                           # Vector table -> 0x820008
    buf[0x043A:0x043E] = bytes.fromhex("4e714e71")          # skip ROMWack serial init (writes 0x200)
    buf[0x047E:0x0484] = bytes.fromhex("137c00010008")      # move.b #1, 8(a1)
    buf[0x04BE:0x04C2] = bytes.fromhex("027c2000")          # stay in supervisor mode (SR=0x2000)
    buf[0x0500:0x0506] = bytes.fromhex("4ef9") + struct.pack(">I", M3_READY_VA)  # InitCode -> m3_exec_main
    patch_bsr_w(0x0F90, t_hal_idle)                         # stop #$2000 -> hal_idle
    patch_bsr_w(0x1CDE, t_task_sr)                          # AddTask initial SR -> 0x2000 (supervisor)
    buf[0x0F20:0x0F26] = bytes.fromhex("4ef9") + struct.pack(">I", t_save_task)
    buf[0x0F26:0x0F28] = bytes.fromhex("4e71")              # nop
    buf[0x0F3E:0x0F46] = bytes.fromhex("4e714e714e714e71")  # nop out original pop a5/sr/pc (done in t_save_task!)
    buf[0x0FE2:0x0FE8] = bytes.fromhex("4ef9") + struct.pack(">I", t_launch_task)
    # graphics.library: 0xFCAE44 (`moveq #4,d2; movea.l d2,a0; movea.l (a0),a0`) -> `movea.l 0x820004.l, a0`
    buf[0xAE44:0xAE4A] = bytes.fromhex("2079") + struct.pack(">I", SYSBASE_ADDR)
    # layers.library: 0xFE0A36 (`move.l $4.w, $26(a6)`) -> trampoline at 0x8C81C0 (97 B free 0x00 run)
    t_layers_sb = NEW_ROM_BASE + 0x281C0
    buf[0x281C0:0x281CA] = bytes.fromhex("2d79") + struct.pack(">I", SYSBASE_ADDR) + bytes.fromhex("00264e75")
    disp_l = t_layers_sb - (NEW_ROM_BASE + 0x20A36 + 2)
    assert -32768 <= disp_l <= 32767
    struct.pack_into(">HhH", buf, 0x20A36, 0x6100, disp_l, 0x4E71)  # bsr.w t_layers_sb ; nop

    # Patch ALL remaining `move.l $4.w, aN` (SysBase) sites across the ROM so
    # expansion, ramlib, console, strap, timer, trackdisk, and dos all read 0x820004!
    #   Pool A: 0x035D0 (unused audio.device) -> covers 0x00000..0x0B5CF
    #   Pool B: 0x281CA (97 B free 0x00 run)  -> covers 0x201CA..0x301C9
    #   Pool C: 0x388B2 (after len-trimmed copyright str @ 0x3888C) -> covers 0x308B2..0x3FFFF
    buf[0x3888C] = 0x25  # trim BCPL banner to "Copyright 1987 Commodore-Amiga, Inc.\n"
    sys_stubs = {}
    pool_pos = {"A": 0x035D0, "B": 0x281CA, "C": 0x388B2}
    def get_sys_stub(pool: str, reg_bits: int) -> int:
        key = (pool, reg_bits)
        if key not in sys_stubs:
            off_s = pool_pos[pool]
            # movea.l 0x820004.l, aN (0x2079 | (reg << 9), 0x00820004) ; rts (0x4E75)
            op_s = 0x2079 | (reg_bits << 9)
            struct.pack_into(">HIH", buf, off_s, op_s, SYSBASE_ADDR, 0x4E75)
            sys_stubs[key] = NEW_ROM_BASE + off_s
            pool_pos[pool] += 8
        return sys_stubs[key]

    n_rom_sys = 0
    unpatched_sys = []
    for off_s in range(0x3276, ROM_SIZE - 4, 2):
        op_w = struct.unpack_from(">H", buf, off_s)[0]
        arg_w = struct.unpack_from(">H", buf, off_s + 2)[0]
        if arg_w == 0x0004 and (op_w & 0xF1FF) == 0x2078:  # movea.l $4.w, aN
            reg_bits = (op_w >> 9) & 7
            # Pick nearest reachable pool
            chosen = None
            for p_name, p_base in (("A", 0x035D0), ("B", 0x281CA), ("C", 0x388B2)):
                if -32700 <= (p_base - (off_s + 2)) <= 32700:
                    chosen = p_name
                    break
            if chosen is not None:
                tgt = get_sys_stub(chosen, reg_bits)
                disp_s = tgt - (NEW_ROM_BASE + off_s + 2)
                assert -32768 <= disp_s <= 32767
                struct.pack_into(">Hh", buf, off_s, 0x6100, disp_s)
                n_rom_sys += 1
            else:
                unpatched_sys.append(hex(off_s))
    print(f"Patched {n_rom_sys} ROM-wide SysBase ($4.w -> {SYSBASE_ADDR:#x}) sites (unpatched: {unpatched_sys})")

    # Patch graphics.library VBeamPos() (0xFC5ECE) to read J3265A's 2.500 MHz timer at 0xE00200!
    # 2.5 MHz >> 7 = 19.5 kHz (~51 us/line, close to real Amiga 15.6 kHz PAL raster rate);
    # masked to 0..255 so PAL/NTSC init (0xDC..0x05) completes in ~13 ms on real hardware!
    buf[0x05ECE:0x05EDE] = (
        bytes.fromhex("3039") + struct.pack(">I", 0x00E00200) +  # move.w 0xE00200.l, d0
        bytes.fromhex("ee48") +                                   # lsr.w  #7, d0
        bytes.fromhex("0280000000ff") +                           # andi.l #0xFF, d0
        bytes.fromhex("4e75")                                     # rts
    )

    # Redirect Zorro II Autoconfig base (0x00E80000) in expansion.library -> zeroed virtual RAM (no Zorro boards)
    assert struct.unpack_from(">I", buf, 0x04CCA)[0] == 0x00E80000
    struct.pack_into(">I", buf, 0x04CCA, VCUSTOM_BASE + 0x380)

    # Restore font bitmap data accidentally relocated by heuristic scan:
    # topaz 9 CharData: 0x08512..0x08D82, topaz 8 CharData: 0x09134..0x09734
    buf[0x08512:0x08D82] = rom_orig[0x08512:0x08D82]
    buf[0x09134:0x09734] = rom_orig[0x09134:0x09734]

    # Software Agnus Blitter hooks for graphics.library BLTSIZE (0x58) writes!
    # Put tiny 12-byte trampolines in unused audio.device space (0x8A3510..0x8A4450)
    # and patch each `move.w <src>, $58(aN)` -> `bsr.w stub` (+ nop for 6-byte instrs).
    # Each stub stores <src> into virtual BLTSIZE (0x8E9058) and tail-jumps to 0x8F0020 (amiga_blit).
    GFX_BLIT_VA = 0x008F0020
    VBLTSIZE_VA = VCUSTOM_BASE + 0x58
    blt_stub_off = 0x3510
    blt_stub_high_off = 0x1BB00  # unused space? No! For >0x8AB500 use direct 6-byte `jsr` or nearby gap!
    blt_sites = [
        # (rom_off, size, move_to_abs_bytes) — opcode is original `move.w <src>, $58(aN)`
        # changed to `move.w <src>, 0x8E9058.l` (`33xx ... 008e9058`)
        (0x05520, 4, bytes.fromhex("33c0") + struct.pack(">I", VBLTSIZE_VA)),       # d0
        (0x05536, 4, bytes.fromhex("33c6") + struct.pack(">I", VBLTSIZE_VA)),       # d6
        (0x05558, 4, bytes.fromhex("33c6") + struct.pack(">I", VBLTSIZE_VA)),       # d6
        (0x05574, 4, bytes.fromhex("33c6") + struct.pack(">I", VBLTSIZE_VA)),       # d6
        (0x0577A, 4, bytes.fromhex("33c0") + struct.pack(">I", VBLTSIZE_VA)),       # d0
        (0x057E8, 4, bytes.fromhex("33c0") + struct.pack(">I", VBLTSIZE_VA)),       # d0
        (0x05C54, 4, bytes.fromhex("33c4") + struct.pack(">I", VBLTSIZE_VA)),       # d4
        (0x05E0C, 6, bytes.fromhex("33e90000") + struct.pack(">I", VBLTSIZE_VA)),   # 0(a1)
        (0x0617E, 4, bytes.fromhex("33c1") + struct.pack(">I", VBLTSIZE_VA)),       # d1
        (0x06824, 6, bytes.fromhex("33fc0041") + struct.pack(">I", VBLTSIZE_VA)),   # #$41 (WritePixel)
        (0x0744C, 6, bytes.fromhex("33e9000a") + struct.pack(">I", VBLTSIZE_VA)),   # $a(a1)
        (0x0762A, 6, bytes.fromhex("33ea001a") + struct.pack(">I", VBLTSIZE_VA)),   # $1a(a2)
        (0x07CA6, 6, bytes.fromhex("33e9002c") + struct.pack(">I", VBLTSIZE_VA)),   # $2c(a1)
        (0x0A1D2, 4, bytes.fromhex("33c8") + struct.pack(">I", VBLTSIZE_VA)),       # a0
        (0x0A2FE, 4, bytes.fromhex("33c8") + struct.pack(">I", VBLTSIZE_VA)),       # a0
        (0x0B39A, 6, bytes.fromhex("33edfff8") + struct.pack(">I", VBLTSIZE_VA)),   # -$8(a5)
        (0x0D938, 6, bytes.fromhex("33edfffa") + struct.pack(">I", VBLTSIZE_VA)),   # -$6(a5)
    ]
    n_blt = 0
    for boff, bsz, mv_bytes in blt_sites:
        stub = mv_bytes + bytes.fromhex("4ef9") + struct.pack(">I", GFX_BLIT_VA)
        stub_va = NEW_ROM_BASE + blt_stub_off
        disp_b = stub_va - (NEW_ROM_BASE + boff + 2)
        if -32768 <= disp_b <= 32767:
            buf[blt_stub_off : blt_stub_off + len(stub)] = stub
            blt_stub_off += len(stub)
            if bsz == 4:
                struct.pack_into(">Hh", buf, boff, 0x6100, disp_b)
            else:
                struct.pack_into(">HhH", buf, boff, 0x6100, disp_b, 0x4E71)
            n_blt += 1
        else:
            # Direct 6-byte jsr into gfx_entry.s (avoids overwriting topaz 9 row 8 @ 0x08C92!)
            assert bsz == 6, f"expected 6-byte instr at {boff:#x}"
            if boff == 0x0B39A:
                target_va = 0x008F0028  # move.w -8(a5), 0x8E9058; bra _do_blit
            elif boff == 0x0D938:
                target_va = 0x008F0038  # move.w -6(a5), 0x8E9058; jmp _do_blit
            else:
                raise AssertionError(f"unexpected distant blt site {boff:#x}")
            struct.pack_into(">HI", buf, boff, 0x4EB9, target_va)
            n_blt += 1
    print(f"Hooked {n_blt}/{len(blt_sites)} graphics.library BLTSIZE sites -> software Blitter ({GFX_BLIT_VA:#x})")

    # The ordinary RTB list already covers these RomTag fields.
    if rtb_normal is None:
        for off_t, _, nm, *_ in tags:
            if off_t == 0x03508:
                continue
            for field_off in (2, 6, 14, 18, 22):
                pv = struct.unpack_from(">I", rom_orig, off_t + field_off)[0]
                if is_rom_ptr(pv):
                    struct.pack_into(">I", buf, off_t + field_off, pv + ROM_DELTA)

    # Relocate dos.library's 19 BCPL ROM BPTR segment pointers (va >> 2, delta = ROM_DELTA >> 2)!
    BPTR_DELTA = ROM_DELTA >> 2  # -0x001C8000
    dos_bptr_offs = rtb_bcpl if rtb_bcpl is not None else [
        0x33E18, 0x33E28, 0x33E2C, 0x33E30, 0x33E34, 0x33E38, 0x33E3C, 0x33E40,
        0x34A88, 0x34CE0, 0x3A788, 0x3B384, 0x3BE6C, 0x3C380, 0x3C608, 0x3C950,
        0x3D858, 0x3DCCC, 0x3ED68,
    ]
    for boff in dos_bptr_offs:
        bv = struct.unpack_from(">I", rom_orig, boff)[0]
        assert 0x003F3000 <= bv < 0x003FFFFF, f"bad dos BPTR @ {boff:#x}: {bv:#x}"
        struct.pack_into(">I", buf, boff, bv + BPTR_DELTA)
        if rtb_base is not None:
            struct.pack_into(">I", rtb_base, boff, bv + BPTR_DELTA)
    print(f"Relocated {len(dos_bptr_offs)} dos.library BCPL ROM BPTR segment pointers")

    # Hook dos.library LoadSeg exit (0x375AE: move.l $c(a1), d1; jmp (a6)) -> 0x8F0048
    # so loaded disk executables get $4.l -> 0x820004 (SysBase) and $0.l -> 0x820000 patched!
    assert buf[0x375AE : 0x375B4] == bytes.fromhex("2229000c4ed6"), \
        f"unexpected LoadSeg exit bytes: {buf[0x375AE:0x375B4].hex()}"
    struct.pack_into(">HI", buf, 0x375AE, 0x4EF9, 0x008F0048)

    # Guard dos.library RdCh (0x35654) when fh_Pos < 0 (e.g. -1 with fh_End == 0 from Shell-Seg)
    assert buf[0x35654 : 0x3565C] == bytes.fromhex("28290008b8a90004"), \
        f"unexpected RdCh bytes: {buf[0x35654:0x3565C].hex()}"
    struct.pack_into(">HIH", buf, 0x35654, 0x4EF9, 0x008F0050, 0x4E71)

    # Patch 0x11B24 (`add.l d1, d0; move.w d0, $58(a4)`) -> jsr 0x8F0064
    assert buf[0x11B24 : 0x11B2A] == bytes.fromhex("d08139400058"), \
        f"unexpected 0x11B24 bytes: {buf[0x11B24:0x11B2A].hex()}"
    struct.pack_into(">HI", buf, 0x11B24, 0x4EB9, 0x008F0064)

    # Patch layers.library BLTSIZE sites (0x22758, 0x2301A: `move.l d0, $54(a3); move.w d5, $58(a3)`) -> jsr 0x8F006C; nop
    for loff in (0x22758, 0x2301A):
        assert buf[loff : loff + 8] == bytes.fromhex("2740005437450058"), \
            f"unexpected layers bytes at {loff:#x}: {buf[loff:loff+8].hex()}"
        struct.pack_into(">HIH", buf, loff, 0x4EB9, 0x008F006C, 0x4E71)

    # Patch the last unpatched $4.w site (0x1377E: movea.l $4.w,a6; jsr -$126(a6)) -> jsr 0x8F0058; nop
    assert buf[0x1377E : 0x13786] == bytes.fromhex("2c7800044eaefeda"), \
        f"unexpected 0x1377E bytes: {buf[0x1377E:0x13786].hex()}"
    struct.pack_into(">HIH", buf, 0x1377E, 0x4EB9, 0x008F0058, 0x4E71)

    # Verify all 24 RomTags in the relocated image
    ok_tags = 0
    for off_t, end_t, nm, *_ in tags:
        mv, es, _, _, _, _, nva, iva, init = struct.unpack_from(">IIBBBbIII", buf, off_t + 2)
        if mv == NEW_ROM_BASE + off_t and NEW_ROM_BASE <= es <= NEW_ROM_BASE + ROM_SIZE and NEW_ROM_BASE <= init < NEW_ROM_BASE + ROM_SIZE:
            ok_tags += 1
        else:
            print(f"  BAD RomTag {nm}: match={mv:#x} end={es:#x} init={init:#x}")
    print(f"Relocated RomTags check: {ok_tags}/{len(tags)} OK")

    runtime_patch_count = None
    runtime_patch_size = None
    if rtb_base is not None:
        runtime_manifest, runtime_patch_count = encode_runtime_patches(rtb_base, buf)
        runtime_patch_size = len(runtime_manifest)
        args.runtime_patches.write_bytes(runtime_manifest)
        print(
            f"Wrote runtime hardware patch manifest {args.runtime_patches} "
            f"({runtime_patch_size} B, {runtime_patch_count} records)"
        )
    if args.output_rom:
        args.output_rom.write_bytes(buf)
        print(f"Wrote offline comparison ROM {args.output_rom} ({len(buf)} B)")

    report = {
        "src_rom": str(args.source_rom),
        "out_rom": str(args.output_rom) if args.output_rom else None,
        "new_base": hex(NEW_ROM_BASE),
        "skick_rtb": str(rtb_path) if rtb_path else None,
        "skick_normal_offsets": len(rtb_normal) if rtb_normal is not None else None,
        "skick_bcpl_offsets": len(rtb_bcpl) if rtb_bcpl is not None else None,
        "skick_skipped_non_rom_offsets": n_rtb_skipped if rtb_normal is not None else None,
        "runtime_patch_manifest": str(args.runtime_patches) if rtb_base is not None else None,
        "runtime_patch_bytes": runtime_patch_size,
        "runtime_patch_records": runtime_patch_count,
        "exec_rom_relocs": n_exec_rom,
        "exec_custom_relocs": n_exec_cust,
        "exec_cia_relocs": n_exec_cia,
        "rest_rom_relocs": n_rest_rom,
        "rest_custom_relocs": n_rest_cust,
        "rest_cia_relocs": n_rest_cia,
        "exec_sysbase_patched": patched_sys,
        "romtags_ok": ok_tags,
        "romtags_total": len(tags),
    }
    args.report.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
