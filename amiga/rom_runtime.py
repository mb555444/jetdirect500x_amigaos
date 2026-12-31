"""Canonical raw Kickstart and runtime relocation payload shared by loaders."""

import hashlib
import os
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROMS_DIR = HERE / "roms"
BUILD_DIR = HERE.parent / "build"

KICK_ROM_PATH = Path(os.environ.get("KICK13_ROM", str(ROMS_DIR / "kick13.rom")))
RTB_PATH = Path(os.environ.get("KICK13_RTB", str(ROMS_DIR / "kick34005.A500.RTB")))
PATCH_PATH = BUILD_DIR / "kick13_runtime_patches.bin"

ROM_MD5 = "82a21c1890cae844b3df741f2762d48d"
RTB_MD5 = "7eb13d974af0992d672b67c317a7e0a1"
PATCH_MD5 = "79e9f15ea368df08258056adcd6b0685"

ROMDATA_ADDR = 0x008E9400
ROMDATA_LIMIT = 0x008F0000


def load_runtime_images():
    """Return the unmodified ROM and its RTB+patch payload after strict checks."""
    rom = KICK_ROM_PATH.read_bytes()
    rtb = RTB_PATH.read_bytes()
    patches = PATCH_PATH.read_bytes()

    for label, blob, expected in (
        ("Kickstart ROM", rom, ROM_MD5),
        ("SKick RTB", rtb, RTB_MD5),
        ("runtime patch manifest", patches, PATCH_MD5),
    ):
        actual = hashlib.md5(blob).hexdigest()
        if actual != expected:
            raise RuntimeError(f"Refusing mismatched {label}: MD5 {actual}, expected {expected}")

    if len(rom) != 0x40000 or len(rtb) != 4020:
        raise RuntimeError("unexpected Kickstart/RTB length")
    if patches[:4] != b"M4PT" or len(patches) < 12:
        raise RuntimeError("invalid runtime patch manifest header")
    version, _count, total = struct.unpack_from(">HHI", patches, 4)
    if version != 1 or total != len(patches):
        raise RuntimeError("unsupported or truncated runtime patch manifest")
    package = rtb + patches
    if ROMDATA_ADDR + len(package) > ROMDATA_LIMIT:
        raise RuntimeError(f"RTB + runtime patches exceed reserved RAM: {len(package)} bytes")
    return rom, package
