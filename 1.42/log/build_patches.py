#!/usr/bin/env python3
"""Build and verify Review Item 1 patches (HEVC VUI / MP4 colr + S-Log2/3 Tone Curves).

Never touches external workspaces or /tmp. All outputs remain under this workspace's build/ and evidence/.
"""

import hashlib
import json
import os
import shutil
import struct
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PARENT = ROOT.parent
SHIPPED_DIR = PARENT / "video-controls-142-20261118" / "evidence" / "shipped-54579032"
RTOS_IN = PARENT / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin"
BUILD = ROOT / "build"
EVIDENCE = ROOT / "evidence"

EXPECTED_SHA256 = {
    "caf-hardware-rtos.bin": "68ae79e0cee47e280a94bdfa17f8badf4c175c16bf580d46441d07528cfae60c",
    "di-camera-app": "1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d",
    "libmmfcore.so": "1004acf4a36599efc2a8d7f886a951907811e17213d6274a32f4cadca8ef59de",
}

# Verified S-Log2 / S-Log3 19-point (X, Y) knots:
# - Preserves S-Log2 Black (90), 18% Gray (X=146 -> 347.11), 90% White (581.73), and Clip (1023 @ 11186..16383)
#   verbatim by keeping X[4..18] and Y[4..18] 100% unchanged while refining deep-shadow X[1..3]/Y[1..3].
# - Refines S-Log3 linear-toe transition X[1..4]/Y[1..4] and upper-mid X[14..15]/Y[14..15] while keeping
#   Black (95), 18% Gray (420.42), 90% White (598.08), and Highlight ceiling (950 @ 16383) unchanged.
SLOG2_X_NEW = (0, 9, 33, 78, 146, 250, 418, 655, 1016, 1516, 2200, 2894, 3824, 5469, 7546, 9600, 11186, 11368, 16383)
SLOG2_Y_NEW = (90, 125, 192, 272, 347, 421, 496, 565, 634, 698, 758, 802, 848, 906, 959, 998, 1023, 1023, 1023)
SLOG3_X_NEW = (0, 8, 11, 17, 30, 52, 92, 160, 280, 480, 835, 1422, 2311, 3799, 5880, 8850, 12805, 15425, 16383)
SLOG3_Y_NEW = (95, 162, 183, 214, 261, 313, 371, 430, 491, 551, 613, 673, 728, 784, 834, 880, 922, 943, 950)


def arm_branch(src_va: int, dst_va: int, link: bool = False, cond: int = 0xE) -> bytes:
    delta = dst_va - src_va - 8
    if delta & 3 or not -(1 << 25) <= delta < (1 << 25):
        raise ValueError(f"ARM branch out of range: {src_va:#x} -> {dst_va:#x}")
    op = (cond << 28) | (0x0B000000 if link else 0x0A000000) | ((delta >> 2) & 0xFFFFFF)
    return struct.pack("<I", op)


def wsl_path(p: Path) -> str:
    s = str(p.resolve())
    if os.name == "nt":
        return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/")
    return s


def assemble_cave(src_file: Path, text_va: int, entry_sym: str, prefix_name: str):
    work = BUILD / "asm"
    work.mkdir(parents=True, exist_ok=True)
    obj = work / f"{prefix_name}.o"
    elf = work / f"{prefix_name}.elf"
    raw = work / f"{prefix_name}.bin"
    dis = BUILD / f"{prefix_name}.dis"

    def run_tool(cmd):
        if os.name == "nt":
            full = ["wsl", "-d", "Ubuntu-24.04", "--cd", wsl_path(ROOT), "--exec", "env", "TMPDIR=build/asm", *cmd]
        else:
            full = ["env", "TMPDIR=build/asm", *cmd]
        return subprocess.run(full, cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace")

    rel_src = src_file.relative_to(ROOT).as_posix()
    rel_obj = obj.relative_to(ROOT).as_posix()
    rel_elf = elf.relative_to(ROOT).as_posix()
    rel_raw = raw.relative_to(ROOT).as_posix()

    run_tool(["arm-linux-gnueabihf-as", "-march=armv7-a", rel_src, "-o", rel_obj])
    run_tool(["arm-linux-gnueabihf-ld", f"-Ttext={text_va:#x}", "-e", entry_sym, rel_obj, "-o", rel_elf])
    run_tool(["arm-linux-gnueabihf-objcopy", "-O", "binary", "--only-section=.text", rel_elf, rel_raw])
    nm_out = run_tool(["arm-linux-gnueabihf-nm", "-n", rel_elf]).stdout
    dis_out = run_tool(["arm-linux-gnueabihf-objdump", "-d", rel_elf]).stdout
    dis.write_text(dis_out, encoding="utf-8")

    symbols = {}
    for line in nm_out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            symbols[parts[2]] = int(parts[0], 16)
    code = raw.read_bytes()
    shutil.rmtree(work, ignore_errors=True)
    return code, symbols


def refresh_gnu_build_id(elf_bytes: bytearray, desc_offset: int) -> str:
    elf_bytes[desc_offset:desc_offset + 20] = bytes(20)
    digest = hashlib.sha1(elf_bytes).digest()
    elf_bytes[desc_offset:desc_offset + 20] = digest
    return digest.hex()


def read_pinned(path: Path, key: str) -> bytes:
    data = path.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    if actual != EXPECTED_SHA256[key]:
        raise ValueError(f"Pinned input SHA-256 mismatch for {key}: {actual}")
    return data


def build_mmfcore():
    orig = read_pinned(SHIPPED_DIR / "libmmfcore.so", "libmmfcore.so")
    cave_va = 0x4F944
    code, syms = assemble_cave(ROOT / "mmfcore_slog_color.S", cave_va, "mmfcore_cave_start", "mmfcore_slog_color")
    cave_end = cave_va + len(code)
    if cave_end > 0x4FB60 or syms["patch_hvcc_slog_vui"] != 0x4F98C or len(code) % 4 != 0:
        raise ValueError(f"libmmfcore cave overflow or misaligned symbol: {cave_va:#x}..{cave_end:#x}")
    if orig[cave_va:cave_end] != bytes(len(code)):
        raise ValueError("libmmfcore cave span is not all-zero in stock binary")

    out = bytearray(orig)
    # Extend PH[1] PT_LOAD (offset 0x34 + 1*0x20 = 0x54; p_filesz @ +0x10=0x64, p_memsz @ +0x14=0x68)
    ph1_off = 0x34 + 0x20
    p_type, p_offset, p_vaddr, _, p_filesz, p_memsz, p_flags, _ = struct.unpack_from("<8I", out, ph1_off)
    assert (p_type, p_offset, p_vaddr, p_filesz, p_memsz, p_flags) == (1, 0, 0, 0x4F944, 0x4F944, 5)
    struct.pack_into("<II", out, ph1_off + 0x10, cave_end, cave_end)

    # Write assembled cave
    out[cave_va:cave_end] = code

    # Patch sites (verify exact stock preimages)
    sites = [
        # cMP4Writer::mp4_write_colr (0x22484)
        (0x22484, "70402de9", arm_branch(0x22484, syms["mp4_colr_entry"]), "mp4_write_colr entry saves r7=track->color_range"),
        (0x2252C, "0110a0e3", arm_branch(0x2252C, syms["mp4_colr_prim"], link=True), "mp4_write_colr colour_primaries=2/9 for S-Log2-3/HLG"),
        (0x22538, "0110a0e3", arm_branch(0x22538, syms["mp4_colr_trc"], link=True), "mp4_write_colr transfer_characteristics=2/18 for S-Log2-3/HLG"),
        (0x2256C, "7040bde8", arm_branch(0x2256C, syms["mp4_colr_exit"]), "mp4_write_colr epilogue restores r7"),
        # cTimeLapseWriter::mp4_write_colr (0x1a1dc)
        (0x1A1DC, "30402de9", arm_branch(0x1A1DC, syms["tl_colr_entry"]), "TimeLapse mp4_write_colr entry saves r7=track->color_range"),
        (0x1A280, "0110a0e3", arm_branch(0x1A280, syms["mp4_colr_prim"], link=True), "TimeLapse colour_primaries=2/9 for S-Log2-3/HLG"),
        (0x1A28C, "0110a0e3", arm_branch(0x1A28C, syms["mp4_colr_trc"], link=True), "TimeLapse transfer_characteristics=2/18 for S-Log2-3/HLG"),
        (0x1A2AC, "3040bde8", arm_branch(0x1A2AC, syms["tl_colr_exit"]), "TimeLapse mp4_write_colr epilogue restores r7"),
        # cMmfVideoEncoder::ProcessMetadata (0x37f24)
        (0x37F24, "7ca09de5", arm_branch(0x37F24, syms["patch_hvcc_slog_vui"], link=True), "Rewrite hvcC SPS VUI (1,1,1)->(2,2,1)/(9,18,1) for S-Log2-3/HLG"),
        # cMmfRecorder::StbyToRecord (0x3e2a0)
        (0x3E2A0, "30a194e5", arm_branch(0x3E2A0, syms["stby_to_rec_colr_sync"]), "StbyToRecord copies m_param.color_range (+0xe8) -> m_colorRange (+0x1dc)"),
    ]
    for rva, old_hex, new_bytes, desc in sites:
        if out[rva:rva + 4] != bytes.fromhex(old_hex):
            raise ValueError(f"Preimage mismatch at libmmfcore {rva:#x} ({desc}): {out[rva:rva+4].hex()}")
        out[rva:rva + 4] = new_bytes

    # Refresh .note.gnu.build-id descriptor (@ 0xf4 + 16 = 0x104)
    assert out[0xF4:0x104] == b"\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00"
    build_id = refresh_gnu_build_id(out, 0x104)

    target = BUILD / "libmmfcore-slog-color.so"
    target.write_bytes(out)
    return {
        "output": str(target.relative_to(ROOT)),
        "source_sha256": EXPECTED_SHA256["libmmfcore.so"],
        "patched_sha256": hashlib.sha256(out).hexdigest(),
        "bytes": len(out),
        "gnu_build_id": build_id,
        "cave_rva_range": [hex(cave_va), hex(cave_end)],
        "symbols": {k: hex(v) for k, v in syms.items()},
        "patch_sites": [{"rva": hex(r), "old": o, "new": n.hex(), "purpose": d} for r, o, n, d in sites],
    }


def build_app():
    orig = read_pinned(SHIPPED_DIR / "di-camera-app", "di-camera-app")
    cave_va = 0x4D1768
    cave_off = cave_va - 0x8000
    code, syms = assemble_cave(ROOT / "app_slog_color_range.S", cave_va, "app_cave_start", "app_slog_color_range")
    if cave_off + len(code) > 0x4C9800 or len(code) % 4 != 0:
        raise ValueError("di-camera-app cave overflowed 0x4c9768..0x4c9800")
    if orig[cave_off:cave_off + len(code)] != bytes(len(code)):
        raise ValueError("di-camera-app cave span 0x4c9768 is not zero")

    out = bytearray(orig)
    out[cave_off:cave_off + len(code)] = code

    sites = [
        # VA 0x4d14b0 (file 0x4c94b0): branch to slog_color_range_tail (zeroes dead 12B tail 0x4c94b4..0x4c94bf)
        (0x4C94B0, 0x4D14B0, "000050e30530a0010030a0130780bde8",
         arm_branch(0x4D14B0, syms["slog_color_range_tail"]) + bytes(12),
         "video-color-range selector emits 3 for S-Log2/3, 0 for HLG, stock r5 for Original/Vivid/DR"),
        # VA 0x4d1808 & 0x4d1814 (file 0x4c9808 & 0x4c9814): redirect 0x1f7/0x229 notifier to live-sync video-color-range
        (0x4C9808, 0x4D1808, "0400000a",
         arm_branch(0x4D1808, syms["tone_notifier_with_colr_sync"], cond=0x0),
         "0x1f7 notifier refreshes video-color-range in camcorder standby/preview states"),
        (0x4C9814, 0x4D1814, "0100000a",
         arm_branch(0x4D1814, syms["tone_notifier_with_colr_sync"], cond=0x0),
         "0x229 notifier refreshes video-color-range in camcorder standby/preview states"),
        # VA 0x1fb1ac (file 0x1f31ac): refresh video-color-range right before mmf_camcorder_record
        (0x1F31AC, 0x1FB1AC, "b286fbeb",
         arm_branch(0x1FB1AC, syms["record_with_colr_sync"], link=True),
         "0x1fb0c0 refreshes video-color-range immediately before mmf_camcorder_record"),
    ]
    for off, va, old_hex, new_bytes, desc in sites:
        old_b = bytes.fromhex(old_hex)
        if out[off:off + len(old_b)] != old_b:
            raise ValueError(f"Preimage mismatch at di-camera-app VA {va:#x}: {out[off:off+len(old_b)].hex()}")
        out[off:off + len(new_bytes)] = new_bytes

    # Refresh .note.gnu.build-id descriptor (@ 0x168 + 16 = 0x178, exact userland.py recipe)
    assert out[0x168:0x178] == b"\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00"
    build_id = refresh_gnu_build_id(out, 0x178)

    target = BUILD / "di-camera-app-slog-color"
    target.write_bytes(out)
    return {
        "output": str(target.relative_to(ROOT)),
        "source_sha256": EXPECTED_SHA256["di-camera-app"],
        "patched_sha256": hashlib.sha256(out).hexdigest(),
        "bytes": len(out),
        "gnu_build_id": build_id,
        "cave_va_range": [hex(cave_va), hex(cave_va + len(code))],
        "symbols": {k: hex(v) for k, v in syms.items()},
        "patch_sites": [{"file_offset": hex(o), "va": hex(v), "old": oh, "new": nb.hex(), "purpose": d}
                        for o, v, oh, nb, d in sites],
    }


def build_rtos():
    orig = read_pinned(RTOS_IN, "caf-hardware-rtos.bin")
    cave_va = 0x8000D878
    cave_off = cave_va - 0x80000000
    code, syms = assemble_cave(ROOT / "rtos_slog_curve_fix.S", cave_va, "slog_neg_x_step", "rtos_slog_curve_fix")
    if cave_va + len(code) > 0x8000D89C or len(code) != 16:
        raise ValueError(f"Unexpected RTOS cave size: {len(code)}")
    if orig[cave_off:cave_off + len(code)] != bytes(len(code)):
        raise ValueError("RTOS 0x8000d878 padding is not zero")

    # Assemble 4-channel OOC cave at 0x8000AEF4..0x8000B100 (524B zero cave after slog_caf_fix 0x8000AEF0)
    ooc_va = 0x8000AEF4
    ooc_off = ooc_va - 0x80000000
    ooc_code, ooc_syms = assemble_cave(
        ROOT / "rtos_slog_color_accuracy.S", ooc_va, "slog_color_acc_start", "rtos_slog_color_accuracy"
    )
    if ooc_va + len(ooc_code) > 0x8000B100 or len(ooc_code) % 4 != 0:
        raise ValueError(f"OOC cave overflowed 0x8000aef4..0x8000b100: size={len(ooc_code)}")
    if orig[ooc_off:ooc_off + len(ooc_code)] != bytes(len(ooc_code)):
        raise ValueError("RTOS 0x8000aef4 cave is not all-zero")

    # Assemble CC row-sum=128 + exact BT.709 R2Y cave at 0x8000E674..0x8000E748 (212B zero cave)
    cc_va = 0x8000E674
    cc_off = cc_va - 0x80000000
    cc_code, cc_syms = assemble_cave(
        ROOT / "rtos_slog_cc_r2y.S", cc_va, "slog_cc_r2y_start", "rtos_slog_cc_r2y"
    )
    if cc_va + len(cc_code) > 0x8000E748 or len(cc_code) % 4 != 0:
        raise ValueError(f"CC/R2Y cave overflowed 0x8000e674..0x8000e748: size={len(cc_code)}")
    if orig[cc_off:cc_off + len(cc_code)] != bytes(len(cc_code)):
        raise ValueError("RTOS 0x8000e674 cave is not all-zero")

    out = bytearray(orig)
    out[cave_off:cave_off + len(code)] = code
    out[ooc_off:ooc_off + len(ooc_code)] = ooc_code
    out[cc_off:cc_off + len(cc_code)] = cc_code

    # 1. Fix Half-0 sub-black branch bug at 0x8000b8c4: b 0x80392a00 -> b 0x803929fc
    if out[0xB8C4:0xB8C8] != bytes.fromhex("4d1c0eea"):
        raise ValueError("Preimage mismatch at 0x8000b8c4")
    out[0xB8C4:0xB8C8] = arm_branch(0x8000B8C4, 0x803929FC)

    # 2. Detour 0x8000e064 (`ldr r3, [sp, #0x150]`) -> slog_neg_x_step (0x8000d878)
    if out[0xE064:0xE068] != bytes.fromhex("50319de5"):
        raise ValueError("Preimage mismatch at 0x8000e064")
    out[0xE064:0xE068] = arm_branch(0x8000E064, syms["slog_neg_x_step"])

    # 3. Update S-Log2 / S-Log3 X grids and Y rows (verify Normal/V/DR/HLG untouched)
    old_s2_x = struct.unpack_from("<19i", out, 0xE150)
    old_s3_x = struct.unpack_from("<19i", out, 0xE19C)
    old_s2_y = struct.unpack_from("<19i", out, 0xD610 + 3 * 0x4C)
    old_s3_y = struct.unpack_from("<19i", out, 0xD610 + 4 * 0x4C)
    assert old_s2_x[0] == 0 and old_s2_x[4:] == SLOG2_X_NEW[4:]
    assert old_s2_y[0] == 90 and old_s2_y[4:] == SLOG2_Y_NEW[4:]
    assert old_s3_x[0] == 0 and old_s3_y[0] == 95 and old_s3_y[-1] == 950

    struct.pack_into("<19i", out, 0xE150, *SLOG2_X_NEW)
    struct.pack_into("<19i", out, 0xE19C, *SLOG3_X_NEW)
    struct.pack_into("<19i", out, 0xD610 + 3 * 0x4C, *SLOG2_Y_NEW)
    struct.pack_into("<19i", out, 0xD610 + 4 * 0x4C, *SLOG3_Y_NEW)

    # 4. Detour 0x8000c194 (`push {r4, r5, r6, lr}`) -> slog_ooc_4ch_sync (4-channel per-Bayer OOC)
    if out[0xC194:0xC198] != bytes.fromhex("70402de9"):
        raise ValueError(f"Preimage mismatch at 0x8000c194: {out[0xC194:0xC198].hex()}")
    out[0xC194:0xC198] = arm_branch(0x8000C194, ooc_syms["slog_ooc_4ch_sync"])

    # 5. Redirect 3x bl 0x80384e8c inside cc_gamut_apply (0x8000e0f0, 0x8000e110, 0x8000e130) -> slog_cc_mul_norm128
    for call_off, old_hex in ((0xE0F0, "65db0deb"), (0xE110, "5ddb0deb"), (0xE130, "55db0deb")):
        if out[call_off:call_off + 4] != bytes.fromhex(old_hex):
            raise ValueError(f"Preimage mismatch at {0x80000000 + call_off:#x}: {out[call_off:call_off+4].hex()}")
        out[call_off:call_off + 4] = arm_branch(0x80000000 + call_off, cc_syms["slog_cc_mul_norm128"], link=True)

    # 6. Redirect 0x803866e8 (`bl 0x804d9718` in Movie Full-Range BT.709 R2Y) -> slog_r2y_bt709_exact
    if out[0x3866E8:0x3866EC] != bytes.fromhex("0a4c05eb"):
        raise ValueError(f"Preimage mismatch at 0x803866e8: {out[0x3866E8:0x3866EC].hex()}")
    out[0x3866E8:0x3866EC] = arm_branch(0x803866E8, cc_syms["slog_r2y_bt709_exact"], link=True)

    # Verify Normal/Vivid/DR Y rows and HLG X/Y rows are 100% untouched
    assert out[0xD610:0xD610 + 3 * 0x4C] == orig[0xD610:0xD610 + 3 * 0x4C]
    assert out[0xD610 + 5 * 0x4C:0xD610 + 6 * 0x4C] == orig[0xD610 + 5 * 0x4C:0xD610 + 6 * 0x4C]
    assert out[0xE1E8:0xE1E8 + 0x4C] == orig[0xE1E8:0xE1E8 + 0x4C]

    all_syms = {**syms, **ooc_syms, **cc_syms}
    target = BUILD / "caf-hardware-slog-curve-rtos.bin"
    target.write_bytes(out)
    return {
        "output": str(target.relative_to(ROOT)),
        "source_sha256": EXPECTED_SHA256["caf-hardware-rtos.bin"],
        "patched_sha256": hashlib.sha256(out).hexdigest(),
        "bytes": len(out),
        "cave_va_range": [hex(cave_va), hex(cave_va + len(code))],
        "ooc_cave_va_range": [hex(ooc_va), hex(ooc_va + len(ooc_code))],
        "cc_r2y_cave_va_range": [hex(cc_va), hex(cc_va + len(cc_code))],
        "symbols": {k: hex(v) for k, v in all_syms.items()},
        "patch_sites": [
            {"va": "0x8000b8c4", "old": "4d1c0eea", "new": out[0xB8C4:0xB8C8].hex(),
             "purpose": "Restore 0x803929fc ldr r3,[sp,#0x1a4] before Half-0 sub-black slope calculation"},
            {"va": "0x8000e064", "old": "50319de5", "new": out[0xE064:0xE068].hex(),
             "purpose": "Use X_neg=[-3,-2,-1] for S-Log2/3 while preserving HLG [-6,-4,-2]"},
            {"va": "0x8000d878", "old": "00" * 16, "new": code.hex(),
             "purpose": "16B slog_neg_x_step helper"},
            {"va": "0x8000aef4", "bytes": len(ooc_code),
             "purpose": "slog_ooc_4ch_sync 4-channel per-Bayer-channel Optical Black filter"},
            {"va": "0x8000e674", "bytes": len(cc_code),
             "purpose": "slog_cc_mul_norm128 (CC row_sum=128) + slog_r2y_bt709_exact"},
            {"va": "0x8000c194", "old": "70402de9", "new": out[0xC194:0xC198].hex(),
             "purpose": "Detour UHD/DCI Movie OOC to 4-channel per-Bayer-channel OBD sync"},
            {"va": "0x8000e0f0/e110/e130", "purpose": "Normalize all 3 CC gamut matrices to exact row sum 128"},
            {"va": "0x803866e8", "old": "0a4c05eb", "new": out[0x3866E8:0x3866EC].hex(),
             "purpose": "Use exact unboosted ITU-R BT.709 R2Y [-29,-99,128; 128,-116,-12] for S-Log2/3 & HLG"},
            {"va": "0x8000e150", "purpose": "Refined S-Log2 X[1..3] = [9, 33, 78] (X[0], X[4..18] unchanged)"},
            {"va": "0x8000d6f4", "purpose": "Refined S-Log2 Y[1..3] = [125, 192, 272] (Y[0], Y[4..18] unchanged)"},
            {"va": "0x8000e19c", "purpose": "Refined S-Log3 X grid eliminating 3.83 CV10 linear-toe sag"},
            {"va": "0x8000d740", "purpose": "Refined S-Log3 Y row (<0.50 CV10 across all 0..16383)"},
        ],
    }


def main():
    BUILD.mkdir(parents=True, exist_ok=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    manifest = {
        "mmfcore": build_mmfcore(),
        "di_camera_app": build_app(),
        "rtos": build_rtos(),
    }
    (BUILD / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
