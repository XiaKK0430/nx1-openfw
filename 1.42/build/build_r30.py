"""Build and package NX1 R54 on top of sealed R45 (preserving R29 AF, R53 OOC/WB1/AWB, & S-Log2 S-Gamut).

R54 adds:
  1. Weakened hardware CNR in active Movie Log modes (.cnr_weak @ 0x8000bcf0..0x8000bd78):
     shifts Log CNR lookup from nominal ISO (+boost) down to physical sensor ISO
     (S-Log2/3: Sv-48, HLG: Sv-16, floor>=56), reducing ISO 800 CNR strength 20->0 and
     ISO 1600 strength 28..36->4 while keeping Original (gm=0) & Still 100% stock.
  2. Gamma menu gamut labels in di-camera-app (Entry 7 RootFS):
     "S-Log2 (S-Gamut)", "S-Log3 (S-Gamut3.Cine)", "HLG (BT.2020)" in verified zero cave
     0x4d16a8..0x4d1700, preserving zh_CN/en .mo localization for "伽玛"/"原始".
  3. Deeper Log HEVC chroma quantization precision in libmmfmodules.so + enc_m4.bin (Entry 7):
     S-Log2/3 h_CB_QP_Offset/h_CR_QP_Offset -6 -> -9 (Qstep <= 1.00 across 4K 120M clips),
     paired with enc_m4.bin rc_min_qp 6 -> 10 so QP_Y + (-9) >= 1 (zero chroma QP underflow);
     Original & HLG HEVC params stay 100% stock.
"""
import argparse
import hashlib
import json
import mmap
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _resolve_asset(name: str) -> Path:
    """Resolve assembly/script assets from build/ or sibling feature directories."""
    for candidate in (
        ROOT / name,
        ROOT.parent / "log" / name,
        ROOT.parent / "pixel-mapping" / name,
        ROOT.parent / "video-auto-iso" / name,
        ROOT.parent / "video-bitrate" / name,
    ):
        if candidate.exists():
            return candidate
    return ROOT / name
BASE_REL = "r45"
BASE_PKG = "nx1-unified-r45-07d21a30.bin"
BASE_PKG_SHA = "87277985ddacd9b73b99353dd850daf95883dd96997b74883b1af9668b923c8f"
BASE_RTOS_SHA = "07d21a309068223b6db30f7c0887eb27cab02f8621f33fbc52e5b42ba7a42fcd"
R29_ROOTFS_SHA = "3b3b4f96aaaba77846babfc1c9d7e353cc7df80584138e10cfebf82e7ecbe868"
APP_SHA = "71da193b98efc5219b5c5a5dc09f31ddac12beb46841c70756e821e92b86e29c"
R45_LIB_SHA = "fc81ce81d8f3dc3a729ec55a8a863d06406ff623ae2729dc417e01b204cce19f"
R45_CORE_SHA = "053bd14ff01dced8742eb59c5a48f007410aae68d9f239ad0ae5625ac01d26f5"
R45_UTIL_SHA = "db48005097dd4dbb182991951f4f8237d1eafda4aa50565de0deceadaf09e68b"
R45_MODS_SHA = "80a88e62ffe384586d6b0f9401705524e9838fdb380102f9d2a1d19d24303cfa"
R45_M4_SHA = "b8b9e575bcf5afa604d305175f0744d0aff25de54f83fc8e449ae6f1a9be3ea1"
R45_LOCALE_SHA = "4aae25842aaea1cab0f99e2071b3f8968c2abc166320da42dc51d8b5da0ae451"
UNIFIED = "nx1-unified-r6-142-20261119"

OOC_MAIN_VA, OOC_MAIN_LIMIT = 0x8000aef4, 0x8000b100
OOC_SNAP_VA, OOC_SNAP_LIMIT = 0x8000e6f4, 0x8000e710
AE_AF2_BYPASS_VA, AE_AF2_BYPASS_LIMIT = 0x8000e710, 0x8000e748
OOC_SVTV_VA, OOC_SVTV_LIMIT = 0x8000d598, 0x8000d614
OOC_HELPER_VA, OOC_HELPER_LIMIT = 0x80011508, 0x80011600
OOC_BIAS_VA, OOC_BIAS_LIMIT = 0x8000a3ac, 0x8000a400
OOC_BIAS2_VA, OOC_BIAS2_LIMIT = 0x8000dfa4, 0x8000dfe8
DAMP_FIX_VA, DAMP_FIX_LIMIT = 0x8000e56c, 0x8000e5c4
AE_AV_VA, AE_AV_LIMIT = 0x8000e748, 0x8000e778
AE_HYST_VA, AE_HYST_LIMIT = 0x8000e77c, 0x8000e7b4
AE_AF_BYPASS_VA, AE_AF_BYPASS_LIMIT = 0x8000e7b8, 0x8000e7e8
AE_SLEW1_VA, AE_SLEW1_LIMIT = 0x8000e4c8, 0x8000e4f8
AE_SLEW2_VA, AE_SLEW2_LIMIT = 0x8000d2d0, 0x8000d300
AE_SLEW3_VA, AE_SLEW3_LIMIT = 0x8000c278, 0x8000c2a8

# R51 Safety-Gate-4 verified dead inter-function padding caves (ZERO fall-through / ZERO table overlaps)
WB1_REST_VA, WB1_REST_LIMIT = 0x8000da60, 0x8000da8c
WB1_SCALE_VA, WB1_SCALE_LIMIT = 0x8000cfd8, 0x8000d000
WB1_SYNC1_VA, WB1_SYNC1_LIMIT = 0x8000d958, 0x8000d978
WB1_SYNC2_VA, WB1_SYNC2_LIMIT = 0x8000e38c, 0x8000e3ac
WB1_HOOK1_VA, WB1_HOOK1_LIMIT = 0x8000cee4, 0x8000cf00
WB1_HOOK2_VA, WB1_HOOK2_LIMIT = 0x8000e370, 0x8000e388
WB1_HOOK3_VA, WB1_HOOK3_LIMIT = 0x8000dc04, 0x8000dc18
WB1_HOOK4_VA, WB1_HOOK4_LIMIT = 0x8000dc68, 0x8000dc78
WB1_HOOK4B_VA, WB1_HOOK4B_LIMIT = 0x8000de08, 0x8000de18
WB1_UB3_VA, WB1_UB3_LIMIT = 0x8000d888, 0x8000d89c
WB1_GATE1_VA, WB1_GATE1_LIMIT = 0x8000e620, 0x8000e630

# R53 Safety-Gate-4 verified dead inter-function padding caves (inside existing SAFE_CAVE_RANGES)
AWB_C1_VA, AWB_C1_LIMIT = 0x8000d588, 0x8000d598
AWB_C2_VA, AWB_C2_LIMIT = 0x8000c334, 0x8000c344
AWB_C3_VA, AWB_C3_LIMIT = 0x8000e664, 0x8000e670
AWB_C4_VA, AWB_C4_LIMIT = 0x8000dc3c, 0x8000dc48
AWB_C5_VA, AWB_C5_LIMIT = 0x8000d9a0, 0x8000d9ac
AWB_C6_VA, AWB_C6_LIMIT = 0x8000d92c, 0x8000d938
AWB_C7_VA, AWB_C7_LIMIT = 0x8000c8f4, 0x8000c900
AWB_C8_VA, AWB_C8_LIMIT = 0x8000e5f4, 0x8000e5fc
AWB_C9_VA, AWB_C9_LIMIT = 0x8000e5d8, 0x8000e5e0
AWB_C10_VA, AWB_C10_LIMIT = 0x8000b7c4, 0x8000b7cc

# R67: Exact Original-ISO-calibrated NR for S-Log2/3 across ISO 800..25600:
#   1) Hardware CNR: exact S-Log nominal ISO + 1 stop (Sv_nom + 16)
#   2) PP_BNR L & blend: exact sensor physical ISO (Sv_phys = Sv_nom - 48) -> (2, 6) <=12800, (4, 6) >12800
#      PP_BNR C: exact sensor physical ISO + 1 stop (Sv_phys + 16) -> 2 across 800..25600
#   3) NANR luma sigma & 3D temporal NR: exact stock Original at S-Log nominal ISO (Sv_nom, zero floor boost)
CNR_HOOK_CALL_OFF = 0x39890c
CNR_HOOK_CALL_STOCK = bytes.fromhex("f7ccf1eb")  # bl 0x8000bcf0
CNR_WEAK_VA, CNR_WEAK_LIMIT = 0x8000bcf0, 0x8000bd78
CNR_HOOK_PROLOGUE_R45 = bytes.fromhex("285091e5700055e3")

# 1) Hardware CNR: raise early-exit ceiling 191->224 & set S-Log2/3 r5 = Sv_nom + 16 (+1 stop)
CNR_R67_SITES = (
    (0x0bcfc, struct.pack("<I", 0xe35500bf), struct.pack("<I", 0xe35500e0), "CNR_MAX_SV_224"),
    (0x0bd30, struct.pack("<2I", 0xeb0dfa2a, 0xe3500004), struct.pack("<2I", 0xe2855010, 0xe8bd801f), "CNR_SLOG_PLUS1STOP"),
)

# 2) PP_BNR: L & blend @ physical ISO, C @ physical ISO + 1 stop (stock 0x8038ef8c: <=144 -> (2,2,6), >144 -> (4,2,6))
PP_BNR_LOW_TBL_OFF = 0x0e4b0
PP_BNR_LOW_TBL_R45 = bytes([
    3, 15, 2, 8, 6, 5, 4, 3,    # S-Log2 (4K & FHD): L 3->18, C 2->10, blend 6..3
    4, 14, 3, 7, 5, 4, 3, 2,    # 4K S-Log3:         L 4->18, C 3->10, blend 5..2
    6, 20, 4, 12, 5, 4, 2, 1,   # FHD S-Log3:        L 6->26, C 4->16, blend 5..1
])
PP_BNR_LOW_TBL_R67 = bytes([
    2, 0, 2, 0, 6, 6, 6, 6,     # S-Log2 (ISO 800..6400, phys 100..800):    L=2, C=2, blend=6
    2, 0, 2, 0, 6, 6, 6, 6,     # 4K S-Log3 (ISO 800..6400, phys 100..800): L=2, C=2, blend=6
    2, 0, 2, 0, 6, 6, 6, 6,     # FHD S-Log3 (ISO 800..6400, phys 100..800): L=2, C=2, blend=6
])
PP_BNR_HIGH_SITES_R67 = (
    (0x0cc94, struct.pack("<I", 0x3a000002), struct.pack("<I", 0x9a000002), "BNR_SV176_LOG_ENTER"),
    (0x0cccc, struct.pack("<I", 0x8afffede), struct.pack("<I", 0x2afffede), "BNR_SV176_TO_HIGH"),
    # 0x8000c858..0x8000c870 (6 insns): Sv<=192 (phys<=1600) -> (2,2,6); Sv>192 (phys>1600) -> (4,2,6)
    (
        0x0c858,
        struct.pack("<6I", 0xe3520000, 0x0a000004, 0xe28c0004, 0xe1a001a0, 0xe2803010, 0xe280001a),
        struct.pack("<6I", 0xe35500c0, 0x93a00002, 0x83a00004, 0xe3a03002, 0xe3a02006, 0xea00011a),
        "BNR_HIGH_PHYS_ISO",
    ),
)

# 3) NANR: exact stock Original at S-Log nominal ISO (bypass S-Log2/3 sigma floor & Sv boost)
NANR_R67_SITES = (
    (0x0bbd8, struct.pack("<I", 0xeb0dfa80), struct.pack("<I", 0xea000013), "NANR_SLOG_NO_FLOOR"),
    (0x0bcb8, struct.pack("<I", 0xeb0dfa48), struct.pack("<I", 0xea00000a), "NANR_SLOG_NO_SV_BOOST"),
)

# 4) R68 Part 1: HLG (r2 == 1) NR == 100% stock Original at nominal ISO across ALL 6 hardware NR blocks
#    (PP_BNR x7, CIpcNanrD5 x3, CIpcCfaiD5/YNR, CIpcCnrD5, CIpcWnrD5, CIpcBNRD5/AMCD).
HLG_NR_R68_SITES = (
    (0x0b9cc, struct.pack("<I", 0x03a03004), struct.pack("<I", 0xe1a00000), "PP_BNR_HLG_C"),
    (0x0b9e0, struct.pack("<3I", 0xe3520000, 0x03a00006, 0x0a000007),
              struct.pack("<3I", 0xe3520003, 0x13a00006, 0x1a000007), "PP_BNR_HLG_BLEND1"),
    (0x0ba20, struct.pack("<3I", 0xe3520000, 0x03a00006, 0x0a000005),
              struct.pack("<3I", 0xe3520003, 0x13a00006, 0x1a000005), "PP_BNR_HLG_BLEND2"),
    (0x0ba6c, struct.pack("<I", 0x03a00004), struct.pack("<I", 0x03a00006), "PP_BNR_HLG_BLEND3"),
    (0x0bad0, struct.pack("<2I", 0xe3520000, 0x0a000008),
              struct.pack("<2I", 0xe3520003, 0x1a000008), "PP_BNR_HLG_L"),
    (0x0bb20, struct.pack("<I", 0x03a01004), struct.pack("<I", 0x03a01003), "PP_BNR_HLG_PATHA"),
    (0x0bb48, struct.pack("<I", 0x03a00004), struct.pack("<I", 0x03a00005), "PP_BNR_HLG_PATHB"),
    (0x0bbc0, struct.pack("<I", 0xe3520000), struct.pack("<I", 0xea000019), "NANR_HLG_SLOG_NO_FLOOR"),
    (0x0bc90, struct.pack("<I", 0xe3520000), struct.pack("<I", 0xea000014), "CFAI_YNR_HLG_SLOG_NO_BOOST"),
    (0x0bd18, struct.pack("<2I", 0xe3520000, 0x0a000014),
              struct.pack("<2I", 0xe3520003, 0x1a000014), "CNR_HLG_STOCK"),
    (0x0be24, struct.pack("<2I", 0xe3520000, 0x0a000001),
              struct.pack("<2I", 0xe3520003, 0x1a000001), "WNR_HLG_STOCK"),
    (0x0bec4, struct.pack("<2I", 0xe3520000, 0x0a000017),
              struct.pack("<2I", 0xe3520003, 0x1a000017), "AMCD_HLG_STOCK"),
    (0x0bf4c, struct.pack("<2I", 0xe3520000, 0x0a00001f),
              struct.pack("<2I", 0xe3520003, 0x1a00001f), "NANR_POST12_HLG_STOCK"),
    (0x0bffc, struct.pack("<2I", 0xe3520000, 0x0a000018),
              struct.pack("<2I", 0xe3520003, 0x1a000018), "NANR_POST3_HLG_STOCK"),
)

# 4b) R78: Align HLG (r2 == 1) Lens Shading / Vignetting Correction (CLscD5) with S-Log2/3 (r2 == 3):
#     R45 hooks @ 0x8000c080 (CLscD5::update_table 0x803ab370) & 0x8000c0a0 (CLscD5::SetParam 0x803aa2d8)
#     only checked `cmp r2, #3` (S-Log2/3), leaving HLG with full PP_LSC corner gain (which also amplified
#     the R53 PP_OOC +64..+80 ADU pedestal into a bright glowing edge/corner ring in HLG).
#     Changing both to `cmp r2, #0; movne r0, #0; strne r0, [sp, #16]` bypasses LSC identically in
#     S-Log2, S-Log3, and HLG while keeping Original (r2 == 0) & Still (r2 == 0) 100% stock.
HLG_LSC_R78_SITES = (
    (0x0c088, struct.pack("<3I", 0xe3520003, 0x03a00000, 0x058d0010),
              struct.pack("<3I", 0xe3520000, 0x13a00000, 0x158d0010), "LSC_UPDATE_TABLE_HLG_BYPASS"),
    (0x0c0a8, struct.pack("<3I", 0xe3520003, 0x03a00000, 0x058d0010),
              struct.pack("<3I", 0xe3520000, 0x13a00000, 0x158d0010), "LSC_SETPARAM_HLG_BYPASS"),
)

# 5) R68 Part 2 (RTOS): Reclaimed dead NR slots inside SAFE_CAVE_RANGES for CIpcEeD5 Log Sharpness & MCB 0x116b
R68_EE_VA, R68_EE_LIMIT = 0x8000bbc4, 0x8000bc24
R68_MCB1_VA, R68_MCB1_LIMIT = 0x8000bc94, 0x8000bce8
R68_MCB2_VA, R68_MCB2_LIMIT = 0x8000bd38, 0x8000bd70

SAFE_CAVE_RANGES = ((0x8000a3ac, 0x80011000), (0x80011504, 0x80011600))

RELEASE = "r78"
IS_MOVIE_ACTIVE_OFF = 0xdfe8
IS_MOVIE_ACTIVE_STOCK = bytes.fromhex("1e502de9")  # push {r1, r2, r3, r4, ip, lr}
MOVIE_P_SV_OFF = 0x2e4dd0
MOVIE_P_MAXAV_OFF = 0x2e4df4
MOVIE_P_MAXAV_STOCK = bytes.fromhex("061ca0e3")  # mov r1, #0x600 (keep stock f/8.0)
MOVIE_P_SLEW_OFF = 0x2e50c8
MOVIE_P_AV_CALLS = (
    (0x2e504c, bytes.fromhex("bda5f4eb")),
    (0x2e5068, bytes.fromhex("b6a5f4eb")),
)
AF_HOOK_OFF = 0x2dfcb8
AF2_HOOK_OFF = 0x2df878
DAMP_HOOK_OFF = 0x2c1f68
WB1_HOOK_OFF = 0x174458
WB1_HOOK_STOCK = bytes.fromhex("91010cea")  # b 0x80474aa4 (d5_ipc_set_subtop_wb1)
# R53 CAwbSysDataImpl liveview PP_AEAWB OB-compensation hook sites
AWB_PATCH_SUB_OFF = 0x37bbb0
AWB_PATCH_SUB_STOCK = bytes.fromhex("08d04de2")    # sub sp, sp, #8
AWB_PATCH_SUB_NEW   = bytes.fromhex("18d04de2")    # sub sp, sp, #24 (16 B ob_4ch[4] + 8 B)
AWB_PATCH_CALL_OFF  = 0x37bbc8
AWB_PATCH_CALL_STOCK = bytes.fromhex("0020a0e3")   # mov r2, #0
AWB_PATCH_ADD_OFF   = 0x37bbe8
AWB_PATCH_ADD_STOCK = bytes.fromhex("08d08de2")    # add sp, sp, #8
AWB_PATCH_ADD_NEW   = bytes.fromhex("18d08de2")    # add sp, sp, #24
AWB_SINGLEWIN_OFF   = 0x37bc30
AWB_SINGLEWIN_STOCK = bytes.fromhex("1080bde8")    # pop {r4, pc}
AWB_HISTWIN_OFF     = 0x37bc7c
AWB_HISTWIN_STOCK   = bytes.fromhex("1080bde8")    # pop {r4, pc}
SL2_MATRIX_OFF = 0xe234
SL2_MATRIX_R29 = struct.pack("<9h", 145, 88, 23, 20, 204, 32, 6, 28, 222)


def _wsl_path(p: Path) -> str:
    return subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "wslpath", "-u", str(p)],
        text=True,
    ).strip()


def _branch_insn(from_off: int, target_va: int) -> bytes:
    disp = ((target_va - (0x80000000 + from_off + 8)) >> 2) & 0x00ffffff
    return struct.pack("<I", 0xea000000 | disp)


def _bl_insn(from_off: int, target_va: int) -> bytes:
    disp = ((target_va - (0x80000000 + from_off + 8)) >> 2) & 0x00ffffff
    return struct.pack("<I", 0xeb000000 | disp)


def _is_uncond_arm_terminator(w: int) -> bool:
    if ((w >> 28) & 0xf) != 0xe:
        return False
    return (
        ((w & 0xff000000) == 0xea000000)   # unconditional b
        or (w == 0xe12fff1e)               # bx lr
        or ((w & 0xffff8000) == 0xe8bd8000)  # pop {..., pc}
        or (w == 0xe49df004)               # ldr pc, [sp], #4
    )


def _verify_safety_gate_4_base_rtos_caves(base_rtos: bytes, new_caves: list[tuple[str, int, int]]) -> None:
    """Safety Gate 4: prove every new cave is genuinely unreachable dead padding in base_rtos.

    Checks:
      1) Preceding non-zero word is an unconditional control-flow terminator (or a short literal pool
         immediately following one within 24 B) — NEVER a conditional branch (fall-through NOPs) or data table.
      2) ZERO b/bl branch targets in base_rtos land inside [va..lim).
      3) ZERO PC-relative ldr/adr targets in base_rtos land inside [va..lim).
      4) ZERO static 32-bit word references in base_rtos point inside [va..lim).
    """
    base = 0x80000000
    words = struct.unpack_from(f"<{len(base_rtos) // 4}I", base_rtos, 0)
    b_targets: dict[int, int] = {}
    pc_targets: dict[int, int] = {}
    lit_refs: dict[int, int] = {}
    for idx, w in enumerate(words):
        pc = base + idx * 4
        if 0x8000a000 <= w < 0x80011600:
            lit_refs.setdefault(w, pc)
        op = (w >> 24) & 0xf
        if op in (0x0a, 0x0b):
            imm = w & 0x00ffffff
            if imm & 0x00800000:
                imm -= 0x01000000
            dest = (pc + 8 + (imm << 2)) & 0xffffffff
            if 0x8000a000 <= dest < 0x80011600:
                b_targets.setdefault(dest, pc)
        if (w & 0x0e1f0000) == 0x041f0000:
            imm12 = w & 0xfff
            tgt = (pc + 8 + imm12) if ((w >> 23) & 1) else (pc + 8 - imm12)
            if 0x8000a000 <= tgt < 0x80011600:
                pc_targets.setdefault(tgt, pc)
        if (w & 0x0e0f0000) == 0x020f0000 and ((w >> 21) & 0xf) in (2, 4):
            rot = ((w >> 8) & 0xf) * 2
            val = w & 0xff
            imm = ((val >> rot) | (val << (32 - rot))) & 0xffffffff if rot else val
            tgt = (pc + 8 + imm) if (((w >> 21) & 0xf) == 4) else (pc + 8 - imm)
            if 0x8000a000 <= tgt < 0x80011600:
                pc_targets.setdefault(tgt, pc)

    for sec, va, lim in new_caves:
        prev = va - 4
        while prev >= base and words[(prev - base) // 4] == 0:
            prev -= 4
        term_ok = any(
            _is_uncond_arm_terminator(words[(prev - back - base) // 4])
            for back in range(0, 24, 4)
            if prev - back >= base
        )
        if not term_ok:
            raise ValueError(
                f"CRITICAL (Safety Gate 4): {sec} ({va:#x}..{lim:#x}) has NO unconditional terminator "
                f"before cave (prev@0x{prev:08x}=0x{words[(prev - base) // 4]:08x}) — possible NOP fall-through or data table!"
            )
        for addr in range(va, lim, 4):
            if addr in b_targets:
                raise ValueError(f"CRITICAL (Safety Gate 4): {sec} hit by b/bl from {b_targets[addr]:#x} -> {addr:#x}")
            if addr in pc_targets:
                raise ValueError(f"CRITICAL (Safety Gate 4): {sec} hit by PC-rel ldr/adr from {pc_targets[addr]:#x} -> {addr:#x}")
            if addr in lit_refs:
                raise ValueError(f"CRITICAL (Safety Gate 4): {sec} hit by base static ref from {lit_refs[addr]:#x} -> {addr:#x}")


def assemble_ooc_r30() -> dict[str, bytes]:
    with tempfile.TemporaryDirectory(dir=ROOT) as td:
        work = Path(td)
        src = _wsl_path(_resolve_asset("ooc_r30.S"))
        obj = _wsl_path(work / "ooc_r30.o")
        elf = _wsl_path(work / "ooc_r30.elf")
        wsl = ["wsl", "-d", "Ubuntu-24.04", "--exec"]
        subprocess.run(wsl + ["arm-linux-gnueabihf-as", "-march=armv7-a", "-o", obj, src], check=True)
        secs = {
            ".ooc_main": (OOC_MAIN_VA, OOC_MAIN_LIMIT),
            ".ooc_snap": (OOC_SNAP_VA, OOC_SNAP_LIMIT),
            ".ae_af2_bypass": (AE_AF2_BYPASS_VA, AE_AF2_BYPASS_LIMIT),
            ".ooc_svtv": (OOC_SVTV_VA, OOC_SVTV_LIMIT),
            ".ooc_helper": (OOC_HELPER_VA, OOC_HELPER_LIMIT),
            ".ooc_bias": (OOC_BIAS_VA, OOC_BIAS_LIMIT),
            ".ooc_bias2": (OOC_BIAS2_VA, OOC_BIAS2_LIMIT),
            ".damp_fix": (DAMP_FIX_VA, DAMP_FIX_LIMIT),
            ".ae_av": (AE_AV_VA, AE_AV_LIMIT),
            ".ae_hyst": (AE_HYST_VA, AE_HYST_LIMIT),
            ".ae_af_bypass": (AE_AF_BYPASS_VA, AE_AF_BYPASS_LIMIT),
            ".ae_slew1": (AE_SLEW1_VA, AE_SLEW1_LIMIT),
            ".ae_slew2": (AE_SLEW2_VA, AE_SLEW2_LIMIT),
            ".ae_slew3": (AE_SLEW3_VA, AE_SLEW3_LIMIT),
            ".wb1_rest": (WB1_REST_VA, WB1_REST_LIMIT),
            ".wb1_scale": (WB1_SCALE_VA, WB1_SCALE_LIMIT),
            ".wb1_sync1": (WB1_SYNC1_VA, WB1_SYNC1_LIMIT),
            ".wb1_sync2": (WB1_SYNC2_VA, WB1_SYNC2_LIMIT),
            ".wb1_hook1": (WB1_HOOK1_VA, WB1_HOOK1_LIMIT),
            ".wb1_hook2": (WB1_HOOK2_VA, WB1_HOOK2_LIMIT),
            ".wb1_hook3": (WB1_HOOK3_VA, WB1_HOOK3_LIMIT),
            ".wb1_hook4": (WB1_HOOK4_VA, WB1_HOOK4_LIMIT),
            ".wb1_hook4b": (WB1_HOOK4B_VA, WB1_HOOK4B_LIMIT),
            ".wb1_ub3": (WB1_UB3_VA, WB1_UB3_LIMIT),
            ".wb1_gate1": (WB1_GATE1_VA, WB1_GATE1_LIMIT),
            ".awb_c1": (AWB_C1_VA, AWB_C1_LIMIT),
            ".awb_c2": (AWB_C2_VA, AWB_C2_LIMIT),
            ".awb_c3": (AWB_C3_VA, AWB_C3_LIMIT),
            ".awb_c4": (AWB_C4_VA, AWB_C4_LIMIT),
            ".awb_c5": (AWB_C5_VA, AWB_C5_LIMIT),
            ".awb_c6": (AWB_C6_VA, AWB_C6_LIMIT),
            ".awb_c7": (AWB_C7_VA, AWB_C7_LIMIT),
            ".awb_c8": (AWB_C8_VA, AWB_C8_LIMIT),
            ".awb_c9": (AWB_C9_VA, AWB_C9_LIMIT),
            ".awb_c10": (AWB_C10_VA, AWB_C10_LIMIT),
        }
        subprocess.run(
            wsl + [
                "arm-linux-gnueabihf-ld",
                "-e", "ooc_r30_entry",
                *[f"--section-start={sec}={va:#x}" for sec, (va, _) in secs.items()],
                obj, "-o", elf,
            ],
            check=True,
        )
        # Extract exact symbol VAs for entry hooks (awb_patch_ob4, awb_singlewin_hook, awb_histwin_hook)
        nm_out = subprocess.check_output(wsl + ["arm-linux-gnueabihf-nm", "-n", elf], text=True)
        syms: dict[str, int] = {}
        for line in nm_out.splitlines():
            parts = line.split()
            if len(parts) == 3:
                syms[parts[2]] = int(parts[0], 16)
        bins = {}
        for sec, (va, lim) in secs.items():
            dst = work / (sec[1:] + ".bin")
            subprocess.run(
                wsl + ["arm-linux-gnueabihf-objcopy", "-O", "binary", "-j", sec, elf, _wsl_path(dst)],
                check=True,
            )
            code = dst.read_bytes()
            if not code or len(code) % 4 or va + len(code) > lim:
                raise ValueError(f"{sec} size {len(code)} exceeds cave {lim - va}")
            bins[sec] = code
    return bins, syms


def _arm_branch_va(from_va: int, target_va: int, *, link: bool = False, cond: int = 0xe) -> bytes:
    disp = ((target_va - (from_va + 8)) >> 2) & 0x00ffffff
    op = 0x0b000000 if link else 0x0a000000
    return struct.pack("<I", (cond << 28) | op | disp)


def _assemble_sections(
    src_path: Path,
    secs: dict[str, tuple[int, int]],
    entry: str,
    defsyms: tuple[str, ...] = (),
) -> tuple[dict[str, bytes], dict[str, int]]:
    with tempfile.TemporaryDirectory(dir=ROOT) as td:
        work = Path(td)
        src = _wsl_path(src_path)
        obj = _wsl_path(work / "mod.o")
        elf = _wsl_path(work / "mod.elf")
        wsl = ["wsl", "-d", "Ubuntu-24.04", "--exec"]
        subprocess.run(wsl + ["arm-linux-gnueabihf-as", "-march=armv7-a", "-o", obj, src], check=True)
        subprocess.run(
            wsl + [
                "arm-linux-gnueabihf-ld",
                "-e", entry,
                *[f"--defsym={d}" for d in defsyms],
                *[f"--section-start={sec}={va:#x}" for sec, (va, _) in secs.items()],
                obj, "-o", elf,
            ],
            check=True,
        )
        nm_out = subprocess.check_output(wsl + ["arm-linux-gnueabihf-nm", "-n", elf], text=True)
        syms: dict[str, int] = {}
        for line in nm_out.splitlines():
            parts = line.split()
            if len(parts) == 3:
                syms[parts[2]] = int(parts[0], 16)
        bins: dict[str, bytes] = {}
        for sec, (va, lim) in secs.items():
            dst = work / (sec.lstrip(".") + ".bin")
            subprocess.run(
                wsl + ["arm-linux-gnueabihf-objcopy", "-O", "binary", "-j", sec, elf, _wsl_path(dst)],
                check=True,
            )
            code = dst.read_bytes()
            if not code or va + len(code) > lim:
                raise ValueError(f"{src_path.name} {sec} size {len(code)} exceeds limit {lim - va}")
            bins[sec] = code
    return bins, syms


def assemble_r68_rtos() -> tuple[dict[str, bytes], dict[str, int]]:
    return _assemble_sections(
        _resolve_asset("r68_rtos_ee_mcb.S"),
        {
            ".r68_ee": (R68_EE_VA, R68_EE_LIMIT),
            ".r68_mcb1": (R68_MCB1_VA, R68_MCB1_LIMIT),
            ".r68_mcb2": (R68_MCB2_VA, R68_MCB2_LIMIT),
        },
        entry="r68_ee_log_sharp",
    )


def build_rtos(base_rtos: bytes, stock_rtos: bytes) -> tuple[bytes, dict]:
    if hashlib.sha256(base_rtos).hexdigest() != BASE_RTOS_SHA:
        raise ValueError("Expected sealed R45 unified-rtos.bin")
    out = bytearray(base_rtos)

    if out[SL2_MATRIX_OFF:SL2_MATRIX_OFF + 18] != SL2_MATRIX_R29:
        raise ValueError("Unexpected S-Log2 gamut matrix at 0xe234")
    if out[0xc194:0xc198] != bytes.fromhex("56fbffea"):
        raise ValueError("Unexpected 0x8000c194 detour instruction")

    bins, syms = assemble_ooc_r30()
    # (sec, va, lim, must_be_zero_in_base, must_be_zero_in_stock)
    layout = [
        (".ooc_main", OOC_MAIN_VA, OOC_MAIN_LIMIT, False, False),
        (".ooc_snap", OOC_SNAP_VA, OOC_SNAP_LIMIT, False, False),
        (".ae_af2_bypass", AE_AF2_BYPASS_VA, AE_AF2_BYPASS_LIMIT, False, False),
        (".ooc_svtv", OOC_SVTV_VA, OOC_SVTV_LIMIT, False, True),
        (".ooc_helper", OOC_HELPER_VA, OOC_HELPER_LIMIT, False, True),
        (".ooc_bias", OOC_BIAS_VA, OOC_BIAS_LIMIT, False, True),
        (".ooc_bias2", OOC_BIAS2_VA, OOC_BIAS2_LIMIT, False, True),
        (".damp_fix", DAMP_FIX_VA, DAMP_FIX_LIMIT, False, True),
        (".ae_av", AE_AV_VA, AE_AV_LIMIT, False, False),
        (".ae_hyst", AE_HYST_VA, AE_HYST_LIMIT, False, True),
        (".ae_af_bypass", AE_AF_BYPASS_VA, AE_AF_BYPASS_LIMIT, False, True),
        (".ae_slew1", AE_SLEW1_VA, AE_SLEW1_LIMIT, False, True),
        (".ae_slew2", AE_SLEW2_VA, AE_SLEW2_LIMIT, False, True),
        (".ae_slew3", AE_SLEW3_VA, AE_SLEW3_LIMIT, False, True),
        (".wb1_rest", WB1_REST_VA, WB1_REST_LIMIT, True, True),
        (".wb1_scale", WB1_SCALE_VA, WB1_SCALE_LIMIT, True, True),
        (".wb1_sync1", WB1_SYNC1_VA, WB1_SYNC1_LIMIT, True, True),
        (".wb1_sync2", WB1_SYNC2_VA, WB1_SYNC2_LIMIT, True, True),
        (".wb1_hook1", WB1_HOOK1_VA, WB1_HOOK1_LIMIT, True, True),
        (".wb1_hook2", WB1_HOOK2_VA, WB1_HOOK2_LIMIT, True, True),
        (".wb1_hook3", WB1_HOOK3_VA, WB1_HOOK3_LIMIT, True, True),
        (".wb1_hook4", WB1_HOOK4_VA, WB1_HOOK4_LIMIT, True, True),
        (".wb1_hook4b", WB1_HOOK4B_VA, WB1_HOOK4B_LIMIT, True, True),
        (".wb1_ub3", WB1_UB3_VA, WB1_UB3_LIMIT, True, True),
        (".wb1_gate1", WB1_GATE1_VA, WB1_GATE1_LIMIT, True, True),
        (".awb_c1", AWB_C1_VA, AWB_C1_LIMIT, True, True),
        (".awb_c2", AWB_C2_VA, AWB_C2_LIMIT, True, True),
        (".awb_c3", AWB_C3_VA, AWB_C3_LIMIT, True, True),
        (".awb_c4", AWB_C4_VA, AWB_C4_LIMIT, True, True),
        (".awb_c5", AWB_C5_VA, AWB_C5_LIMIT, True, True),
        (".awb_c6", AWB_C6_VA, AWB_C6_LIMIT, True, True),
        (".awb_c7", AWB_C7_VA, AWB_C7_LIMIT, True, True),
        (".awb_c8", AWB_C8_VA, AWB_C8_LIMIT, True, True),
        (".awb_c9", AWB_C9_VA, AWB_C9_LIMIT, True, True),
        (".awb_c10", AWB_C10_VA, AWB_C10_LIMIT, True, True),
    ]

    if out[CNR_HOOK_CALL_OFF:CNR_HOOK_CALL_OFF + 4] != CNR_HOOK_CALL_STOCK:
        raise ValueError(f"Unexpected CNR hook call at {0x80000000 + CNR_HOOK_CALL_OFF:#x}")
    if out[CNR_WEAK_VA - 0x80000000:CNR_WEAK_VA - 0x80000000 + 8] != CNR_HOOK_PROLOGUE_R45:
        raise ValueError("Unexpected R45 CNR hook prologue at 0x8000bcf0")

    # Safety Gate 1a: Cave whitelist
    for sec, va, lim, _, _ in layout:
        if not any(lo <= va and lim <= hi for lo, hi in SAFE_CAVE_RANGES):
            raise ValueError(f"CRITICAL: {sec} ({va:#x}..{lim:#x}) outside safe cave whitelist")

    # Safety Gate 2: Full-binary static neighborhood reference scan against stock RTOS
    stock_words = struct.unpack_from(f"<{len(stock_rtos) // 4}I", stock_rtos, 0)
    for sec, va, lim, _, must_be_zero_stock in layout:
        if not must_be_zero_stock:
            continue
        allow = {(0x80011000, 0x80011600)} if lim == 0x80011600 else set()
        for idx, w in enumerate(stock_words):
            if va - 16 <= w < lim + 16 and (0x80000000 + idx * 4, w) not in allow:
                raise ValueError(
                    f"CRITICAL: Static stock reference to {sec} neighborhood {va - 16:#x}..{lim + 16:#x} "
                    f"at {0x80000000 + idx * 4:#x} -> {w:#x}"
                )

    # Safety Gate 3: _sbrk boot heap & printf BSS literal guard across all placed code/data
    sbrk_lo, sbrk_hi = struct.unpack_from("<2I", stock_rtos, 0x11da4)
    if (sbrk_lo, sbrk_hi) != (0x81dc2f40, 0x81dc6f40):
        raise ValueError(f"Unexpected _sbrk heap bounds at 0x80011da4: {sbrk_lo:#x}..{sbrk_hi:#x}")
    for sec, _, _, _, _ in layout:
        for w in struct.unpack_from(f"<{len(bins[sec]) // 4}I", bins[sec], 0):
            if sbrk_lo <= w < sbrk_hi or 0x813c905c <= w < 0x813c90c0:
                raise ValueError(f"CRITICAL: {sec} references forbidden _sbrk/printf address {w:#x}")

    # Safety Gate 4: Strict base-RTOS control-flow terminator + branch/PC-rel/ref audit for all new caves
    _verify_safety_gate_4_base_rtos_caves(
        base_rtos,
        [(sec, va, lim) for sec, va, lim, must_zero_base, _ in layout if must_zero_base],
    )

    meta = {"sl2_matrix_q8": list(struct.unpack("<9h", SL2_MATRIX_R29))}
    for sec, va, lim, must_be_zero_base, must_be_zero_stock in layout:
        code = bins[sec]
        off, cap = va - 0x80000000, lim - va
        if must_be_zero_base and out[off:off + cap] != bytes(cap):
            raise ValueError(f"Expected all-zero base cave at {va:#x}..{lim:#x}")
        if must_be_zero_stock and stock_rtos[off:off + cap] != bytes(cap):
            raise ValueError(f"Expected all-zero stock cave at {va:#x}..{lim:#x}")
        out[off:off + cap] = code + bytes(cap - len(code))
        meta[f"{sec[1:]}_bytes"] = len(code)
        meta[f"{sec[1:]}_cap"] = cap

    if out[0xc194:0xc198] != bytes.fromhex("56fbffea"):
        raise ValueError("0x8000c194 detour instruction corrupted")

    # Verify all R45 Movie P AE & PP_DAMP hook sites are intact
    if out[MOVIE_P_MAXAV_OFF:MOVIE_P_MAXAV_OFF + 4] != MOVIE_P_MAXAV_STOCK:
        raise ValueError(f"Unexpected Movie P max Av at {0x80000000 + MOVIE_P_MAXAV_OFF:#x}")
    for off, target, label in (
        (AF_HOOK_OFF, AE_AF_BYPASS_VA, "AF_HOOK"),
        (AF2_HOOK_OFF, AE_AF2_BYPASS_VA, "AF2_HOOK"),
        (MOVIE_P_SV_OFF, AE_HYST_VA, "MOVIE_P_SV"),
        (MOVIE_P_SLEW_OFF, AE_SLEW1_VA, "MOVIE_P_SLEW"),
        (DAMP_HOOK_OFF, DAMP_FIX_VA, "DAMP_HOOK"),
    ):
        if out[off:off + 4] != _branch_insn(off, target):
            raise ValueError(f"Unexpected {label} branch at {0x80000000 + off:#x}")
    for off, hooked in MOVIE_P_AV_CALLS:
        if out[off:off + 4] != hooked:
            raise ValueError(f"Unexpected Movie P Av call at {0x80000000 + off:#x}")

    # Patch R51 IPC WB1 hook: 0x80174458 (b 0x80474aa4) -> b wb1_offset_hook (0x8000cee4)
    if out[WB1_HOOK_OFF:WB1_HOOK_OFF + 4] != WB1_HOOK_STOCK:
        raise ValueError(f"Unexpected instruction at {0x80000000 + WB1_HOOK_OFF:#x}")
    out[WB1_HOOK_OFF:WB1_HOOK_OFF + 4] = _branch_insn(WB1_HOOK_OFF, WB1_HOOK1_VA)

    # Patch R53 CAwbSysDataImpl PP_AEAWB OB-compensation hooks (GetAwbPatch / SingleWindow / Histgram)
    for off, stock_b, new_b, label in (
        (AWB_PATCH_SUB_OFF, AWB_PATCH_SUB_STOCK, AWB_PATCH_SUB_NEW, "AWB_PATCH_SUB"),
        (AWB_PATCH_CALL_OFF, AWB_PATCH_CALL_STOCK, _bl_insn(AWB_PATCH_CALL_OFF, syms["awb_patch_ob4"]), "AWB_PATCH_CALL"),
        (AWB_PATCH_ADD_OFF, AWB_PATCH_ADD_STOCK, AWB_PATCH_ADD_NEW, "AWB_PATCH_ADD"),
        (AWB_SINGLEWIN_OFF, AWB_SINGLEWIN_STOCK, _branch_insn(AWB_SINGLEWIN_OFF, syms["awb_singlewin_hook"]), "AWB_SINGLEWIN"),
        (AWB_HISTWIN_OFF, AWB_HISTWIN_STOCK, _branch_insn(AWB_HISTWIN_OFF, syms["awb_histwin_hook"]), "AWB_HISTWIN"),
    ):
        if out[off:off + 4] != stock_b:
            raise ValueError(f"Unexpected {label} instruction at {0x80000000 + off:#x}")
        out[off:off + 4] = new_b

    # Patch R67: exact Original-ISO-calibrated NR (CNR=nom+1EV, PP_BNR L/blend=phys & C=phys+1EV, NANR=nom stock)
    for off, pre, new, label in (
        *CNR_R67_SITES,
        (PP_BNR_LOW_TBL_OFF, PP_BNR_LOW_TBL_R45, PP_BNR_LOW_TBL_R67, "PP_BNR_LOW_TBL"),
        *PP_BNR_HIGH_SITES_R67,
        *NANR_R67_SITES,
        *HLG_NR_R68_SITES,
        *HLG_LSC_R78_SITES,
    ):
        if bytes(out[off:off + len(pre)]) != pre:
            raise ValueError(f"Unexpected R45 {label} at {0x80000000 + off:#x}")
        out[off:off + len(new)] = new

    # Patch R68 Part 2 (RTOS): CIpcEeD5 Log Sharpness (-7..+7) + MCB 0x116b sharp_idx unpack
    r68_bins, r68_syms = assemble_r68_rtos()
    for sec, va, lim in (
        (".r68_ee", R68_EE_VA, R68_EE_LIMIT),
        (".r68_mcb1", R68_MCB1_VA, R68_MCB1_LIMIT),
        (".r68_mcb2", R68_MCB2_VA, R68_MCB2_LIMIT),
    ):
        if not any(lo <= va and lim <= hi for lo, hi in SAFE_CAVE_RANGES):
            raise ValueError(f"CRITICAL: {sec} outside SAFE_CAVE_RANGES")
        code = r68_bins[sec]
        for w in struct.unpack_from(f"<{len(code) // 4}I", code, 0):
            if sbrk_lo <= w < sbrk_hi or 0x813c905c <= w < 0x813c90c0:
                raise ValueError(f"CRITICAL: {sec} references forbidden _sbrk/printf address {w:#x}")
        off, cap = va - 0x80000000, lim - va
        out[off:off + cap] = code + bytes(cap - len(code))
        meta[f"{sec[1:]}_bytes"] = len(code)
        meta[f"{sec[1:]}_cap"] = cap

    for off, pre, new, label in (
        (0x0b898, struct.pack("<I", 0xe3520000), _branch_insn(0x0b898, r68_syms["r68_ee_log_sharp"]), "R68_EE_HOOK"),
        (0x0d338, struct.pack("<I", 0xe20330ff), _bl_insn(0x0d338, r68_syms["r68_mcb_6b_entry_tail"]), "R68_MCB_ENTRY"),
        (0x0d380, struct.pack("<I", 0xe20c50ff), struct.pack("<I", 0xe20c500f), "R68_48B24_TONE_MASK"),
        (0x0d38c, struct.pack("<I", 0xe7e3445c), _branch_insn(0x0d38c, r68_syms["r68_gate_48b24_sharp"]), "R68_48B24_SHARP"),
        (0x0d3fc, struct.pack("<I", 0xe5c12000), _branch_insn(0x0d3fc, r68_syms["r68_gate_ipc_sharp"]), "R68_IPC_SHARP"),
        (0x0d448, struct.pack("<I", 0x020770ff), struct.pack("<I", 0x0207700f), "R68_PW_TONE_MASK"),
    ):
        if bytes(out[off:off + 4]) != pre:
            raise ValueError(f"Unexpected R45 {label} at {0x80000000 + off:#x}")
        out[off:off + 4] = new

    # Patch R66 Photo->Movie white-flash guard at 0x8000dfe8 (is_movie_active -> movie_active_sm_guard)
    if out[IS_MOVIE_ACTIVE_OFF:IS_MOVIE_ACTIVE_OFF + 4] != IS_MOVIE_ACTIVE_STOCK:
        raise ValueError(f"Unexpected is_movie_active prologue at {0x80000000 + IS_MOVIE_ACTIVE_OFF:#x}")
    out[IS_MOVIE_ACTIVE_OFF:IS_MOVIE_ACTIVE_OFF + 4] = _branch_insn(
        IS_MOVIE_ACTIVE_OFF, syms["movie_active_sm_guard"]
    )

    # Patch R71: Cleanly remove development diagnostic probes (PPN1, CAFH, CAF3, AFN 128 KiB ring prepare)
    # while keeping 100% of functional R29 AF, OOC, WB1, AWB, AE, NR, HLG stock NR, and R68 Sharpness intact.
    r71_probe_restores = (
        (0x38F0FC, bytes.fromhex("11f7f1eb"), bytes.fromhex("beaaffeb"), "PPN1_unhook"),
        (0x00F0F8, bytes.fromhex("7cf0ffea"), bytes.fromhex("0060a0e1"), "CAFH_unhook"),
        (0x00DE24, bytes.fromhex("cefaffeb"), bytes.fromhex("860100eb"), "CAF3_reader1"),
        (0x00DE44, bytes.fromhex("bdfaffeb"), bytes.fromhex("ab0100eb"), "CAF3_reader2"),
        (0x00ED34, bytes.fromhex("010aa0e3"), bytes.fromhex("2000a0e3"), "CAF3_alloc_32"),
        (0x00ED64, bytes.fromhex("012aa0e3"), bytes.fromhex("d020a0e3"), "CAF3_clear_208"),
        (0x00ED68, bytes.fromhex("e4f6ffeb"), bytes.fromhex("f42a13eb"), "CAF3_memset"),
        (0x3581D4, bytes.fromhex("13d2f2ea"), bytes.fromhex("100014e5"), "CAF3_eval1"),
        (0x358384, bytes.fromhex("b0d1f2ea"), bytes.fromhex("3bd0f2ea"), "CAF3_eval2_r4_af"),
        (0x358478, bytes.fromhex("26d1f2eb"), bytes.fromhex("f0ffffeb"), "CAF3_eval3"),
        (0x3584D8, bytes.fromhex("0ed1f2eb"), bytes.fromhex("d8ffffeb"), "CAF3_eval4"),
        (0x3586C8, bytes.fromhex("92d0f2eb"), bytes.fromhex("5cffffeb"), "CAF3_eval5"),
        (0x00EE3C, bytes.fromhex("2f0100ea"), bytes.fromhex("08f028e1"), "AFN_prepare_unhook"),
    )
    for off, pre, new, label in r71_probe_restores:
        if bytes(out[off:off + 4]) != pre:
            raise ValueError(f"Unexpected R71 probe preimage for {label} at {0x80000000 + off:#x}: {bytes(out[off:off+4]).hex()}")
        out[off:off + 4] = new

    meta["probes_removed"] = ["PPN1", "CAFH", "CAF3", "AFN_PREPARE"]
    meta["black_level_mode"] = "r53_wide_ooc_floor_plus_exact_top_ob_1adu_ipc_wb1_plus_pp_aeawb_ob_comp"
    meta["cnr_mode"] = "r68_slog_nom_plus_1stop_hlg_100pct_stock"
    meta["low_iso_nr_mode"] = "r68_slog_phys_iso_hlg_100pct_stock_all_6_nr_modules"
    meta["lsc_mode"] = "r78_slog_and_hlg_lsc_bypass_original_still_stock"
    meta["log_sharpness_mode"] = "r68_sony_detail_m7_to_p7_0p00x_to_1p80x_mcb_116b_bits7_4"
    meta["movie_active_sm_guard"] = f"{0x80000000 + IS_MOVIE_ACTIVE_OFF:#x} -> {syms['movie_active_sm_guard']:#x}"
    meta["wb1_offset_hook"] = f"{0x80000000 + WB1_HOOK_OFF:#x} -> {WB1_HOOK1_VA:#x}"
    meta["awb_patch_hook"] = f"{0x80000000 + AWB_PATCH_CALL_OFF:#x} -> {syms['awb_patch_ob4']:#x}"
    meta["awb_singlewin_hook"] = f"{0x80000000 + AWB_SINGLEWIN_OFF:#x} -> {syms['awb_singlewin_hook']:#x}"
    meta["awb_histwin_hook"] = f"{0x80000000 + AWB_HISTWIN_OFF:#x} -> {syms['awb_histwin_hook']:#x}"
    meta["movie_p_ae_mode"] = "r66_log_iso_first_floor_av_hyst_0x40_stock_f8_af_bypass_slew_0x40_cold_entry_snap"
    meta["ae_hyst_hook"] = f"{0x80000000 + MOVIE_P_SV_OFF:#x} -> {AE_HYST_VA:#x}"
    meta["af_bypass_hook"] = f"{0x80000000 + AF_HOOK_OFF:#x} -> {AE_AF_BYPASS_VA:#x}"
    meta["af2_bypass_hook"] = f"{0x80000000 + AF2_HOOK_OFF:#x} -> {AE_AF2_BYPASS_VA:#x}"
    meta["ae_slew_hook"] = f"{0x80000000 + MOVIE_P_SLEW_OFF:#x} -> {AE_SLEW1_VA:#x}"
    meta["ae_av_hooks"] = [f"{0x80000000 + off:#x} -> {AE_AV_VA:#x}" for off, _ in MOVIE_P_AV_CALLS]
    meta["damp_fix_hook"] = f"{0x80000000 + DAMP_HOOK_OFF:#x} -> {DAMP_FIX_VA:#x}"

    # Safety Gate 1b: Full T-Kernel RomInfo + SYSCONF + DEVCONF (0x80011000..0x80011503) guard
    if out[0x11000:0x11504] != stock_rtos[0x11000:0x11504] or out[0x11010:0x11080] != bytes(0x70):
        raise ValueError("CRITICAL: T-Kernel RomInfo/SYSCONF/DEVCONF (0x80011000..0x80011503) was modified!")
    meta["safety_gates"] = [
        "cave_whitelist_and_rominfo_sysconf_devconf",
        "static_neighborhood_ref_scan",
        "sbrk_and_printf_bss_literal_guard",
        "base_rtos_control_flow_terminator_and_ref_audit",
    ]

    return bytes(out), meta


def _refresh_gnu_build_id(elf_bytes: bytearray, desc_offset: int) -> str:
    hdr_off = desc_offset - 16
    if elf_bytes[hdr_off:desc_offset] != b"\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00":
        raise ValueError(f"Missing GNU build-id header at {hdr_off:#x}")
    elf_bytes[desc_offset:desc_offset + 20] = bytes(20)
    digest = hashlib.sha1(elf_bytes).digest()
    elf_bytes[desc_offset:desc_offset + 20] = digest
    return digest.hex()


def build_libuser_spec_r68(orig: bytes) -> tuple[bytes, dict]:
    """Extend R45 libuser-spec.so with keys 0x22b (Log Sharpness 0..14 def 0) and 0x22c (Log Settings = 0)."""
    if hashlib.sha256(orig).hexdigest() != R45_LIB_SHA:
        raise ValueError(f"Unexpected R45 libuser-spec.so SHA-256: {hashlib.sha256(orig).hexdigest()}")
    cave_va = 0x401D0
    bins, syms = _assemble_sections(
        _resolve_asset("r68_userspec.S"),
        {".text": (cave_va, cave_va + 0x200)},
        entry="point_menu_r68",
        defsyms=("bss_22b_sym=0x3ccb4", "bss_22c_sym=0x3ccbc"),
    )
    code = bins[".text"]
    new_ph4_sz = 0x1D0 + len(code)
    out = bytearray(orig)
    out.extend(code)

    sites = (
        (0x0088, struct.pack("<I", 0x43D0), struct.pack("<I", 0x43E0), "PH[2] RW memsz +0x10 for 0x22b/0x22c"),
        (0x00C4, struct.pack("<II", 0x1D0, 0x1D0), struct.pack("<II", new_ph4_sz, new_ph4_sz), "PH[4] RX cave extend"),
        (0x38008, bytes.fromhex("4200001a"), _arm_branch_va(0x40008, syms["point_menu_r68"], cond=0x1), "Point_Menu -> r68"),
        (0x38088, bytes.fromhex("3300001a"), _arm_branch_va(0x40088, syms["set_value_r68"], cond=0x1), "Set_Value -> r68"),
        (0x0C9E0, bytes.fromhex("eacd00ea"), _arm_branch_va(0x0C9E0, syms["default_r68"]), "Default_Value -> r68"),
    )
    for off, pre, new, desc in sites:
        if bytes(out[off:off + len(pre)]) != pre:
            raise ValueError(f"libuser-spec.so preimage mismatch at {off:#x} ({desc}): {bytes(out[off:off+len(pre)]).hex()}")
        out[off:off + len(new)] = new

    build_id = _refresh_gnu_build_id(out, 0x104)
    res = bytes(out)
    return res, {
        "source_sha256": R45_LIB_SHA,
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "cave_range": [hex(cave_va), hex(cave_va + len(code))],
    }


def build_di_camera_app_r68(orig: bytes) -> tuple[bytes, dict]:
    """R68 di-camera-app: Log Settings expand submenu (Log + Sharpness -7..+7), complete greying, 8B persistence, MCB sync."""
    if hashlib.sha256(orig).hexdigest() != APP_SHA:
        raise ValueError(f"Unexpected R45 di-camera-app SHA-256: {hashlib.sha256(orig).hexdigest()}")

    sec_specs = {
        ".app_rows": (0x4D1500, 0x4D1558),
        ".app_slider": (0x4D1558, 0x4D15D8),
        ".app_ctor": (0x4D1600, 0x4D16A8),
        ".app_gamut": (0x4D16A8, 0x4D1700),
        ".app_mcb": (0x4D1A04, 0x4D1B00),
        ".app_load": (0x4D1B18, 0x4D1C00),
        ".app_save": (0x4D1C20, 0x4D1D00),
        ".app_d1_expand": (0x4D1D08, 0x4D1D20),
        ".app_pw": (0x4D1D9C, 0x4D1DC0),
        ".app_title22b": (0x4D1E24, 0x4D1E34),
        ".app_sub": (0x4D1E84, 0x4D1F00),
        ".app_tail": (0x4D1FE8, 0x4D2000),
        ".app_ticks_inplace": (0x3ABB5C, 0x3ABBA8),
        ".app_bubble_inplace": (0x3ADF34, 0x3ADF7C),
    }
    must_zero_in_r45 = {".app_gamut", ".app_d1_expand", ".app_pw", ".app_title22b", ".app_sub", ".app_tail"}
    inplace_preimages = {
        ".app_ticks_inplace": (0x3ABB5C, struct.pack("<2I", 0xE30004B4, 0xE308157C)),
        ".app_bubble_inplace": (0x3ADF34, struct.pack("<2I", 0xE5933014, 0xE353000F)),
    }
    bins, syms = _assemble_sections(_resolve_asset("r68_app_cave.S"), sec_specs, entry="movie_menu_18_ctor")

    out = bytearray(orig)
    sec_meta = {}
    for sec, (va, lim) in sec_specs.items():
        off, cap = va - 0x8000, lim - va
        if sec in must_zero_in_r45 and orig[off:off + cap] != bytes(cap):
            raise ValueError(f"di-camera-app slice {sec} ({va:#x}..{lim:#x}) is not zero in R45")
        if sec in inplace_preimages:
            pva, pbytes = inplace_preimages[sec]
            if orig[pva - 0x8000:pva - 0x8000 + len(pbytes)] != pbytes:
                raise ValueError(f"di-camera-app inplace preimage mismatch for {sec} @ {pva:#x}")
        code = bins[sec]
        out[off:off + cap] = code + bytes(cap - len(code))
        sec_meta[sec[1:]] = {"va": hex(va), "bytes": len(code), "cap": cap}

    # Bump .bss by +0x280 (0x65c100 -> 0x65c380) for log_sub_rows[2], sharp_choices[15], mask_22b
    sites = [
        (0x0000C8, struct.pack("<I", 0x00182100), struct.pack("<I", 0x00182380), "PH[4] RW memsz +0x280"),
        (0x5253C8, struct.pack("<I", 0x00127288), struct.pack("<I", 0x00127508), ".bss sh_size +0x280"),
        *((eo, struct.pack("<I", 0x0065C100), struct.pack("<I", 0x0065C380), f"_end @ {eo:#x}")
          for eo in (0x1E390, 0x31640, 0x34600, 0x4D9F0)),
        # Dispatch slots for 0x22b (Log Sharpness) and 0x22c (Log Settings expand parent)
        (0x2C8870, struct.pack("<I", 0x002D3080), struct.pack("<I", syms["get_22b_cap"]), "GetCap 0x22b"),
        (0x2C8874, struct.pack("<I", 0x002D3080), struct.pack("<I", syms["get_22c_cap"]), "GetCap 0x22c"),
        (0x2CB6E0, struct.pack("<I", 0x002D40E8), struct.pack("<I", syms["pure_22b_cap"]), "PureCap 0x22b"),
        (0x2CB6E4, struct.pack("<I", 0x002D40E8), struct.pack("<I", syms["pure_22c_cap"]), "PureCap 0x22c"),
        (0x2CC68C, struct.pack("<I", 0x002D5038), struct.pack("<I", syms["set_22b_cap"]), "SetCap 0x22b"),
        (0x2CD600, struct.pack("<I", 0x002D5704), struct.pack("<I", syms["default_22b_cap"]), "DefaultCap 0x22b"),
        (0x2CD604, struct.pack("<I", 0x002D5704), struct.pack("<I", syms["default_22c_cap"]), "DefaultCap 0x22c"),
        (0x2D1340, struct.pack("<I", 0x002D9C78), struct.pack("<I", 0x002D9B08), "ChangedAttr 0x22b"),
        # Update hook branches to relocated R68 symbols + Picture Wizard (0xda) + Depth-1/2 & native slider hooks
        (0x4D1818 - 0x8000, bytes.fromhex("9f0000ea"), _arm_branch_va(0x4D1818, syms["mm_set_userspec_22a_check"]), "0x20bbdc -> r68"),
        (0x4D1870 - 0x8000, bytes.fromhex("7f0000eb"), _arm_branch_va(0x4D1870, syms["pack_22a_into_r1"], link=True), "0x4d1820 -> pack r68"),
        (0x4D1C08 - 0x8000, bytes.fromhex("0400001a"), _arm_branch_va(0x4D1C08, syms["save_and_commit_22a"], cond=0x1), "UI_Set_Value -> r68"),
        (0x4D1E40 - 0x8000, bytes.fromhex("1affffea"), _arm_branch_va(0x4D1E40, syms["db_get_22a_check"]), "DB getter -> r68"),
        (0x20014C - 0x8000, bytes.fromhex("71460beb"), _arm_branch_va(0x20014C, syms["power_on_load_22a"], link=True), "Power-On -> r68"),
        (0x2D0C60 - 0x8000, bytes.fromhex("4153fdeb"), _arm_branch_va(0x2D0C60, syms["pw_da_gamma_or_log"], link=True), "PW 0xda Log greyout"),
        (0x310A0C - 0x8000, struct.pack("<I", 0xE3A00047), _arm_branch_va(0x310A0C, syms["r68_prep_mbl_slider"], link=True), "MBL 0x208 slot71 restore"),
        (0x310DCC - 0x8000, struct.pack("<I", 0xE3A01029), _arm_branch_va(0x310DCC, syms["r68_d1_expand_hook"]), "Depth-1 0x22c -> Depth-2"),
        (0x347F54 - 0x8000, struct.pack("<I", 0xEBFF03E2), _arm_branch_va(0x347F54, syms["r68_d2_click_hook"]), "Depth-2 0x22b -> Slider 0x16"),
        (0x3ACDD0 - 0x8000, struct.pack("<I", 0x1A000160), _arm_branch_va(0x3ACDD0, syms["r68_title_22b"], cond=0x1), "Slider title 0x22b suppress"),
    ]
    for off, pre, new, desc in sites:
        if bytes(out[off:off + len(pre)]) != pre:
            raise ValueError(f"di-camera-app preimage mismatch at {off:#x} ({desc}): {bytes(out[off:off+len(pre)]).hex()}")
        out[off:off + len(new)] = new

    build_id = _refresh_gnu_build_id(out, 0x178)
    res = bytes(out)
    return res, {
        "source_sha256": APP_SHA,
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "sections": sec_meta,
    }


def build_di_camera_app_r71(orig: bytes) -> tuple[bytes, dict]:
    """R71 di-camera-app (on top of R68):
      - Extends RX PT_LOAD[0] by +0x8000 at file offset 0x4ca000 (loader-verified 32 KiB RX cave VA 0x4d2000..0x4da000,
        shifting PT_LOAD[1] RW & PT_DYNAMIC file offsets +0x8000 while keeping ALL existing VAs 100% identical).
      - Extends .bss 0x65c380 -> 0x65d400 (+0x1080 B) for relocated Custom (6) + Setup (1) menu arrays & PM state.
      - Inserts 'Release w/o Lens' (0x9d0 -> APP PREF 0 +0x3071) directly ABOVE 'E-Shutter' (0x133) in all 6 Custom tables.
      - Inserts 'Pixel Mapping' (0x63 -> Confirm 0x7c -> Busy 0xbd -> /usr/bin/nx1-pixel-map.sh -> Done 0xbe / Fail 0xbf)
        directly AFTER 'Sensor Cleaning' (0x17) in Setup menu (28 -> 29 rows, all 26 parent slots).
    """
    r68_app, r68_meta = build_di_camera_app_r68(orig)

    INSERT_OFF = 0x4CA000
    DELTA = 0x8000
    CAVE_VA, CAVE_LIM = 0x4D2000, 0x4DA000

    e_phoff, e_shoff = struct.unpack_from("<II", r68_app, 28)
    e_phentsize, e_phnum, e_shentsize, e_shnum = struct.unpack_from("<HHHH", r68_app, 42)
    if (e_phoff, e_phentsize, e_phnum) != (52, 32, 8):
        raise ValueError(f"Unexpected di-camera-app ELF PHDR layout: {(e_phoff, e_phentsize, e_phnum)}")

    bins, syms = _assemble_sections(
        _resolve_asset("r71_app_cave.S"),
        {".r71_cave": (CAVE_VA, CAVE_LIM)},
        entry="r71_post_ctor",
    )
    cave_code = bins[".r71_cave"]

    out = bytearray(r68_app[:INSERT_OFF]) + bytearray(DELTA) + bytearray(r68_app[INSERT_OFF:])
    out[INSERT_OFF:INSERT_OFF + len(cave_code)] = cave_code

    # Update e_shoff
    struct.pack_into("<I", out, 32, e_shoff + DELTA)
    # Update Program Headers: extend PT_LOAD[0] (RX), shift RW & DYNAMIC file offsets, extend RW memsz -> 0x183400
    for i in range(e_phnum):
        po = e_phoff + i * e_phentsize
        p_type, p_offset, p_vaddr, _paddr, p_filesz, p_memsz, _flags, _align = struct.unpack_from("<8I", out, po)
        if p_type == 1 and p_offset == 0 and p_vaddr == 0x8000:
            if (p_filesz, p_memsz) != (INSERT_OFF, INSERT_OFF):
                raise ValueError(f"Unexpected RX PT_LOAD size: {p_filesz:#x}/{p_memsz:#x}")
            struct.pack_into("<II", out, po + 16, p_filesz + DELTA, p_memsz + DELTA)
        elif p_offset >= INSERT_OFF:
            struct.pack_into("<I", out, po + 4, p_offset + DELTA)
            if p_type == 1 and p_vaddr == 0x4DA000:
                if p_memsz != 0x00182380:
                    raise ValueError(f"Unexpected R68 RW PT_LOAD memsz: {p_memsz:#x}")
                struct.pack_into("<I", out, po + 20, 0x00184200)
    # Update Section Headers (now at e_shoff + DELTA)
    new_shoff = e_shoff + DELTA
    for i in range(e_shnum):
        so = new_shoff + i * e_shentsize
        sh_offset = struct.unpack_from("<I", out, so + 16)[0]
        if sh_offset >= INSERT_OFF:
            struct.pack_into("<I", out, so + 16, sh_offset + DELTA)

    # Verify all 15 LCD/EVF Custom + 15 HDMI Custom + 26 LCD/EVF Setup + 26 HDMI Setup slots (82 total)
    expected_custom_slots = (
        # LCD / EVF Custom (CAPPGUIMenuView)
        (0x513C28, 14, 0x5D78D8), (0x513CB8, 14, 0x5D78D8), (0x513B98, 14, 0x5D7AD0),
        (0x513B08,  9, 0x5D7CC8), (0x513D48, 10, 0x5D7E0C), (0x5140A8, 10, 0x5D7E0C),
        (0x514138, 10, 0x5D7E0C), (0x5141C8, 10, 0x5D7E0C), (0x5142E8, 10, 0x5D7E0C),
        (0x514408, 10, 0x5D7E0C), (0x514498, 10, 0x5D7E0C), (0x514528, 10, 0x5D7E0C),
        (0x514258, 10, 0x5D7F74), (0x514378, 10, 0x5D80DC), (0x5145B8, 10, 0x5D80DC),
        # HDMI Custom (CAPPGUIHdmiMenuView)
        (0x5205D0, 14, 0x602554), (0x520660, 14, 0x602554), (0x520540, 14, 0x60274C),
        (0x5204B0,  9, 0x602944), (0x51FE80, 10, 0x602A88), (0x51FFA0, 10, 0x602A88),
        (0x520030, 10, 0x602A88), (0x5200C0, 10, 0x602A88), (0x5201E0, 10, 0x602A88),
        (0x520300, 10, 0x602A88), (0x520390, 10, 0x602A88), (0x520420, 10, 0x602A88),
        (0x520270, 10, 0x602BF0), (0x51FF10, 10, 0x602D58), (0x520150, 10, 0x602D58),
    )
    for va, exp_cnt, exp_ptr in expected_custom_slots:
        got = struct.unpack_from("<II", out, va - 0x8000)
        if got != (exp_cnt, exp_ptr):
            raise ValueError(f"Custom slot preimage mismatch at {va:#x}: {got} != {(exp_cnt, exp_ptr)}")
    lcd_setup_slot_vas = (
        0x513B2C, 0x513BBC, 0x513C4C, 0x513CDC, 0x513D6C, 0x513DB4, 0x513DFC, 0x513E44,
        0x513E8C, 0x513ED4, 0x513F1C, 0x513F64, 0x513FAC, 0x513FF4, 0x51403C, 0x5140CC,
        0x51415C, 0x5141EC, 0x51427C, 0x51430C, 0x51439C, 0x51442C, 0x5144BC, 0x51454C,
        0x5145DC, 0x51466C,
    )
    for va in lcd_setup_slot_vas:
        got = struct.unpack_from("<II", out, va - 0x8000)
        if got != (28, 0x5D8388):
            raise ValueError(f"LCD Setup slot preimage mismatch at {va:#x}: {got} != (28, 0x5d8388)")
    hdmi_setup_slot_vas = (
        0x51FAFC, 0x51FB44, 0x51FB8C, 0x51FBD4, 0x51FC1C, 0x51FC64, 0x51FCAC, 0x51FCF4,
        0x51FD3C, 0x51FD84, 0x51FE14, 0x51FEA4, 0x51FF34, 0x51FFC4, 0x520054, 0x5200E4,
        0x520174, 0x520204, 0x520294, 0x520324, 0x5203B4, 0x520444, 0x5204D4, 0x520564,
        0x5205F4, 0x520684,
    )
    for va in hdmi_setup_slot_vas:
        got = struct.unpack_from("<II", out, va - 0x8000)
        if got != (28, 0x603004):
            raise ValueError(f"HDMI Setup slot preimage mismatch at {va:#x}: {got} != (28, 0x603004)")

    # Patch .bss sh_size, _end literals, and all 14 RX hooks (all RX VAs < 0x4ca000 => off = VA - 0x8000)
    sites = [
        (0x5253C8 + DELTA, struct.pack("<I", 0x00127508), struct.pack("<I", 0x00129388), ".bss sh_size +0x1e80"),
        *((eo, struct.pack("<I", 0x0065C380), struct.pack("<I", 0x0065E200), f"_end @ {eo:#x}")
          for eo in (0x1E390, 0x31640, 0x34600, 0x4D9F0)),
        (0x39B6F0 - 0x8000, struct.pack("<I", 0xE12FFF1E), _arm_branch_va(0x39B6F0, syms["r71_post_ctor"]), "menu ctor tail -> r71_post_ctor"),
        (0x225C34 - 0x8000, struct.pack("<I", 0xE92D4008), _arm_branch_va(0x225C34, syms["r71_get_default_enable"]), "UI_Get_Default_Enable_Flag -> r71"),
        (0x225B54 - 0x8000, struct.pack("<I", 0xE92D4008), _arm_branch_va(0x225B54, syms["r71_get_enable"]), "UI_Get_Enable_Flag -> r71"),
        (0x31060C - 0x8000, struct.pack("<I", 0xE30031A3), _arm_branch_va(0x31060C, syms["r71_setup_ok_hook"]), "Depth1 handle_navi_ok -> r71"),
        (0x310DCC - 0x8000, struct.pack("<I", 0xEA0703CD), _arm_branch_va(0x310DCC, syms["r75_d1_expand_hook"]), "Depth1 expand -> r75 (0x22c & 0x320)"),
        (0x347F54 - 0x8000, struct.pack("<I", 0xEA06257F), _arm_branch_va(0x347F54, syms["r75_d2_click_hook"]), "Depth2 click -> r75 (0x321/0x322 + R68)"),
        (0x36891C - 0x8000, struct.pack("<I", 0xEBF9E16A), _arm_branch_va(0x36891C, syms["r71_gui_set_sys_hook"], link=True), "GUI_Set_System_Value -> r71"),
        (0x154AC8 - 0x8000, struct.pack("<I", 0x8A000034), _arm_branch_va(0x154AC8, syms["r73_is_common_confirm"]), "Is_Common_Confirm_Window -> r73"),
        (0x2C952C - 0x8000, struct.pack("<I", 0xEBFFF45C), _arm_branch_va(0x2C952C, syms["r73_confirm_5ee_hook"], link=True), "UI_Gui_Event_Manager 0x5ee -> r73"),
        (0x2E43F8 - 0x8000, struct.pack("<I", 0xE3550009), _arm_branch_va(0x2E43F8, syms["r73_common_confirm_resp"]), "UI_Manage_Common_Menu_Info_By_GUI -> r73"),
        (0x22C89C - 0x8000, struct.pack("<I", 0xEA0001C8), _arm_branch_va(0x22C89C, syms["r71_get_confirm_str"]), "get_confirm_str default -> r71"),
        (0x330188 - 0x8000, struct.pack("<I", 0xEA00025D), _arm_branch_va(0x330188, syms["r71_confirm_title"]), "Confirm _get_title_string -> r71"),
        (0x330BA4 - 0x8000, struct.pack("<I", 0xEA000137), _arm_branch_va(0x330BA4, syms["r71_confirm_buttons"]), "Confirm _get_button_info -> r71"),
        (0x3310B8 - 0x8000, struct.pack("<I", 0xEA00007A), _arm_branch_va(0x3310B8, syms["r71_confirm_style"]), "Confirm _get_style -> r71"),
        (0x331340 - 0x8000, struct.pack("<I", 0xEA00007A), _arm_branch_va(0x331340, syms["r71_confirm_style_hdmi"]), "Confirm _get_style_hdmi -> r71"),
        (0x33160C - 0x8000, struct.pack("<I", 0xEA00046C), _arm_branch_va(0x33160C, syms["r71_confirm_content"]), "Confirm _get_content_text -> r71"),
        (0x22BDA4 - 0x8000, struct.pack("<I", 0xEA000294), _arm_branch_va(0x22BDA4, syms["r71_get_msg_str"]), "get_gui_message_str default -> r71"),
        (0x3731C8 - 0x8000, struct.pack("<I", 0xEA0003CB), _arm_branch_va(0x3731C8, syms["r71_msg_text"]), "PopupView _get_content_text -> r71"),
        (0x37438C - 0x8000, struct.pack("<I", 0x1A00000A), _arm_branch_va(0x37438C, syms["r71_msg_busy_check"], cond=0x1), "PopupView busy spinner -> r71"),
        # R76: Movie Standby / Video ISO range (<= 0x22a) + Log min ISO floor (incl. Standby ISO Hotkey & Menu 0x2c9=1)
        (0x4D1E50 - 0x8000, struct.pack("<I", 0xE92D400E), _arm_branch_va(0x4D1E50, syms["r76_shared_video_tone"]), "shared_video_tone -> r76 (0x2c9/0x2cc aware)"),
        (0x4D1D20 - 0x8000, struct.pack("<I", 0xE1A04000), _arm_branch_va(0x4D1D20, syms["r76_iso_enable"]), "ISO enable mask -> r76 (Log floor + 0x22a cap)"),
        (0x4D1DC0 - 0x8000, struct.pack("<I", 0xE92D4001), _arm_branch_va(0x4D1DC0, syms["r76_iso_dial"]), "ISO physical dial -> r76 (Log floor + 0x22a cap)"),
        (0x4D1F00 - 0x8000, struct.pack("<I", 0xE92D4070), _arm_branch_va(0x4D1F00, syms["r76_reconcile_iso"]), "ISO reconciliation -> r76 ([Log_min..0x22a])"),
        (0x4D1A04 - 0x8000, struct.pack("<I", 0xE92D4070), _arm_branch_va(0x4D1A04, syms["r76_sync_22a_hook"]), "sync_22a_mcb -> r76 reconcile on 0x22a change"),
        (0x116B94 - 0x8000, struct.pack("<I", 0xEB039049), _arm_branch_va(0x116B94, syms["r76_standby_enter_hook"], link=True), "UI_Manage_Movie_Standby -> r76 ISO reconcile"),
        (0x1158D8 - 0x8000, struct.pack("<I", 0xEB04407C), _arm_branch_va(0x1158D8, syms["r76_standby_restart_hook"], link=True), "UI_Restart_Movie_Standby -> r76 ISO reconcile"),
    ]
    for off, pre, new, desc in sites:
        if bytes(out[off:off + len(pre)]) != pre:
            raise ValueError(f"R71 di-camera-app preimage mismatch at {off:#x} ({desc}): {bytes(out[off:off+len(pre)]).hex()}")
        out[off:off + len(new)] = new

    build_id = _refresh_gnu_build_id(out, 0x178)
    res = bytes(out)
    return res, {
        "source_sha256": APP_SHA,
        "r68_base_sha256": r68_meta["patched_sha256"],
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "rx_cave_range": [hex(CAVE_VA), hex(CAVE_LIM)],
        "rx_cave_used_bytes": len(cave_code),
        "r71_syms": {k: v for k, v in syms.items() if k.startswith(("r71_", "r73_", "r74_", "r75_", "r76_"))},
        "r68_sections": r68_meta["sections"],
    }


R68_LOCALE_ROWS = {
    "en": {
        b"Log Settings": b"Log Settings",
        b"Log": b"Log",
        b"Log Sharpness": b"Sharpness",
        b"Release w/o Lens": b"Release w/o Lens",
        b"Release w/o Lens Help": b"Allow shutter release without a lens attached.",
        b"Pixel Mapping": b"Pixel Mapping",
        b"Start Pixel Mapping": b"Start Pixel Mapping",
        b"Pixel Mapping Help": b"Remap sensor vertical noise and defect pixels.",
        b"Pixel Mapping Confirm": b"Remove lens and attach the body cap to block all light.\nSelect Yes to start Pixel Mapping (~3-6 min).\nDo not turn off the camera.",
        b"Pixel Mapping Running": b"Mapping pixels... Do not turn off the camera.",
        b"Pixel Mapping Done": b"Pixel Mapping complete.\nRestart the camera to apply.",
        b"Pixel Mapping Fail": b"Pixel Mapping failed (calibration restored).\nCheck the body cap and retry.",
        b"Restore Pixel Map": b"Restore Pixel Map",
        b"Restore Pixel Map Help": b"Restore factory calibration saved before first Pixel Mapping.",
        b"Restore Pixel Map Confirm": b"Restore factory calibration saved before first Pixel Mapping?\nCurrent mapping will be replaced.\nDo not turn off the camera.",
        b"Restore Pixel Map Running": b"Restoring factory calibration... Do not turn off the camera.",
        b"Restore Pixel Map Done": b"Factory calibration restored.\nRestart the camera to apply.",
        b"Restore Pixel Map Fail": b"Restore failed.\nNo valid factory backup was found.",
    },
    "zh_CN": {
        b"Log Settings": "Log\u8bbe\u7f6e".encode("utf-8"),
        b"Log": b"Log",
        b"Log Sharpness": "\u9510\u5ea6".encode("utf-8"),
        b"Release w/o Lens": "\u65e0\u955c\u5934\u91ca\u653e\u5feb\u95e8".encode("utf-8"),
        b"Release w/o Lens Help": "\u5141\u8bb8\u5728\u672a\u5b89\u88c5\u955c\u5934\u65f6\u91ca\u653e\u5feb\u95e8\u3002".encode("utf-8"),
        b"Pixel Mapping": "\u50cf\u7d20\u6620\u5c04".encode("utf-8"),
        b"Start Pixel Mapping": "\u5f00\u59cb\u50cf\u7d20\u6620\u5c04".encode("utf-8"),
        b"Pixel Mapping Help": "\u6821\u51c6\u4f20\u611f\u5668\u5782\u76f4\u56fa\u5b9a\u6a21\u5f0f\u566a\u58f0\u4e0e\u574f\u70b9\u3002".encode("utf-8"),
        b"Pixel Mapping Confirm": "\u8bf7\u53d6\u4e0b\u955c\u5934\u5e76\u76d6\u597d\u673a\u8eab\u76d6\uff08\u786e\u4fdd\u5b8c\u5168\u906e\u5149\uff09\u3002\n\u6309\u201c\u662f\u201d\u5f00\u59cb\u50cf\u7d20\u6620\u5c04\uff08\u7ea6\u9700 3-6 \u5206\u949f\uff09\u3002\n\u6821\u51c6\u671f\u95f4\u8bf7\u52ff\u5173\u673a\u3002".encode("utf-8"),
        b"Pixel Mapping Running": "\u6b63\u5728\u6267\u884c\u50cf\u7d20\u6620\u5c04\uff0c\u8bf7\u52ff\u5173\u673a...".encode("utf-8"),
        b"Pixel Mapping Done": "\u50cf\u7d20\u6620\u5c04\u5df2\u5b8c\u6210\u3002\n\u8bf7\u91cd\u542f\u76f8\u673a\u4f7f\u65b0\u6821\u51c6\u751f\u6548\u3002".encode("utf-8"),
        b"Pixel Mapping Fail": "\u50cf\u7d20\u6620\u5c04\u5931\u8d25\uff08\u5df2\u81ea\u52a8\u6062\u590d\u539f\u6821\u51c6\u6570\u636e\uff09\u3002\n\u8bf7\u786e\u8ba4\u673a\u8eab\u76d6\u5b8c\u5168\u906e\u5149\u540e\u91cd\u8bd5\u3002".encode("utf-8"),
        b"Restore Pixel Map": "\u6062\u590d\u539f\u5382\u6620\u5c04".encode("utf-8"),
        b"Restore Pixel Map Help": "\u6062\u590d\u9996\u6b21\u50cf\u7d20\u6620\u5c04\u524d\u4fdd\u5b58\u7684\u539f\u5382\u4f20\u611f\u5668\u6821\u51c6\u6570\u636e\u3002".encode("utf-8"),
        b"Restore Pixel Map Confirm": "\u786e\u5b9a\u6062\u590d\u9996\u6b21\u50cf\u7d20\u6620\u5c04\u524d\u7684\u539f\u5382\u6821\u51c6\u6570\u636e\u5417\uff1f\n\u5f53\u524d\u6620\u5c04\u7ed3\u679c\u5c06\u88ab\u8986\u76d6\u3002\n\u6062\u590d\u671f\u95f4\u8bf7\u52ff\u5173\u673a\u3002".encode("utf-8"),
        b"Restore Pixel Map Running": "\u6b63\u5728\u6062\u590d\u539f\u5382\u50cf\u7d20\u6620\u5c04\uff0c\u8bf7\u52ff\u5173\u673a...".encode("utf-8"),
        b"Restore Pixel Map Done": "\u5df2\u6062\u590d\u539f\u5382\u50cf\u7d20\u6620\u5c04\u3002\n\u8bf7\u91cd\u542f\u76f8\u673a\u4f7f\u539f\u5382\u6821\u51c6\u751f\u6548\u3002".encode("utf-8"),
        b"Restore Pixel Map Fail": "\u6062\u590d\u539f\u5382\u50cf\u7d20\u6620\u5c04\u5931\u8d25\u3002\n\u672a\u627e\u5230\u6709\u6548\u7684\u539f\u5382\u5907\u4efd\u6570\u636e\u3002".encode("utf-8"),
    },
}


def build_locale_squash_r68(source_root: Path, work_dir: Path, src_squash: Path | None = None) -> tuple[Path, dict]:
    """Rebuild R45 usr_share_locale.squash in WSL preserving all existing entries, metadata, and xattrs."""
    import shlex
    if sys.platform == "win32":
        raise RuntimeError("build_locale_squash_r68 must run inside WSL Ubuntu-24.04")
    rel = source_root / UNIFIED
    sys.path[:0] = [str(rel), str(source_root / "fw-142-slog-package")]
    from nx142 import locale as locmod, mo, rootfs, slp

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    if src_squash is None:
        base_pkg = rel / "build" / BASE_REL / BASE_PKG
        e7 = slp.inspect(base_pkg)["entries"][6]
        pk, raw = work_dir / "e7.lzop", work_dir / "e7.img"
        with base_pkg.open("rb") as f, pk.open("xb") as o:
            f.seek(e7["offset"])
            rem = e7["size"]
            while rem:
                c = f.read(min(rem, 1 << 20))
                o.write(c)
                rem -= len(c)
        rootfs.decode(pk, raw)
        fs = rootfs.Ext4(raw, writable=False)
        try:
            sq_bytes = fs.read("/usr/share/usr_share_locale.squash")
        finally:
            fs.close()
        if hashlib.sha256(sq_bytes).hexdigest() != R45_LOCALE_SHA:
            raise ValueError("Unexpected R45 usr_share_locale.squash SHA-256")
        src_squash = work_dir / "r45_locale.squash"
        src_squash.write_bytes(sq_bytes)

    header = src_squash.open("rb").read(96)
    if header[:4] != b"hsqs" or struct.unpack_from("<H", header, 0x14)[0] != 3:
        raise ValueError("Expected LZO SquashFS")
    created, block = struct.unpack_from("<2I", header, 8)
    if block != 131072 or struct.unpack_from("<2H", header, 0x1c) != (4, 0):
        raise ValueError("Unexpected locale SquashFS geometry")

    orig_pf = work_dir / "r45.pseudo"
    locmod._run(["unsquashfs", "-no-progress", "-pf", str(orig_pf), str(src_squash)])
    data, pseudo, entries, attrs = locmod._pseudo(orig_pf)

    catalogs = {}
    replacements = {}
    for loc, name in locmod.TARGETS.items():
        raw_mo = locmod._run(["unsquashfs", "-cat", str(src_squash), name])
        old = mo.parse(raw_mo)
        if any(k in old for k in R68_LOCALE_ROWS[loc]):
            raise ValueError(f"R68 msgid already exists in {loc}")
        rebuilt = mo.encode({**old, **R68_LOCALE_ROWS[loc]})
        new = mo.parse(rebuilt)
        dst_mo = work_dir / f"{loc}.di-camera-app.mo"
        dst_mo.write_bytes(rebuilt)
        replacements[name] = dst_mo
        catalogs[loc] = {
            "r45_entries": len(old),
            "new_entries": len(new),
            "all_old_pairs_identical": all(new[k] == v for k, v in old.items()),
            "sha256": hashlib.sha256(rebuilt).hexdigest(),
        }

    patched = []
    changed = []
    for raw_line in pseudo.splitlines():
        fields = raw_line.decode("utf-8").split()
        if fields and fields[0] in replacements and fields[1] == "R":
            raw_line = (" ".join([
                fields[0], "F", *fields[2:6], "cat", shlex.quote(str(replacements[fields[0]]))
            ])).encode()
            changed.append(fields[0])
        patched.append(raw_line)
    if sorted(changed) != sorted(locmod.TARGETS.values()):
        raise ValueError("locale replacement records missing")

    mod_pf = work_dir / "r68.pseudo"
    at = data.find(locmod.MARKER)
    with mod_pf.open("wb") as stream:
        stream.write(b"\n".join(patched) + b"\n" + locmod.MARKER)
        stream.write(data[at + len(locmod.MARKER):])

    empty = work_dir / "empty"
    empty.mkdir(exist_ok=True)
    result = work_dir / "usr_share_locale.r68.squash"
    root_time, root_mode, root_uid, root_gid = entries["/"]["metadata"]
    locmod._run([
        "mksquashfs", str(empty), str(result), "-pf", str(mod_pf), "-noappend", "-no-progress",
        "-processors", "1", "-comp", "lzo", "-b", str(block), "-mkfs-time", str(created),
        "-root-time", root_time, "-root-mode", root_mode, "-root-uid", root_uid, "-root-gid", root_gid,
    ])
    ver_pf = work_dir / "r68_ver.pseudo"
    locmod._run(["unsquashfs", "-no-progress", "-pf", str(ver_pf), str(result)])
    _, _, new_entries, new_attrs = locmod._pseudo(ver_pf)
    if set(entries) != set(new_entries) or attrs != new_attrs:
        raise ValueError("locale inode/xattr inventory changed")
    for name, old_e in entries.items():
        new_e = new_entries[name]
        if old_e["metadata"] != new_e["metadata"] or old_e["kind"] != new_e["kind"]:
            raise ValueError("locale inode metadata changed: " + name)
        if name not in replacements and old_e != new_e:
            raise ValueError("non-target locale data changed: " + name)
    for loc, name in locmod.TARGETS.items():
        if locmod._run(["unsquashfs", "-cat", str(result), name]) != replacements[name].read_bytes():
            raise ValueError("rebuilt catalog readback mismatch")

    return result, {
        "status": "PASS",
        "sha256": hashlib.sha256(result.read_bytes()).hexdigest(),
        "bytes": result.stat().st_size,
        "inode_count": len(entries),
        "preserved_other_files": True,
        "metadata_preserved": True,
        "xattrs_preserved": True,
        "catalogs": catalogs,
    }


def build_di_camera_app_r54(orig: bytes) -> tuple[bytes, dict]:
    """Patch Gamma/Tone Mode submenu labels to include color gamut while preserving .mo localization."""
    if hashlib.sha256(orig).hexdigest() != APP_SHA:
        raise ValueError(f"Unexpected R45 di-camera-app SHA-256: {hashlib.sha256(orig).hexdigest()}")
    cave_va, cave_lim = 0x4D16A8, 0x4D1700
    cave_off, cave_cap = cave_va - 0x8000, cave_lim - cave_va
    if orig[cave_off:cave_off + cave_cap] != bytes(cave_cap):
        raise ValueError(f"di-camera-app cave {cave_va:#x}..{cave_lim:#x} is not all-zero")

    labels = [
        (0x4D1548, 0x4D15C4, b"S-Log2 (S-Gamut)\x00"),
        (0x4D156C, 0x4D15CB, b"S-Log3 (S-Gamut3.Cine)\x00"),
        (0x4D1590, 0x4D15D2, b"HLG (BT.2020)\x00"),
    ]
    out = bytearray(orig)
    cursor_va = cave_va
    label_meta = {}
    for ptr_va, old_str_va, new_bytes in labels:
        ptr_off = ptr_va - 0x8000
        if struct.unpack_from("<I", out, ptr_off)[0] != old_str_va:
            raise ValueError(f"Unexpected Tone Mode string pointer at {ptr_va:#x}")
        if cursor_va + len(new_bytes) > cave_lim:
            raise ValueError("di-camera-app gamut label cave overflow")
        str_off = cursor_va - 0x8000
        out[str_off:str_off + len(new_bytes)] = new_bytes
        struct.pack_into("<I", out, ptr_off, cursor_va)
        label_meta[new_bytes[:-1].decode("ascii")] = {"ptr_va": hex(ptr_va), "str_va": hex(cursor_va)}
        cursor_va += len(new_bytes)

    build_id = _refresh_gnu_build_id(out, 0x178)
    res = bytes(out)
    return res, {
        "source_sha256": APP_SHA,
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "cave_used_bytes": cursor_va - cave_va,
        "cave_cap_bytes": cave_cap,
        "labels": label_meta,
    }


def build_libmmfmodules_r70(orig: bytes) -> tuple[bytes, dict]:
    """R70 Log & HLG HEVC luma+chroma quantization precision + DBLK +6/+6 at 100 Mbps cap:
      - Applies to S-Log2/S-Log3 (color_range=3) AND HLG (color_range=4); Original/Gamma C/DR (0..2) stay 100% stock.
      - h_DBLK_Beta_OffsetDiv2 = 6 (+12), h_DBLK_TC_OffsetDiv2 = 6 (+12): restores hardware deblocking at low QP_Y/QP_c.
      - h_CB_QP_Offset = -4, h_CR_QP_Offset = -4 (1.59x finer chroma than luma; pairs with enc_m4 rc_min_qp=4 -> QP_c >= 0).
      - slice_qp (h_Init_QP) -= 6 when >= 16 (4K 20->14 [rc_max_qp 37->31], FHD/AI 24->18 [41->35], IBP 25->19 [42->36]).
      - Keeps stock GOP intra_period and 100 Mbps Pro cap; shifts epilogue by +4B into verified SetHevcEncMode NOP tail.
    """
    if hashlib.sha256(orig).hexdigest() != R45_MODS_SHA:
        raise ValueError(f"Unexpected R45 libmmfmodules.so SHA-256: {hashlib.sha256(orig).hexdigest()}")
    off = 0x2D9A0
    old_insns = struct.pack(
        "<17I",
        0xe3530003,  # 2d9a0: cmp    r3, #3
        0x1a000009,  # 2d9a4: bne    0x2d9d0
        0xe3a01006,  # 2d9a8: mov    r1, #6
        0xe3e02005,  # 2d9ac: mvn    r2, #5
        0xe5841134,  # 2d9b0: str    r1, [r4, #0x134]
        0xe5841138,  # 2d9b4: str    r1, [r4, #0x138]
        0xe584213c,  # 2d9b8: str    r2, [r4, #0x13c]
        0xe5842140,  # 2d9bc: str    r2, [r4, #0x140]
        0xe5d43084,  # 2d9c0: ldrb   r3, [r4, #0x84]
        0xe3530010,  # 2d9c4: cmp    r3, #16
        0x22433004,  # 2d9c8: subhs  r3, r3, #4
        0x25c43084,  # 2d9cc: strbhs r3, [r4, #0x84]
        0xe584c170,  # 2d9d0: str    ip, [r4, #0x170]
        0xe5940074,  # 2d9d4: ldr    r0, [r4, #0x74]
        0xe28dd010,  # 2d9d8: add    sp, sp, #16
        0xe8bd8010,  # 2d9dc: pop    {r4, pc}
        0xe1a00000,  # 2d9e0: nop (1st of 12 trailing NOPs inside SetHevcEncMode)
    )
    new_insns = struct.pack(
        "<17I",
        0xe2433003,  # 2d9a0: sub    r3, r3, #3        (3->0, 4->1; 0..2/>=5 -> >1 unsigned)
        0xe3530001,  # 2d9a4: cmp    r3, #1            (unsigned <= 1 iff color_range in {3, 4})
        0x8a000009,  # 2d9a8: bhi    0x2d9d4           (skip for Original/Gamma C/DR)
        0xe3a01006,  # 2d9ac: mov    r1, #6            (DBLK Beta/TC = +6 -> +12)
        0xe3e02003,  # 2d9b0: mvn    r2, #3            (r2 = -4 -> 5-bit signed 0x1c)
        0xe5841134,  # 2d9b4: str    r1, [r4, #0x134]  (h_DBLK_Beta_OffsetDiv2 = 6)
        0xe5841138,  # 2d9b8: str    r1, [r4, #0x138]  (h_DBLK_TC_OffsetDiv2   = 6)
        0xe584213c,  # 2d9bc: str    r2, [r4, #0x13c]  (h_CB_QP_Offset         = -4)
        0xe5842140,  # 2d9c0: str    r2, [r4, #0x140]  (h_CR_QP_Offset         = -4)
        0xe5d43084,  # 2d9c4: ldrb   r3, [r4, #0x84]   (slice_qp / h_Init_QP)
        0xe3530010,  # 2d9c8: cmp    r3, #16
        0x22433006,  # 2d9cc: subhs  r3, r3, #6        (4K 20->14, FHD/AI 24->18, IBP 25->19)
        0x25c43084,  # 2d9d0: strbhs r3, [r4, #0x84]
        0xe584c170,  # 2d9d4: str    ip, [r4, #0x170]  (m_intraPeriod = intra_period)
        0xe5940074,  # 2d9d8: ldr    r0, [r4, #0x74]   (return enc_mode)
        0xe28dd010,  # 2d9dc: add    sp, sp, #16
        0xe8bd8010,  # 2d9e0: pop    {r4, pc}
    )
    if orig[off:off + len(old_insns)] != old_insns:
        raise ValueError(f"Preimage mismatch at libmmfmodules.so {off:#x}: {orig[off:off+len(old_insns)].hex()}")
    out = bytearray(orig)
    out[off:off + len(new_insns)] = new_insns
    build_id = _refresh_gnu_build_id(out, 0x104)
    res = bytes(out)
    return res, {
        "source_sha256": R45_MODS_SHA,
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "offset": hex(off),
        "log_hevc_mode": "log_hlg_cbm4_crm4_initqp_m6_dblk6_6",
        "color_range_targets": [3, 4],
        "cb_cr_qp_offset": [-4, -4],
        "slice_qp_delta": -6,
        "dblk_beta_tc_div2": [6, 6],
    }


def build_libmmutil_r55(orig: bytes) -> tuple[bytes, dict]:
    """Lower ALL 120 Mbps slots (4K UHD/DCI Pro, FHD 50/60p Pro, FHD 120p Pro, user_mode=1) to 100 Mbps."""
    if hashlib.sha256(orig).hexdigest() != R45_UTIL_SHA:
        raise ValueError(f"Unexpected R45 libmmutil_movie.so.0 SHA-256: {hashlib.sha256(orig).hexdigest()}")
    # 120,000,000 = 0x07270e00 -> 100,000,000 = 0x05f5e100
    sites = (
        (0x9D8, bytes.fromhex("40f60063c0f22773"), bytes.fromhex("4ef20013c0f2f553"), "pro_120m_to_100m_r3"),
        (0xA44, bytes.fromhex("40f60060c0f22770"), bytes.fromhex("4ef20010c0f2f550"), "um1_120m_to_100m_r0"),
    )
    out = bytearray(orig)
    for off, pre, new, name in sites:
        if orig[off:off + len(pre)] != pre:
            raise ValueError(f"Preimage mismatch at libmmutil_movie.so.0 {off:#x} ({name})")
        out[off:off + len(new)] = new
    build_id = _refresh_gnu_build_id(out, 0x104)
    res = bytes(out)
    return res, {
        "source_sha256": R45_UTIL_SHA,
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "sites": [hex(off) for off, _, _, _ in sites],
        "all_120m_to_bps": 100_000_000,
    }


def build_enc_m4_r69(orig: bytes) -> tuple[bytes, dict]:
    """Lower enc_m4.bin rc_min_qp 6 -> 4 (Qstep_Y = 0.992 < 1.0) paired with Log/HLG cb/cr_qp_offset = -4 (QP_c >= 0)."""
    if hashlib.sha256(orig).hexdigest() != R45_M4_SHA:
        raise ValueError(f"Unexpected R45 enc_m4.bin SHA-256: {hashlib.sha256(orig).hexdigest()}")
    off = 0x5764
    pre = bytes.fromhex("4ff00602")  # mov.w r2, #6
    new = bytes.fromhex("4ff00402")  # mov.w r2, #4
    if orig[off:off + 4] != pre:
        raise ValueError(f"Preimage mismatch at enc_m4.bin {off:#x}: {orig[off:off+4].hex()}")
    out = bytearray(orig)
    out[off:off + 4] = new
    res = bytes(out)
    return res, {
        "source_sha256": R45_M4_SHA,
        "patched_sha256": hashlib.sha256(res).hexdigest(),
        "bytes": len(res),
        "offset": hex(off),
        "rc_min_qp": 4,
    }


def stage_rootfs_in_wsl(source_root: Path, dest: Path) -> None:
    """Runs inside WSL Ubuntu-24.04 using /dev/shm to update di-camera-app, libmmfmodules.so, enc_m4.bin."""
    rel = source_root / UNIFIED
    sys.path[:0] = [str(rel), str(source_root / "fw-142-slog-package")]
    from nx142 import rootfs, slp

    base_pkg = rel / "build" / BASE_REL / BASE_PKG
    orig = slp.inspect(base_pkg)
    entry7 = orig["entries"][6]
    if (orig["sha256"], orig["entries"][5]["sha256"], entry7["sha256"]) != (
        BASE_PKG_SHA, BASE_RTOS_SHA, R29_ROOTFS_SHA
    ):
        raise ValueError("R45 baseline package/partition SHA mismatch")

    shm = Path(tempfile.mkdtemp(prefix=f"nx1-{RELEASE}-stage-", dir="/dev/shm"))
    try:
        src_lzop = shm / f"entry7_{BASE_REL}.lzop"
        raw = shm / "rootfs.img"
        with base_pkg.open("rb") as f, src_lzop.open("xb") as out:
            f.seek(entry7["offset"])
            rem = entry7["size"]
            while rem:
                chunk = f.read(min(rem, 1 << 20))
                if not chunk:
                    raise ValueError("Truncated R45 entry 7")
                out.write(chunk)
                rem -= len(chunk)
        if hashlib.sha256(src_lzop.read_bytes()).hexdigest() != R29_ROOTFS_SHA:
            raise ValueError("Extracted R45 entry 7 SHA mismatch")

        rootfs.decode(src_lzop, raw)
        baseline = rootfs.fsck(raw, shm / "baseline-e2fsck.log")
        if baseline["exit_code"] != 0:
            raise ValueError("Baseline e2fsck failed: " + baseline["output"])

        with raw.open("rb") as f:
            f.seek(1024)
            superblock = f.read(1024)

        # Rebuild R68 usr_share_locale.squash directly from extracted R45 rootfs
        fs_ro = rootfs.Ext4(raw, writable=False)
        try:
            r45_loc_bytes = fs_ro.read("/usr/share/usr_share_locale.squash")
        finally:
            fs_ro.close()
        if hashlib.sha256(r45_loc_bytes).hexdigest() != R45_LOCALE_SHA:
            raise ValueError("R45 usr_share_locale.squash SHA mismatch")
        r45_loc_path = shm / "r45_locale.squash"
        r45_loc_path.write_bytes(r45_loc_bytes)
        r68_loc_path, locale_report = build_locale_squash_r68(source_root, shm / "locale_r68", src_squash=r45_loc_path)
        r68_loc_bytes = r68_loc_path.read_bytes()

        replacements = {
            "/usr/apps/com.samsung.di-camera-app/bin/di-camera-app": (APP_SHA, (dest / "di-camera-app").read_bytes()),
            "/usr/lib/libuser-spec.so": (R45_LIB_SHA, (dest / "libuser-spec.so").read_bytes()),
            "/usr/share/usr_share_locale.squash": (R45_LOCALE_SHA, r68_loc_bytes),
            "/usr/lib/libmmfmodules.so": (R45_MODS_SHA, (dest / "libmmfmodules.so").read_bytes()),
            "/usr/lib/libmmutil_movie.so.0": (R45_UTIL_SHA, (dest / "libmmutil_movie.so.0").read_bytes()),
            "/usr/share/hevc/enc_m4.bin": (R45_M4_SHA, (dest / "enc_m4.bin").read_bytes()),
        }

        fs = rootfs.Ext4(raw, writable=True)
        originals: dict[str, tuple[int, bytes]] = {}
        targets_report: dict[str, dict] = {}
        try:
            fw_path = "/usr/lib/libfirmware-upgrade.so"
            _, fw_meta = fs.inode(fw_path)
            fw_link = rootfs.inode_fields(fw_meta)["fast_link"]
            if fw_link:
                fw_path = "/usr/lib/" + fw_link
            (dest / "libfirmware-upgrade.so").write_bytes(fs.read(fw_path))

            for req_path, (exp_old_sha, new_bytes) in replacements.items():
                real_path = req_path
                ino, meta = fs.inode(real_path)
                info = rootfs.inode_fields(meta)
                if info["fast_link"]:
                    real_path = str(Path(req_path).parent / info["fast_link"])
                    ino, meta = fs.inode(real_path)
                old_bytes = fs.read(real_path)
                old_sha = hashlib.sha256(old_bytes).hexdigest()
                if old_sha != exp_old_sha:
                    raise ValueError(f"Pre-edit SHA mismatch for {real_path}: {old_sha} != {exp_old_sha}")
                originals[real_path] = (ino, meta)
                fs.write(real_path, new_bytes)
                targets_report[real_path] = {
                    "requested_path": req_path,
                    "inode": ino,
                    "old_sha256": old_sha,
                    "new_sha256": hashlib.sha256(new_bytes).hexdigest(),
                    "new_bytes": len(new_bytes),
                }
        finally:
            fs.close()

        # R71 RootFS structural updates via debugfs:
        #   1) Remove nx1-af-watch.service diagnostic probe unit + 2 wants symlinks (backed up offline)
        #   2) Install /usr/bin/nx1-pixel-map.sh (mode 0755, root:root, SMACK64 _)
        pm_src = _resolve_asset("nx1-pixel-map.sh")
        pm_bytes = pm_src.read_bytes().replace(b"\r\n", b"\n")
        if b"\r" in pm_bytes or not pm_bytes.startswith(b"#!/bin/sh\n"):
            raise ValueError("Invalid nx1-pixel-map.sh line endings or shebang")
        pm_staged = shm / "nx1-pixel-map.sh"
        pm_staged.write_bytes(pm_bytes)
        ts = "20160404142222"
        dbg_script = "\n".join([
            f"rm {rootfs.AF_WATCH_WANTS_PATHS[0]}",
            f"rm {rootfs.AF_WATCH_WANTS_PATHS[1]}",
            f"rm {rootfs.AF_WATCH_SERVICE_PATH}",
            "cd /usr/bin",
            f"write {pm_staged} nx1-pixel-map.sh",
            "set_inode_field nx1-pixel-map.sh mode 0100755",
            "set_inode_field nx1-pixel-map.sh uid 0",
            "set_inode_field nx1-pixel-map.sh gid 0",
            "set_inode_field nx1-pixel-map.sh extra_isize 28",
            f"set_inode_field nx1-pixel-map.sh ctime {ts}",
            f"set_inode_field nx1-pixel-map.sh mtime {ts}",
            f"set_inode_field nx1-pixel-map.sh atime {ts}",
            f"set_inode_field nx1-pixel-map.sh crtime {ts}",
            "ea_set nx1-pixel-map.sh security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "",
        ])
        import os as _os
        dbg_run = subprocess.run(
            ["debugfs", "-w", str(raw)],
            input=dbg_script, env=dict(_os.environ, TZ="UTC"), capture_output=True, text=True,
        )
        if dbg_run.returncode != 0 or "error" in (dbg_run.stdout + dbg_run.stderr).lower():
            raise ValueError("debugfs R71 rootfs update failed: " + dbg_run.stdout + dbg_run.stderr)

        pre = rootfs.fsck(raw, shm / "pre-finalize.log")
        if pre["exit_code"] != 0 or "warning" in pre["output"].lower() or "error" in pre["output"].lower():
            raise ValueError("Pre-finalize e2fsck failed: " + pre["output"])
        fin = rootfs.fsck(raw, shm / "finalize.log", repair=True)
        if fin["exit_code"] not in (0, 1):
            raise ValueError("Finalize e2fsck failed: " + fin["output"])
        chk = rootfs.fsck(raw, shm / "candidate.log")
        if chk["exit_code"] != 0 or "warning" in chk["output"].lower() or "error" in chk["output"].lower():
            raise ValueError("Candidate e2fsck failed: " + chk["output"])

        fs = rootfs.Ext4(raw, writable=False)
        try:
            for real_path, (old_ino, old_meta) in originals.items():
                ino, meta = fs.inode(real_path)
                if ino != old_ino or rootfs.inode_metadata(meta) != rootfs.inode_metadata(old_meta):
                    raise ValueError(f"Inode or SMACK64/mode changed on {real_path}")
                rb_sha = hashlib.sha256(fs.read(real_path)).hexdigest()
                if rb_sha != targets_report[real_path]["new_sha256"]:
                    raise ValueError(f"Readback SHA mismatch on {real_path}")
                targets_report[real_path]["smack64"] = rootfs.inode_fields(meta)["smack64"]
                targets_report[real_path]["mode"] = oct(rootfs.inode_fields(meta)["mode"])

            # Verify every other R45/R29 binary, version, and stock systemd unit stayed untouched
            for req, exp in (
                ("/usr/lib/libmmfcore.so", R45_CORE_SHA),
            ):
                _, meta = fs.inode(req)
                lnk = rootfs.inode_fields(meta)["fast_link"]
                rp = str(Path(req).parent / lnk) if lnk else req
                assert hashlib.sha256(fs.read(rp)).hexdigest() == exp, f"Unexpected change on {rp}"
            assert fs.read("/etc/version.info").splitlines()[0] == b"1.42"
            for spath, ssha in rootfs.STOCK_SYSTEMD_UNITS.items():
                assert hashlib.sha256(fs.read(spath)).hexdigest() == ssha

            # Verify R71 probe removal: nx1-af-watch.service + 2 symlinks MUST be absent
            for removed_path in (rootfs.AF_WATCH_SERVICE_PATH, *rootfs.AF_WATCH_WANTS_PATHS):
                try:
                    fs.inode(removed_path)
                except ValueError:
                    pass
                else:
                    raise ValueError(f"Removed probe path still present in rootfs: {removed_path}")

            # Verify /usr/bin/nx1-pixel-map.sh installed cleanly with mode 0755 & SMACK64 '_'
            pm_ino, pm_meta = fs.inode("/usr/bin/nx1-pixel-map.sh")
            pm_fields = rootfs.inode_fields(pm_meta)
            assert fs.read("/usr/bin/nx1-pixel-map.sh") == pm_bytes
            assert pm_fields["mode"] == 0o100755 and pm_fields["uid"] == 0 and pm_fields["gid"] == 0
            assert pm_fields["smack64"] == "_"
            targets_report["/usr/bin/nx1-pixel-map.sh"] = {
                "inode": pm_ino,
                "new_sha256": hashlib.sha256(pm_bytes).hexdigest(),
                "new_bytes": len(pm_bytes),
                "mode": oct(pm_fields["mode"]),
                "smack64": pm_fields["smack64"],
            }
        finally:
            fs.close()

        with raw.open("rb") as f:
            f.seek(1024)
            new_sb = f.read(1024)
        for a, b in [(4, 8), (20, 44), (76, 78), (88, 90), (92, 120), (120, 136)]:
            if superblock[a:b] != new_sb[a:b]:
                raise ValueError("ext4 superblock geometry/UUID/features changed")
        if not (struct.unpack_from("<H", new_sb, 58)[0] & 1):
            raise ValueError("ext4 clean flag not set")

        packed = shm / f"07_p07.unified-{RELEASE}.bin"
        changed_blocks = 0
        with src_lzop.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data, \
             raw.open("rb") as image, packed.open("xb") as out:
            out.write(rootfs.HEADER)
            for row in rootfs.records(data):
                old = rootfs.raw_record(data, row)
                new = image.read(row["length"])
                if len(new) != len(old):
                    raise ValueError("Short raw ext4 image")
                if new == old:
                    out.write(data[row["offset"]:row["end"]])
                else:
                    changed_blocks += 1
                    adler = zlib.adler32(new) & 0xFFFFFFFF
                    out.write(struct.pack(">III", len(new), len(new), adler))
                    out.write(new)
            out.write(struct.pack(">I", 0))

        rt_raw = shm / "roundtrip.img"
        rootfs.decode(packed, rt_raw)
        if hashlib.sha256(rt_raw.read_bytes()).hexdigest() != hashlib.sha256(raw.read_bytes()).hexdigest():
            raise ValueError("LZOP round-trip decode mismatch")

        entry7_out = dest / f"07_p07.unified-{RELEASE}.bin"
        shutil.copyfile(packed, entry7_out)
        stage_info = {
            "entry7": entry7_out.name,
            "entry7_bytes": entry7_out.stat().st_size,
            "entry7_sha256": hashlib.sha256(entry7_out.read_bytes()).hexdigest(),
            "changed_lzop_blocks": changed_blocks,
            "removed_probe_paths": [rootfs.AF_WATCH_SERVICE_PATH, *rootfs.AF_WATCH_WANTS_PATHS],
            "locale_r71": locale_report,
            "targets": targets_report,
        }
        (dest / f"rootfs-{RELEASE}-stage.json").write_text(json.dumps(stage_info, indent=2), encoding="utf-8")
    finally:
        shutil.rmtree(shm, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_root", type=Path)
    parser.add_argument("step", choices=("image", "stage-rootfs", "package"))
    parser.add_argument("--out-dir", type=Path, default=None, help="Optional build output directory")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Do not run with -O; release validation requires assertions")

    root = args.source_root.resolve()
    rel = root / UNIFIED
    base_dir = rel / "build" / BASE_REL
    out_dir = args.out_dir.resolve() if args.out_dir else (rel / "build" / RELEASE)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.step == "stage-rootfs":
        stage_rootfs_in_wsl(root, out_dir)
        return

    stock_rtos_path = root / "native-af-diagnostic-142-20261114" / "inputs" / "stock-rtos-4f0ac875.bin"
    sys.path.insert(0, str(rel))
    import stage_rootfs_and_package as packaging
    from nx142 import slp

    candidate, meta = build_rtos(
        (base_dir / "unified-rtos.bin").read_bytes(),
        stock_rtos_path.read_bytes(),
    )
    new_app, app_meta = build_di_camera_app_r71((base_dir / "di-camera-app").read_bytes())
    new_us, us_meta = build_libuser_spec_r68((base_dir / "libuser-spec.so").read_bytes())
    new_mods, mods_meta = build_libmmfmodules_r70((base_dir / "libmmfmodules.so").read_bytes())
    new_util, util_meta = build_libmmutil_r55((base_dir / "libmmutil_movie.so.0").read_bytes())
    new_m4, m4_meta = build_enc_m4_r69((base_dir / "enc_m4.bin").read_bytes())
    rtos_out = out_dir / "unified-rtos.bin"

    if args.step == "image":
        rtos_out.write_bytes(candidate)
        (out_dir / "di-camera-app").write_bytes(new_app)
        (out_dir / "libuser-spec.so").write_bytes(new_us)
        (out_dir / "libmmfmodules.so").write_bytes(new_mods)
        (out_dir / "libmmutil_movie.so.0").write_bytes(new_util)
        (out_dir / "enc_m4.bin").write_bytes(new_m4)
        for name, exp_sha in (
            ("libmmfcore.so", R45_CORE_SHA),
        ):
            data = (base_dir / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != exp_sha:
                raise ValueError(f"R45 {name} SHA mismatch")
            (out_dir / name).write_bytes(data)
        manifest = {
            "release": RELEASE,
            "base_release": BASE_REL,
            "rtos_sha256": hashlib.sha256(candidate).hexdigest(),
            "rtos_bytes": len(candidate),
            "di_camera_app": app_meta,
            "libuser_spec": us_meta,
            "libmmfmodules": mods_meta,
            "libmmutil_movie": util_meta,
            "enc_m4": m4_meta,
            **meta,
        }
        (out_dir / f"{RELEASE}-build-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps(manifest, indent=2))
        return

    base = base_dir / BASE_PKG
    orig = slp.inspect(base)
    if (orig["sha256"], orig["entries"][5]["sha256"], orig["entries"][6]["sha256"]) != (
        BASE_PKG_SHA, BASE_RTOS_SHA, R29_ROOTFS_SHA
    ):
        raise ValueError("Unexpected R45 baseline package/partitions")
    if (rtos_out.read_bytes() != candidate
            or (out_dir / "di-camera-app").read_bytes() != new_app
            or (out_dir / "libuser-spec.so").read_bytes() != new_us
            or (out_dir / "libmmfmodules.so").read_bytes() != new_mods
            or (out_dir / "libmmutil_movie.so.0").read_bytes() != new_util
            or (out_dir / "enc_m4.bin").read_bytes() != new_m4):
        raise ValueError("Run image step before package")

    entry7_path = out_dir / f"07_p07.unified-{RELEASE}.bin"
    updater = out_dir / "libfirmware-upgrade.so"
    try:
        subprocess.run(
            ["wsl", "-d", "Ubuntu-24.04", "--exec", "python3",
             _wsl_path(Path(__file__).resolve()), _wsl_path(root), "stage-rootfs",
             "--out-dir", _wsl_path(out_dir)],
            check=True,
        )
        stage_meta = json.loads((out_dir / f"rootfs-{RELEASE}-stage.json").read_bytes())
        rtos_sha = hashlib.sha256(candidate).hexdigest()
        out_pkg = out_dir / f"nx1-unified-{RELEASE}-{rtos_sha[:8]}.bin"
        result = packaging.repack_slp_from_accepted(
            base, {6: rtos_out, 7: entry7_path}, out_pkg, expected_base_sha=BASE_PKG_SHA
        )

        for a, b in zip(orig["entries"], result["entries"]):
            if a["number"] in (6, 7):
                continue
            keys = ("number", "name_hex", "size", "sha256", "crc32", "flags")
            if tuple(a.get(k) for k in keys) != tuple(b.get(k) for k in keys):
                raise ValueError(f"Unrelated SLP entry {a['number']} changed!")
            if a["number"] < 6 and a["offset"] != b["offset"]:
                raise ValueError(f"Pre-RTOS SLP entry {a['number']} offset shifted!")

        admission = packaging.run_qemu_updater_validator(out_pkg, build_dir=out_dir, release=RELEASE)
    finally:
        updater.unlink(missing_ok=True)
        entry7_path.unlink(missing_ok=True)

    proof = {
        "package": out_pkg.name,
        "sha256": result["sha256"],
        "bytes": result["bytes"],
        "source_sha256": BASE_PKG_SHA,
        "rtos_sha256": result["entries"][5]["sha256"],
        "rootfs_sha256": result["entries"][6]["sha256"],
        "ooc_meta": meta,
        "di_camera_app": app_meta,
        "libuser_spec": us_meta,
        "libmmfmodules": mods_meta,
        "libmmutil_movie": util_meta,
        "enc_m4": m4_meta,
        "rootfs_stage": stage_meta,
        "qemu": admission,
        "camera_qualified": False,
    }
    (out_dir / f"package-{RELEASE}-proof.json").write_text(json.dumps(proof, indent=2), encoding="utf-8")
    print(json.dumps(proof, indent=2))


if __name__ == "__main__":
    main()

