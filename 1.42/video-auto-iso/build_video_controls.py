#!/usr/bin/env python3
"""Deterministic, reversible builders for NX1 1.42 Movie Auto ISO 800-25600 & Unlimited Recording."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ASM_DIR = ROOT / "build" / "asm"
BUILD = ROOT / "build"
SHIPPED = ROOT / "evidence" / "shipped-54579032"
RTOS_INPUT = ROOT.parent / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin"

PINNED_SHA256 = {
    "rtos": "68ae79e0cee47e280a94bdfa17f8badf4c175c16bf580d46441d07528cfae60c",
    "di-camera-app": "1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d",
    "libuser-spec.so": "b563369e13998bc29023cc4c2cd76721ae98fe9f66c090ddce1988a29bd88fef",
    "libmmfcore.so": "1004acf4a36599efc2a8d7f886a951907811e17213d6274a32f4cadca8ef59de",
}

# Disjoint cave addresses (zero overlap with nr_and_ppn1, caf_hardware, slog_caf_fix, slog_curve, slog_color):
RTOS_CAVE_VA = 0x8000D300
RTOS_CAVE_LIMIT = 0x8000D600
USERSPEC_CAVE_VA = 0x00040118
MMFCORE_CAVE_VA = 0x0004FB60
MMFCORE_CAVE_LIMIT = 0x00050000
APP_CAVE_BASE_VA = 0x004D15D8


def arm_branch(src_va: int, dst_va: int, *, link: bool = False, cond: int = 0xE) -> bytes:
    delta = dst_va - src_va - 8
    if delta & 3 or not -(1 << 25) <= delta < (1 << 25):
        raise ValueError(f"Branch out of range: {src_va:#x} -> {dst_va:#x}")
    op = (cond << 28) | (0x0B000000 if link else 0x0A000000) | ((delta >> 2) & 0xFFFFFF)
    return struct.pack("<I", op)


def _wsl(p: Path) -> str:
    s = str(p.resolve())
    return f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}" if os.name == "nt" else s


@functools.lru_cache(maxsize=None)
def _assemble(src: Path, text_va: int, entry_sym: str, extra_defsym: tuple[str, ...] = ()) -> tuple[bytes, dict[str, int]]:
    BUILD.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as td:
        tp = Path(td)
        obj, elf, raw = tp / "c.o", tp / "c.elf", tp / "c.bin"

        def run(cmd: list[str]) -> str:
            full = ["wsl", "-d", "Ubuntu-24.04", "--exec", *cmd] if os.name == "nt" else cmd
            return subprocess.check_output(full, text=True)

        run(["arm-linux-gnueabihf-as", "-march=armv7-a", _wsl(src), "-o", _wsl(obj)])
        ld_cmd = ["arm-linux-gnueabihf-ld", f"-Ttext={text_va:#x}", "-e", entry_sym]
        for ds in extra_defsym or []:
            ld_cmd.extend(["--defsym", ds])
        ld_cmd.extend([_wsl(obj), "-o", _wsl(elf)])
        run(ld_cmd)
        run(["arm-linux-gnueabihf-objcopy", "-O", "binary", "--only-section=.text", _wsl(elf), _wsl(raw)])
        nm_out = run(["arm-linux-gnueabihf-nm", "-n", _wsl(elf)])
        syms = {parts[2]: int(parts[0], 16) for line in nm_out.splitlines() if len(parts := line.split()) == 3}
        return raw.read_bytes(), syms


def _refresh_build_id(buf: bytearray, off: int) -> str:
    buf[off:off + 20] = bytes(20)
    digest = hashlib.sha1(buf).digest()
    buf[off:off + 20] = digest
    return digest.hex()


# ============================================================================
# 1. RTOS
# ============================================================================

def _rtos_spec() -> tuple[bytes, list[tuple[int, bytes, bytes, str]]]:
    code, syms = _assemble(ASM_DIR / "rtos_cave.S", RTOS_CAVE_VA, "rtos_mcb_6b_entry")
    if RTOS_CAVE_VA + len(code) > RTOS_CAVE_LIMIT:
        raise ValueError("RTOS video-controls cave overflow")
    sites = [
        (0x06CA10, bytes.fromhex("08402de9"), arm_branch(0x8006CA10, syms["rtos_mcb_6b_entry"]), "Local UserData 0x6b Movie Auto ISO max"),
        (0x00D8EC, bytes.fromhex("05005ce3"), arm_branch(0x8000D8EC, syms["rtos_mcb_48b24_6b_gate"]), "Stage-1 MCB 0x116b admission & unpack gate"),
        (0x0D8AE4, bytes.fromhex("6b3840e2"), arm_branch(0x800D8AE4, syms["rtos_ipc_6b_gate"]), "Stage-2 MCB 0x116b IPC receiver gate"),
        (0x0A4A9C, bytes.fromhex("6b7842e2"), arm_branch(0x800A4A9C, syms["rtos_photowizard_6b_hook"]), "PhotoWizard UserData[0x6b] packed tone mask"),
        (0x2D5BE0, bytes.fromhex("ba11c4e1"), arm_branch(0x802D5BE0, syms["rtos_movie_limits_init"]), "Movie Sv ceiling init"),
        (0x00DA54, bytes.fromhex("500053e3"), arm_branch(0x8000DA54, syms["rtos_apply_movie_ceilings"]), "Live Movie ceiling refresh"),
        (0x2E05F4, bytes.fromhex("b020a0e3"), arm_branch(0x802E05F4, syms["rtos_secondary_solver_max"]), "Secondary solver Movie max"),
        (0x2DF82C, bytes.fromhex("0b4c44e2"), arm_branch(0x802DF82C, syms["rtos_smart_range_sv_cap"]), "SmartRange+ Movie Sv_q8 ceiling"),
    ]
    return code, sites


def patch_rtos(original: bytes) -> tuple[bytes, dict]:
    if len(original) != 11751744:
        raise ValueError("Unexpected RTOS length")
    code, sites = _rtos_spec()
    out = bytearray(original)
    cave_off = RTOS_CAVE_VA - 0x80000000
    if any(out[cave_off:cave_off + len(code)]):
        raise ValueError(f"RTOS cave {RTOS_CAVE_VA:#x} is not empty")
    out[cave_off:cave_off + len(code)] = code
    for off, old, new, desc in sites:
        if out[off:off + len(old)] != old:
            raise ValueError(f"RTOS preimage mismatch at {off:#x} ({desc}): {out[off:off+len(old)].hex()}")
        out[off:off + len(new)] = new
    res = bytes(out)
    return res, {
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "cave_ranges": [[hex(RTOS_CAVE_VA), hex(RTOS_CAVE_VA + len(code))]],
    }


def unpatch_rtos(patched: bytes) -> bytes:
    code, sites = _rtos_spec()
    out = bytearray(patched)
    cave_off = RTOS_CAVE_VA - 0x80000000
    if bytes(out[cave_off:cave_off + len(code)]) != code:
        raise ValueError(f"RTOS cave {RTOS_CAVE_VA:#x} bytes mismatch on unpatch")
    out[cave_off:cave_off + len(code)] = bytes(len(code))
    for off, old, new, desc in sites:
        if bytes(out[off:off + len(new)]) != new:
            raise ValueError(f"RTOS site mismatch on unpatch at {off:#x} ({desc})")
        out[off:off + len(old)] = old
    return bytes(out)


# ============================================================================
# 2. libuser-spec.so (appends 0x40118..0x401d0, grows BSS +8 at 0x3ccac)
# ============================================================================

_USERSPEC_STOCK_BUILD_ID = bytes.fromhex("25da9b40787ee0af5339273ee04eccd5aa8a7840")


def _userspec_spec() -> tuple[bytes, list[tuple[int, bytes, bytes, str]]]:
    code, syms = _assemble(
        ASM_DIR / "userspec_cave.S", USERSPEC_CAVE_VA, "point_menu_22a", ("bss_22a_sym=0x3ccac",)
    )
    new_fsz = 0x118 + len(code)
    sites = [
        (0x0088, struct.pack("<I", 0x43C8), struct.pack("<I", 0x43D0), "PH[2] RW memsz +8 for key 0x22a"),
        (0x00C4, struct.pack("<II", 0x118, 0x118), struct.pack("<II", new_fsz, new_fsz), "PH[4] RX filesz/memsz"),
        (0x38008, bytes.fromhex("0600001a"), arm_branch(0x40008, syms["point_menu_22a"], cond=0x1), "Point_Menu 0x229 -> 0x22a chain"),
        (0x38088, bytes.fromhex("0100001a"), arm_branch(0x40088, syms["set_value_22a"], cond=0x1), "Set_Value 0x229 -> 0x22a chain"),
        (0x0C9E0, bytes.fromhex("c6cd00ea"), arm_branch(0x0C9E0, syms["default_22a"]), "Default_Value 0x22a+0x229"),
        (0x17DC4, bytes.fromhex("000053e3"), arm_branch(0x17DC4, syms["movie_iso_cfg_25600"]), "Movie Manual ISO 25600 allow"),
    ]
    return code, sites


def patch_user_spec(original: bytes) -> tuple[bytes, dict]:
    if len(original) != 0x38118:
        raise ValueError("Unexpected libuser-spec.so length")
    code, sites = _userspec_spec()
    out = bytearray(original + code)
    for off, old, new, desc in sites:
        if bytes(out[off:off + len(old)]) != old:
            raise ValueError(f"libuser-spec preimage mismatch at {off:#x} ({desc}): {out[off:off+len(old)].hex()}")
        out[off:off + len(new)] = new
    bid = _refresh_build_id(out, 0x104)
    res = bytes(out)
    return res, {
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "gnu_build_id": bid,
        "cave_range": [hex(USERSPEC_CAVE_VA), hex(USERSPEC_CAVE_VA + len(code))],
    }


def unpatch_user_spec(patched: bytes) -> bytes:
    code, sites = _userspec_spec()
    if len(patched) != 0x38118 + len(code) or patched[0x38118:] != code:
        raise ValueError("libuser-spec appended cave mismatch on unpatch")
    out = bytearray(patched[:0x38118])
    for off, old, new, desc in reversed(sites):
        if bytes(out[off:off + len(new)]) != new:
            raise ValueError(f"libuser-spec site mismatch on unpatch at {off:#x} ({desc})")
        out[off:off + len(old)] = old
    out[0x104:0x118] = _USERSPEC_STOCK_BUILD_ID
    return bytes(out)


# ============================================================================
# 3. libmmfcore.so (0x4FB60..0x4FCFC, disjoint from slog_color 0x4F944..0x4FB5C)
# ============================================================================

def _mmfcore_spec(orig_ph1_end: int) -> tuple[bytes, int, list[tuple[int, bytes, bytes, str]]]:
    code, syms = _assemble(ASM_DIR / "mmfcore_cave.S", MMFCORE_CAVE_VA, "mp4_grow_samples")
    cave_end = MMFCORE_CAVE_VA + len(code)
    if cave_end > MMFCORE_CAVE_LIMIT:
        raise ValueError("libmmfcore cave overflow")
    ph1_off = 0x34 + 0x20 + 0x10
    sites = [
        (ph1_off, struct.pack("<II", orig_ph1_end, orig_ph1_end), struct.pack("<II", cave_end, cave_end), "PH[1] RX filesz/memsz"),
        (0x23764, bytes.fromhex("fa3f83e2"), arm_branch(0x23764, syms["mp4_grow_samples"]), "Transactional 216k+ sample growth"),
        (0x23B78, bytes.fromhex("006096e5"), arm_branch(0x23B78, syms["mp4_close_cleanup_hook"]), "Close() heap sample cleanup"),
        (0x24288, bytes.fromhex("1eff2fe1"), arm_branch(0x24288, syms["mp4_dtor_d1_cleanup"]), "~cMP4Writer D1 sample cleanup"),
        (0x242D0, bytes.fromhex("bcbaffeb"), arm_branch(0x242D0, syms["mp4_dtor_d0_cleanup"], link=True), "~cMP4Writer D0 sample cleanup"),
    ]
    return code, cave_end, sites


def patch_mmfcore(original: bytes) -> tuple[bytes, dict]:
    ph1_fsz, ph1_msz = struct.unpack_from("<II", original, 0x34 + 0x20 + 0x10)
    if ph1_fsz != ph1_msz or ph1_fsz > MMFCORE_CAVE_VA:
        raise ValueError(f"Unexpected libmmfcore PH[1] bounds: {ph1_fsz:#x}")
    orig_bid = bytes(original[0x104:0x118])
    code, cave_end, sites = _mmfcore_spec(ph1_fsz)
    out = bytearray(original)
    if any(out[MMFCORE_CAVE_VA:cave_end]):
        raise ValueError("libmmfcore cave 0x4FB60 is not zero")
    for off, old, new, desc in sites:
        if bytes(out[off:off + len(old)]) != old:
            raise ValueError(f"libmmfcore preimage mismatch at {off:#x} ({desc}): {out[off:off+len(old)].hex()}")
        out[off:off + len(new)] = new
    out[MMFCORE_CAVE_VA:cave_end] = code
    bid = _refresh_build_id(out, 0x104)
    res = bytes(out)
    return res, {
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "orig_ph1_end": ph1_fsz,
        "orig_build_id": orig_bid.hex(),
        "gnu_build_id": bid,
        "cave_range": [hex(MMFCORE_CAVE_VA), hex(cave_end)],
    }


_MMFCORE_STOCK_BUILD_ID = bytes.fromhex("3a21863bcc00b53fd83422539cac7e329773dbf1")


def unpatch_mmfcore(patched: bytes, *, orig_ph1_end: int = 0x4F944) -> bytes:
    code, cave_end, sites = _mmfcore_spec(orig_ph1_end)
    out = bytearray(patched)
    if bytes(out[MMFCORE_CAVE_VA:cave_end]) != code:
        raise ValueError("libmmfcore cave mismatch on unpatch")
    out[MMFCORE_CAVE_VA:cave_end] = bytes(len(code))
    for off, old, new, desc in reversed(sites):
        if bytes(out[off:off + len(new)]) != new:
            raise ValueError(f"libmmfcore site mismatch on unpatch at {off:#x} ({desc})")
        out[off:off + len(old)] = old
    out[0x104:0x118] = _MMFCORE_STOCK_BUILD_ID
    return bytes(out)


# ============================================================================
# 4. di-camera-app (disjoint from app_slog_color_range 0x4D1768..0x4D17B8)
# ============================================================================

def _app_spec(orig_app: bytes) -> list[tuple[int, bytes, bytes, str]]:
    code, syms = _assemble(ASM_DIR / "app_cave.S", APP_CAVE_BASE_VA, "movie_menu_18_ctor")

    def slice_va(va_start: int, va_end: int) -> tuple[int, bytes]:
        rel_s, rel_e = va_start - APP_CAVE_BASE_VA, va_end - APP_CAVE_BASE_VA
        return va_start - 0x8000, code[rel_s:rel_e]

    # Exact non-overlapping cave slices in RX segment (leaving 0x4D1700..0x4D17FF 100% untouched!):
    va_ranges = (
        (0x4D15D8, 0x4D15FC, "CAP_FN_ISO_RANGE descriptor immediately before Tone"),
        (0x4D1600, 0x4D16A8, "18-row Movie menu + mask_22a constructor"),
        (0x4D1898, 0x4D18F4, "0x22a capability handlers + time_limit helper"),
        (0x4D1A04, 0x4D1AC4, "0x22a MCB sync + Tone/DB chains"),
        (0x4D1B18, 0x4D1BE0, "Power-on persistent 0x22a loader + path"),
        (0x4D1C20, 0x4D1CA8, "Persistent 0x22a saver & UI commit"),
    )
    covered = {i for va_s, va_e, _ in va_ranges for i in range(va_s - APP_CAVE_BASE_VA, va_e - APP_CAVE_BASE_VA)}
    uncovered = [hex(APP_CAVE_BASE_VA + i) for i, b in enumerate(code) if b != 0 and i not in covered]
    if uncovered:
        raise ValueError(f"Assembled app_cave.S has uncovered non-zero bytes at {uncovered[:8]}")
    slices = [(*slice_va(va_s, va_e), desc) for va_s, va_e, desc in va_ranges]

    patches: list[tuple[int, bytes, bytes, str]] = []
    for f_off, chunk, desc in slices:
        old_chunk = bytes(orig_app[f_off:f_off + len(chunk)])
        # Only 0x4d1600..0x4d1688 has existing 17-row constructor; all other slices must be all-zero!
        if f_off != (0x4D1600 - 0x8000) and any(old_chunk):
            raise ValueError(f"App cave slice {f_off + 0x8000:#x} ({desc}) is non-zero!")
        patches.append((f_off, old_chunk, chunk, desc))

    # Menu counts, Tone choice relocation, BSS growth (+0x2c: 0x65c0d4 -> 0x65c100)
    patches.append((0x4D1510 - 0x8000, struct.pack("<I", 0x0065C044), struct.pack("<I", 0x0065C068), "Tone choices -> 0x65c068"))
    for parent_off in (0x503B74, 0x503C04, 0x503C94, 0x503D24, 0x50FE5C, 0x51051C, 0x5105AC, 0x51063C):
        patches.append((parent_off, bytes.fromhex("11000000e0bd6500"), bytes.fromhex("12000000e0bd6500"), f"Movie18 parent @ {parent_off:#x}"))
    for end_off in (0x1E390, 0x31640, 0x34600, 0x4D9F0):
        patches.append((end_off, struct.pack("<I", 0x0065C0D4), struct.pack("<I", 0x0065C100), f"_end -> 0x65c100 @ {end_off:#x}"))
    patches.extend([
        (0x0000C8, struct.pack("<I", 0x001820D4), struct.pack("<I", 0x00182100), "PH[4] RW memsz +0x2c"),
        (0x5253C8, struct.pack("<I", 0x0012725C), struct.pack("<I", 0x00127288), ".bss sh_size +0x2c"),
        (0x045384, struct.pack("<I", 0x00000264), struct.pack("<I", 0x00000288), "menu_dep1_movie_list size -> 648"),
        # 5 dispatch table slots for key 0x22a
        (0x2C886C, struct.pack("<I", 0x002D3080), struct.pack("<I", syms["get_22a_cap"]), "Get22a slot"),
        (0x2CB6DC, struct.pack("<I", 0x002D40E8), struct.pack("<I", syms["pure_22a_cap"]), "Pure22a slot"),
        (0x2CC688, struct.pack("<I", 0x002D5038), struct.pack("<I", syms["set_22a_cap"]), "Set22a slot"),
        (0x2CD5FC, struct.pack("<I", 0x002D5704), struct.pack("<I", syms["default_22a_cap"]), "Default22a slot"),
        (0x2D133C, struct.pack("<I", 0x002D9C78), struct.pack("<I", 0x002D9B08), "Changed_Attributes 0x22a slot"),
        # Persistence, MCB sync, DB getter, Power-On load
        (0x4D1818 - 0x8000, bytes.fromhex("08402de9"), arm_branch(0x4D1818, syms["mm_set_userspec_22a_check"]), "0x20bbdc -> 0x22a MCB sync"),
        (0x4D1870 - 0x8000, bytes.fromhex("051081e1"), arm_branch(0x4D1870, syms["pack_22a_into_r1"], link=True), "0x4d1820/0x4d14a0 -> atomic 0x006b1X0T MCB"),
        (0x4D1C08 - 0x8000, bytes.fromhex("3c00001a"), arm_branch(0x4D1C08, syms["save_and_commit_22a"], cond=0x1), "UI_Set_Value 0x229 -> 0x22a chain"),
        (0x4D1E40 - 0x8000, bytes.fromhex("30402de9"), arm_branch(0x4D1E40, syms["db_get_22a_check"]), "DB getter 0x229 -> 0x22a chain"),
        (0x20014C - 0x8000, bytes.fromhex("5d6dfbeb"), arm_branch(0x20014C, syms["power_on_load_22a"], link=True), "Power-On load 0x22a"),
        # Manual Movie ISO up to 25600 (menu & physical dial during recording)
        (0x2D0AA8 - 0x8000, bytes.fromhex("0300000a"), arm_branch(0x2D0AA8, 0x2D0ADC, cond=0x0), "Movie d1 menu allows <=25600"),
        (0x2D0B10 - 0x8000, bytes.fromhex("0810a0e3"), bytes.fromhex("0a10a0e3"), "Movie rec d1 disables only 51200"),
        (0x2D0B6C - 0x8000, bytes.fromhex("0300000a"), arm_branch(0x2D0B6C, 0x2D0BA0, cond=0x0), "Movie d2 menu allows <=25600"),
        (0x2D0BD4 - 0x8000, bytes.fromhex("1410a0e3"), bytes.fromhex("1a10a0e3"), "Movie rec d2 disables only 51200"),
        (0x104AFC - 0x8000, bytes.fromhex("070056e3"), bytes.fromhex("090056e3"), "Movie rec dial 1-EV allows <=25600"),
        (0x104B14 - 0x8000, bytes.fromhex("130055e3"), bytes.fromhex("190055e3"), "Movie rec dial 1/3-EV allows <=25600"),
        # Unlimited video recording duration + true capacity OSD
        (0x1140C8 - 0x8000, bytes.fromhex("0370a0a1"), bytes.fromhex("00f020e3"), "Remove 1799s (29:59) clamp"),
        (0x1140D0 - 0x8000, bytes.fromhex("2f00000a"), arm_branch(0x1140D0, 0x114194), "Keep true per-file seconds in UI_0x259"),
        (0x1141B8 - 0x8000, bytes.fromhex("0710a0e1"), arm_branch(0x1141B8, syms["set_camcorder_time_limit"], link=True), "Pass 0x7fffffff time_limit to camcorder"),
        (0x24AC44 - 0x8000, bytes.fromhex("cf0900e3"), arm_branch(0x24AC44, 0x24AC78), "Bypass 29:59 fader auto-stop; keep MAX_SIZE & thermal"),
    ])
    return patches


# Cached stock 17-row constructor bytes at 0x4d1600..0x4d1688 for deterministic unpatch_app()
_STOCK_4D1600_HEX = (
    "ff5f2de9d80e0ee3510040e3e01d0be3651040e30320a0e3f80fb0e8f80fa1e8"
    "012052e2fbffff1a000501e34d0040e3f80fb0e8f80fa1e8440f0ee3510040e3"
    "0d20a0e3f80fb0e8f80fa1e8012052e2fbffff1a240501e34d0040e30420a0e3"
    "f80fb0e8f80fa1e8012052e2fbffff1a880002e3600040e30f10a0e3001080e5"
    "ff5fbde87120fbea" + ("00" * 32)
)


def patch_app(original: bytes) -> tuple[bytes, dict]:
    patches = _app_spec(original)
    out = bytearray(original)
    for off, old, new, desc in patches:
        if bytes(out[off:off + len(old)]) != old:
            raise ValueError(f"di-camera-app preimage mismatch at {off:#x} ({desc}): {out[off:off+len(old)].hex()}")
        out[off:off + len(new)] = new
    bid = _refresh_build_id(out, 0x178)
    res = bytes(out)
    return res, {
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "gnu_build_id": bid,
        "patch_count": len(patches),
    }


def unpatch_app(patched: bytes) -> bytes:
    # Build reference preimage table using known stock 0x4d1600 bytes + zeros for cave slices
    dummy = bytearray(patched)
    f_4d1600 = 0x4D1600 - 0x8000
    stock_ctor = bytes.fromhex(_STOCK_4D1600_HEX)
    dummy[f_4d1600:f_4d1600 + len(stock_ctor)] = stock_ctor
    for va_s, va_e in ((0x4D15D8, 0x4D15FC), (0x4D1898, 0x4D18F4), (0x4D1A04, 0x4D1AC4), (0x4D1B18, 0x4D1BE0), (0x4D1C20, 0x4D1CA8)):
        dummy[va_s - 0x8000:va_e - 0x8000] = bytes(va_e - va_s)
    patches = _app_spec(bytes(dummy))
    out = bytearray(patched)
    for off, old, new, desc in reversed(patches):
        if bytes(out[off:off + len(new)]) != new:
            raise ValueError(f"di-camera-app site mismatch on unpatch at {off:#x} ({desc})")
        out[off:off + len(old)] = old
    _refresh_build_id(out, 0x178)
    return bytes(out)


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    rtos_in = RTOS_INPUT.read_bytes()
    app_in = (SHIPPED / "di-camera-app").read_bytes()
    lib_in = (SHIPPED / "libuser-spec.so").read_bytes()
    core_in = (SHIPPED / "libmmfcore.so").read_bytes()

    for key, data in (("rtos", rtos_in), ("di-camera-app", app_in), ("libuser-spec.so", lib_in), ("libmmfcore.so", core_in)):
        if hashlib.sha256(data).hexdigest() != PINNED_SHA256[key]:
            raise ValueError(f"Input SHA-256 mismatch for {key}")

    rtos_out, rtos_meta = patch_rtos(rtos_in)
    lib_out, lib_meta = patch_user_spec(lib_in)
    app_out, app_meta = patch_app(app_in)
    core_out, core_meta = patch_mmfcore(core_in)

    (BUILD / "caf-hardware-video-controls-rtos.bin").write_bytes(rtos_out)
    (BUILD / "libuser-spec.so").write_bytes(lib_out)
    (BUILD / "di-camera-app").write_bytes(app_out)
    (BUILD / "libmmfcore.so").write_bytes(core_out)

    manifest = {
        "rtos": rtos_meta,
        "libuser-spec.so": lib_meta,
        "di-camera-app": app_meta,
        "libmmfcore.so": core_meta,
    }
    (BUILD / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
