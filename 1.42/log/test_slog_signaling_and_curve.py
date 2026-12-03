"""End-to-end Unicorn A32 verification suite for Review Item 1:
1. HEVC SPS VUI & MP4 colr (nclc) truthful S-Log2/S-Log3 signaling (2, 2, 1, full_range=1)
2. RTOS 0x80392868 -> 0x801740a4 S-Log2/S-Log3 tone-curve accuracy & dual-half sub-black clamp
"""

import hashlib
import json
import math
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PARENT = ROOT.parent

# Allow private local Unicorn/pytest wheel directory on Windows if not globally installed
PRIVATE_UNICORN = PARENT / "nx1-slog-stock-af-control-142-20261115" / "private-validation" / "python"
if PRIVATE_UNICORN.exists() and str(PRIVATE_UNICORN) not in sys.path:
    sys.path.insert(0, str(PRIVATE_UNICORN))

import pytest
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_ARM, UC_PROT_EXEC, UC_PROT_READ, Uc
from unicorn.arm_const import (
    UC_ARM_REG_CPSR, UC_ARM_REG_FP, UC_ARM_REG_IP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_SP,
)

_UC_KEEPALIVE = []

import build_patches

SHIPPED = PARENT / "video-controls-142-20261118" / "evidence" / "shipped-54579032"
BUILD = ROOT / "build"
EVIDENCE = ROOT / "evidence"

SCRATCH = 0x71000000
RETURN_VA = SCRATCH + 0x100

# Real UHD 3840x2160 Annex-B VPS+SPS+PPS emitted by DRIMeV HEVC hardware IP (from SAM_1919.MP4)
STOCK_VPS_NAL = bytes.fromhex("40010c01ffff01600000030000030000030000030099ac09")
STOCK_SPS_NAL = bytes.fromhex("42010101600000030000030000030000030099a001e02002207c4e5ae4bc12ea6e02020201")
STOCK_PPS_NAL = bytes.fromhex("4401c07292030c4190")
STOCK_ANNEXB_HDR = b"\x00\x00\x00\x01" + STOCK_VPS_NAL + b"\x00\x00\x00\x01" + STOCK_SPS_NAL + b"\x00\x00\x00\x01" + STOCK_PPS_NAL


# ---------------------------------------------------------------------------
# ITU-T H.265 / ISO/IEC 23008-2 SPS + VUI Bit-Exact Parser
# ---------------------------------------------------------------------------

def ebsp_to_rbsp(ebsp: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    for b in ebsp:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


class BitReader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def u(self, n: int) -> int:
        val = 0
        for _ in range(n):
            val = (val << 1) | ((self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return val

    def ue(self) -> int:
        lz = 0
        while self.u(1) == 0:
            lz += 1
        return ((1 << lz) - 1) + (self.u(lz) if lz else 0)


def parse_hevc_sps_vui(nal: bytes) -> dict:
    assert len(nal) >= 16 and ((nal[0] >> 1) & 0x3F) == 33
    rbsp = ebsp_to_rbsp(nal[2:])
    br = BitReader(rbsp)
    vps_id = br.u(4)
    msl = br.u(3)
    br.u(1)
    br.u(2); br.u(1); profile_idc = br.u(5)
    br.u(32); br.u(48)
    level_idc = br.u(8)
    assert msl == 0
    sps_id = br.ue()
    cf = br.ue()
    if cf == 3:
        br.u(1)
    width = br.ue()
    height = br.ue()
    conf_win = (br.ue(), br.ue(), br.ue(), br.ue()) if br.u(1) else (0, 0, 0, 0)
    bit_depth_luma = br.ue() + 8
    bit_depth_chroma = br.ue() + 8
    br.ue()  # log2_max_poc_lsb_minus4
    sub_ord = br.u(1)
    for _ in range((0 if sub_ord else msl), msl + 1):
        br.ue(); br.ue(); br.ue()
    for _ in range(6):
        br.ue()
    if br.u(1):
        assert br.u(1) == 0
    br.u(1); br.u(1)
    assert br.u(1) == 0  # pcm_enabled_flag
    num_rps = br.ue()
    for rps_idx in range(num_rps):
        assert (br.u(1) if rps_idx else 0) == 0
        nn = br.ue(); np = br.ue()
        for _ in range(nn):
            br.ue(); br.u(1)
        for _ in range(np):
            br.ue(); br.u(1)
    assert br.u(1) == 0  # long_term_ref_pics_present_flag
    br.u(1); br.u(1)
    vui_present = br.u(1)
    assert vui_present == 1
    ar_present = br.u(1)
    if ar_present:
        if br.u(8) == 255:
            br.u(32)
    ov_present = br.u(1)
    if ov_present:
        br.u(1)
    vst_present = br.u(1)
    assert vst_present == 1
    video_format = br.u(3)
    full_range = br.u(1)
    cdp_present = br.u(1)
    assert cdp_present == 1
    primaries = br.u(8)
    transfer = br.u(8)
    matrix = br.u(8)
    tail_flags = [br.u(1) for _ in range(8)]  # 7 VUI flags + sps_extension_present_flag
    assert tail_flags == [0] * 8
    stop_bit = br.u(1)
    assert stop_bit == 1
    rem = (8 - (br.pos & 7)) & 7
    if rem:
        assert br.u(rem) == 0
    assert br.pos == len(rbsp) * 8
    return {
        "vps_id": vps_id,
        "sps_id": sps_id,
        "profile_idc": profile_idc,
        "level_idc": level_idc,
        "width": width - 2 * (conf_win[0] + conf_win[1]),
        "height": height - 2 * (conf_win[2] + conf_win[3]),
        "bit_depth_luma": bit_depth_luma,
        "bit_depth_chroma": bit_depth_chroma,
        "video_format": video_format,
        "video_full_range_flag": full_range,
        "colour_primaries": primaries,
        "transfer_characteristics": transfer,
        "matrix_coeffs": matrix,
        "trailing_zero_bits": rem,
    }


def extract_sps_from_hvcc(hvcc_payload: bytes) -> bytes:
    assert hvcc_payload[0] == 1
    num_arrays = hvcc_payload[22]
    p = 23
    sps_nals = []
    for _ in range(num_arrays):
        ntype = hvcc_payload[p] & 0x3F
        ncnt = struct.unpack_from(">H", hvcc_payload, p + 1)[0]
        p += 3
        for _ in range(ncnt):
            nlen = struct.unpack_from(">H", hvcc_payload, p)[0]
            nal = hvcc_payload[p + 2:p + 2 + nlen]
            p += 2 + nlen
            if ntype == 33:
                sps_nals.append(nal)
    assert p == len(hvcc_payload) and len(sps_nals) == 1
    return sps_nals[0]


# ---------------------------------------------------------------------------
# Unicorn A32 ELF / Binary Loader Helpers
# ---------------------------------------------------------------------------

def enable_vfp(mu: Uc):
    """Enable ARMv7 VFPv3/NEON cleanly via CP15 CPACR + FPEXC.EN in SVC mode."""
    stub_va = SCRATCH + 0x80
    stub = struct.pack(
        "<6I",
        0xEE110F50,  # mrc p15, 0, r0, c1, c0, 2
        0xE380060F,  # orr r0, r0, #0x00f00000
        0xEE010F50,  # mcr p15, 0, r0, c1, c0, 2
        0xF57FF06F,  # isb sy
        0xE3A00101,  # mov r0, #0x40000000
        0xEEE80A10,  # vmsr fpexc, r0
    )
    mu.mem_write(stub_va, stub)
    mu.reg_write(UC_ARM_REG_CPSR, 0x13)
    mu.emu_start(stub_va, stub_va + len(stub))


def map_elf(mu: Uc, data: bytes, base_bias: int = 0):
    assert data[:4] == b"\x7fELF"
    phoff, = struct.unpack_from("<I", data, 28)
    stride, count = struct.unpack_from("<HH", data, 42)
    spans = []
    for i in range(count):
        kind, offset, vaddr, _, filesz, memsz, _, _ = struct.unpack_from("<8I", data, phoff + i * stride)
        if kind == 1:
            spans.append((base_bias + vaddr, memsz, data[offset:offset + filesz]))
    low = min(a for a, _, _ in spans) & ~0xFFF
    high = (max(a + n for a, n, _ in spans) + 0xFFF) & ~0xFFF
    mu.mem_map(low, high - low)
    for addr, _, chunk in spans:
        mu.mem_write(addr, chunk)
    return low, high


def write32(mu: Uc, addr: int, val: int):
    mu.mem_write(addr, struct.pack("<I", val & 0xFFFFFFFF))


def read32(mu: Uc, addr: int) -> int:
    return struct.unpack("<I", mu.mem_read(addr, 4))[0]


@pytest.fixture(scope="session", autouse=True)
def ensure_built():
    manifest = BUILD / "build-manifest.json"
    if not manifest.exists():
        build_patches.main()
    elif BUILD == ROOT / "build":
        mtime = manifest.stat().st_mtime
        sources = [ROOT / "build_patches.py", *ROOT.glob("*.S")]
        if any(s.stat().st_mtime > mtime for s in sources):
            build_patches.main()


# ---------------------------------------------------------------------------
# 1. di-camera-app + libmmf-camcorder.so Verification
# ---------------------------------------------------------------------------

def test_di_camera_app_selector_and_live_notifier():
    app_bytes = (BUILD / "di-camera-app-slog-color").read_bytes()
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    _UC_KEEPALIVE.append(mu)
    map_elf(mu, app_bytes)
    mu.mem_map(SCRATCH, 0x100000)
    enable_vfp(mu)

    state = {"tone": 0, "gamma": 0, "lum": 0, "stby": 1, "rec_ui_288": 6, "cam_state": 7, "mcb": [], "attrs": [], "events": []}
    CAPTURE_FN = SCRATCH + 0x500
    write32(mu, CAPTURE_FN, 0xE12FFF1E)  # bx lr

    # Write fake camcorder handle at 0x53e0d8
    write32(mu, 0x53E0D8, 0xCAFE0001)

    def hook_app(m, address, _size, _ud):
        if address in (0xDB548, 0x22596C):  # Point_Menu / UI_Get_Value
            key = m.reg_read(UC_ARM_REG_R0)
            val = {
                0x229: state["tone"],
                0x1F7: state["gamma"],
                0x209: state["lum"],
                0x2C9: state["stby"],
                0x288: state["rec_ui_288"],  # Real NX1 sets UI_0x288 = 6 in Movie Standby (0x116b40)!
            }.get(key, 0)
            m.reg_write(UC_ARM_REG_R0, val)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0xDCCE8:  # mmf_camcorder_get_state(handle, &out_state)
            assert m.reg_read(UC_ARM_REG_R0) == read32(m, 0x53E0D8)
            write32(m, m.reg_read(UC_ARM_REG_R1), state["cam_state"])
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0xDCC7C:  # mmf_camcorder_record(handle)
            assert m.reg_read(UC_ARM_REG_R0) == 0xCAFE0001
            state["events"].append(("record", list(state["attrs"])))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0x4D1F00:  # ISO floor sync (already verified elsewhere)
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0x4D1900:  # glibc link_map capture resolver
            m.reg_write(UC_ARM_REG_R0, CAPTURE_FN)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CAPTURE_FN:
            state["mcb"].append((m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1)))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0x20BBDC:  # UI_Send_Message_Changed_Attributes(0x148, 0) inside 0x4d1820
            if m.reg_read(UC_ARM_REG_R0) == 0x148:
                m.reg_write(UC_ARM_REG_R0, 0)
                m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address in (0xDBF2C, 0xDD810, 0xDBAC4, 0xDC778, 0xDAD5C, 0xDCFE8):
            # String/logging PLTs inside 0x1fd8c8
            if address == 0xDBF2C:
                m.mem_write(m.reg_read(UC_ARM_REG_R0), bytes([m.reg_read(UC_ARM_REG_R1) & 0xFF]) * m.reg_read(UC_ARM_REG_R2))
            elif address == 0xDD810:
                m.mem_write(m.reg_read(UC_ARM_REG_R0), b"ok\x00")
                m.reg_write(UC_ARM_REG_R0, 2)
            elif address == 0xDBAC4:
                m.reg_write(UC_ARM_REG_R0, 2)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0xDC880:  # mmf_camcorder_set_attributes(handle, &err, name, val, NULL)
            handle = m.reg_read(UC_ARM_REG_R0)
            name_ptr = m.reg_read(UC_ARM_REG_R2)
            val = m.reg_read(UC_ARM_REG_R3)
            term = read32(m, m.reg_read(UC_ARM_REG_SP))
            raw_name = bytes(m.mem_read(name_ptr, 32)).split(b"\x00")[0].decode()
            assert handle == 0xCAFE0001 and term == 0
            state["attrs"].append((raw_name, val))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook_app)

    def run_fn(va, r0=0, r1=0):
        mu.reg_write(UC_ARM_REG_CPSR, 0x13)
        mu.reg_write(UC_ARM_REG_SP, SCRATCH + 0x80000)
        mu.reg_write(UC_ARM_REG_LR, RETURN_VA)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.emu_start(va, RETURN_VA, count=50000)
        assert mu.reg_read(UC_ARM_REG_PC) == RETURN_VA

    expected_stock_map = {0: 0, 1: 2, 2: 1}
    for tone in (0, 1, 2, 3):
        for gamma in (0, 1, 2):
            for lum in (0, 1, 2):
                state.update(tone=tone, gamma=gamma, lum=lum, mcb=[], attrs=[])
                run_fn(0x1FD8C8, lum)
                assert len(state["attrs"]) == 1
                attr_name, attr_val = state["attrs"][0]
                assert attr_name == "video-color-range"
                if tone == 0:
                    assert attr_val == expected_stock_map[lum]
                    assert any(mcb == 0x116B and (v >> 16) == 0x6B and (v & 0xFF) == gamma for mcb, v in state["mcb"])
                elif tone in (1, 2):
                    assert attr_val == 3
                    assert any(mcb == 0x116B and (v >> 16) == 0x6B and (v & 0xFF) == (tone + 2) for mcb, v in state["mcb"])
                else:  # HLG (tone == 3) -> selector 4 -> VUI(9,18,1,full=1) & nclc(9,18,1)
                    assert attr_val == 4
                    assert any(mcb == 0x116B and (v >> 16) == 0x6B and (v & 0xFF) == 5 for mcb, v in state["mcb"])

    # Verify live menu notifier 0x4d1800 refreshes video-color-range when g_hCamcorder != NULL
    # and camcorder state is standby/preview (7=MOVIE_PREVIEW with UI_0x288==6 on real camera!),
    # while skipping during active recording (cam_state=5 RECORDING or 4 CAPTURING).
    for cam_handle in (0, 0xCAFE0001):
        write32(mu, 0x53E0D8, cam_handle)
        for cam_state in (7, 3, 5):
            for key in (0x1F7, 0x229):
                for tone in (0, 1, 2, 3):
                    state.update(tone=tone, gamma=0, lum=1, stby=0, rec_ui_288=6, cam_state=cam_state, mcb=[], attrs=[])
                    run_fn(0x4D1800, key, 0)
                    if cam_handle == 0 or cam_state == 5:
                        assert state["attrs"] == []
                    else:
                        expected = 2 if tone == 0 else (3 if tone in (1, 2) else 4)
                        assert state["attrs"] == [("video-color-range", expected)]
    write32(mu, 0x53E0D8, 0xCAFE0001)

    # Verify record-start wrapper 0x1fb0c0 ALWAYS syncs video-color-range immediately BEFORE
    # mmf_camcorder_record (0xdcc7c), even when Tone changed inside MENU while g_hCamcorder was NULL!
    for tone, lum, exp_sel in ((1, 0, 3), (2, 1, 3), (0, 0, 0), (0, 1, 2), (3, 0, 4)):
        state.update(tone=tone, gamma=0, lum=lum, rec_ui_288=6, cam_state=7, mcb=[], attrs=[], events=[])
        run_fn(0x1FB0C0)
        assert state["events"] == [("record", [("video-color-range", exp_sel)])]


def test_camcorder_attr_table_accepts_selector_3():
    cam = (SHIPPED / "libmmf-camcorder.so").read_bytes()
    # Verify stock cam_attrs_const_info entry at 0x12474 defines video-color-range with INT_RANGE [0, 4]
    attr_id, name_off, _, attr_type, flags, def_val, val_type, vmin, vmax = struct.unpack_from("<9i", cam, 0x12470)
    name = cam[name_off:name_off + 32].split(b"\x00")[0]
    assert name == b"video-color-range"
    assert (attr_id, attr_type, flags, def_val, val_type, vmin, vmax) == (0x80, 3, 0, 0, 2, 0, 4)
    assert vmin <= 3 <= vmax and vmin <= 4 <= vmax


# ---------------------------------------------------------------------------
# 2. Full HEVC SPS VUI + MP4 colr (nclc) End-to-End Pipeline in Unicorn A32
# ---------------------------------------------------------------------------

def build_real_pipeline_emulator(patched: bool = True):
    core_path = (BUILD / "libmmfcore-slog-color.so") if patched else (SHIPPED / "libmmfcore.so")
    core = core_path.read_bytes()
    mod = (EVIDENCE / "libmmfmodules.so").read_bytes()

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    _UC_KEEPALIVE.append(mu)
    CORE_BASE = 0x10000000
    MOD_BASE = 0x20000000
    map_elf(mu, core, CORE_BASE)
    map_elf(mu, mod, MOD_BASE)
    mu.mem_map(SCRATCH, 0x200000)
    enable_vfp(mu)

    heap_cur = [SCRATCH + 0x20000]
    annexb_override = [STOCK_ANNEXB_HDR]
    captured_meta = {}

    def alloc(n: int) -> int:
        p = heap_cur[0]
        heap_cur[0] = (p + max(n, 4) + 15) & ~15
        mu.mem_write(p, b"\x00" * max(n, 4))
        return p

    # Resolve local cMP4Writer / cTimeLapseWriter PLT targets inside libmmfcore.so
    core_plts = {
        0x13DAC: None,       # log
        0x13AC4: 0x20290,    # cMP4Writer::write_int32
        0x12BE8: 0x20364,    # cMP4Writer::write_fourcc
        0x1308C: 0x2023C,    # cMP4Writer::write_int16
        0x136BC: 0x20154,    # cMP4Writer::write_byte
        0x12EC4: 0x20348,    # cMP4Writer::update_atom_size
        0x12F00: 0x20B20,    # cMP4Writer::mp4_write_hvcC
        0x13CE0: 0x22484,    # cMP4Writer::mp4_write_colr
        0x12FC0: 0x18898,    # cTimeLapseWriter::write_int32 (checked via hook below)
    }
    for plt, tgt in core_plts.items():
        if tgt is not None:
            word = 0xEA000000 | (((tgt - plt - 8) >> 2) & 0xFFFFFF)
            write32(mu, CORE_BASE + plt, word)

    # TimeLapse writer buffer sink for testing 0x1a1dc directly
    tl_buf = bytearray()

    def hook_all(m, address, _size, _ud):
        # --- libmmfmodules.so PLTs ---
        if address == MOD_BASE + 0x13278:  # SetHevcEncMode -> 0x2d8b4
            m.reg_write(UC_ARM_REG_PC, MOD_BASE + 0x2D8B4)
        elif address in (MOD_BASE + 0x1383C, MOD_BASE + 0x142E0, MOD_BASE + 0x144A8):
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == MOD_BASE + 0x1365C:  # ioctl(fd, 0xc10c7408, hal+0x5c)
            cmd = m.reg_read(UC_ARM_REG_R1)
            arg = m.reg_read(UC_ARM_REG_R2)
            assert cmd == 0xC10C7408
            hdr = annexb_override[0]
            out_buf = read32(m, MOD_BASE + 0x60000)  # scratch header buffer address stored in [r6]
            m.mem_write(out_buf, hdr)
            # arg is hal + 0x5c; hal + 0x120 = arg + 0xc4 holds generated Annex-B byte length!
            write32(m, arg + 0xC4, len(hdr))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == MOD_BASE + 0x13B90:  # malloc
            m.reg_write(UC_ARM_REG_R0, alloc(m.reg_read(UC_ARM_REG_R0)))
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == MOD_BASE + 0x137C4:  # memcpy(dst, src, n)
            dst, src, n = m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1), m.reg_read(UC_ARM_REG_R2)
            if n > 0:
                m.mem_write(dst, bytes(m.mem_read(src, n)))
            m.reg_write(UC_ARM_REG_R0, dst)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

        # --- libmmfcore.so PLTs ---
        elif address in (CORE_BASE + 0x13DAC, CORE_BASE + 0x1347C, CORE_BASE + 0x12F54):
            if address == CORE_BASE + 0x12F54:  # memset(s, c, n)
                s, c, n = m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1), m.reg_read(UC_ARM_REG_R2)
                m.mem_write(s, bytes([c & 0xFF]) * n)
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13938:  # timebase scale (90000)
            m.reg_write(UC_ARM_REG_R0, 90000)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x1350C:  # __aeabi_idiv
            a, b = m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1)
            m.reg_write(UC_ARM_REG_R0, int(a // max(1, b)))
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13680:  # malloc
            m.reg_write(UC_ARM_REG_R0, alloc(m.reg_read(UC_ARM_REG_R0)))
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13434:  # memcpy
            dst, src, n = m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1), m.reg_read(UC_ARM_REG_R2)
            if n > 0:
                m.mem_write(dst, bytes(m.mem_read(src, n)))
            m.reg_write(UC_ARM_REG_R0, dst)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

        # --- TimeLapse writer output primitives ---
        elif address == CORE_BASE + 0x12FC0:  # write_int32_be
            tl_buf.extend(struct.pack(">I", m.reg_read(UC_ARM_REG_R1)))
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x12F48:  # write_fourcc
            tl_buf.extend(bytes(m.mem_read(m.reg_read(UC_ARM_REG_R1), 4)))
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13524:  # write_int16_be
            tl_buf.extend(struct.pack(">H", m.reg_read(UC_ARM_REG_R1) & 0xFFFF))
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13D28:  # write_byte
            tl_buf.append(m.reg_read(UC_ARM_REG_R1) & 0xFF)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

        # --- Virtual method fixtures for ProcessMetadata downstream pool ---
        elif address == SCRATCH + 0x600:  # pool->GetBuffer(&desc, timeout)
            desc = m.reg_read(UC_ARM_REG_R1)
            raw_hdr_buf = alloc(4096)
            write32(m, MOD_BASE + 0x60000, raw_hdr_buf)
            write32(m, desc, raw_hdr_buf)
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == SCRATCH + 0x604:  # pool->SendBuffer(pool, frame_desc, idx)
            fdesc = m.reg_read(UC_ARM_REG_R1)
            captured_meta["hvcc_ptr"] = read32(m, fdesc + 0x00)
            captured_meta["hvcc_len"] = read32(m, fdesc + 0x04)
            captured_meta["video_info_ptr"] = read32(m, fdesc + 0x4C)
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

        # --- cMP4Parser::mp4_parse_colr reader primitives ---
        elif address == CORE_BASE + 0x13B84:  # read 4-byte colour_type ("nclc")
            buf_obj = m.reg_read(UC_ARM_REG_R1)
            out_p = m.reg_read(UC_ARM_REG_R2)
            cur = read32(m, buf_obj + 4)
            m.mem_write(out_p, bytes(m.mem_read(cur, 4)))
            write32(m, buf_obj + 4, cur + 4)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x133F8:  # read uint16_be
            buf_obj = m.reg_read(UC_ARM_REG_R1)
            cur = read32(m, buf_obj + 4)
            val, = struct.unpack(">H", m.mem_read(cur, 2))
            write32(m, buf_obj + 4, cur + 2)
            m.reg_write(UC_ARM_REG_R0, val)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13E90:  # read uint8
            buf_obj = m.reg_read(UC_ARM_REG_R1)
            cur = read32(m, buf_obj + 4)
            val = m.mem_read(cur, 1)[0]
            write32(m, buf_obj + 4, cur + 1)
            m.reg_write(UC_ARM_REG_R0, val)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook_all)

    def call_arm(va, r0=0, r1=0, r2=0, r3=0, stack_words=()):
        sp = SCRATCH + 0x180000
        if stack_words:
            mu.mem_write(sp, struct.pack(f"<{len(stack_words)}I", *stack_words))
        mu.reg_write(UC_ARM_REG_CPSR, 0x13)
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_LR, RETURN_VA)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_R2, r2)
        mu.reg_write(UC_ARM_REG_R3, r3)
        mu.emu_start(va, RETURN_VA, count=200000)
        assert mu.reg_read(UC_ARM_REG_PC) == RETURN_VA
        return mu.reg_read(UC_ARM_REG_R0)

    def run_encode_and_mux(color_range_selector: int, annexb: bytes = STOCK_ANNEXB_HDR, codec: int = 0x0B):
        annexb_override[0] = annexb
        captured_meta.clear()
        tl_buf.clear()

        # Set up cHalHevcVideoEncoder instance + vtable (slot +0x0c -> Configure @ MOD_BASE+0x2da10)
        hal = alloc(0x200)
        hal_vtbl = alloc(0x40)
        write32(mu, hal_vtbl + 0x0C, MOD_BASE + 0x2DA10)
        write32(mu, hal, hal_vtbl)
        write32(mu, hal + 0x54, 7)  # /dev/d5_hevc fd
        write32(mu, hal + 0x108, alloc(0x40))

        # Set up downstream pool vtable (+0x10 -> GetBuffer, +0x1c -> SendBuffer)
        pool = alloc(0x40)
        pool_vtbl = alloc(0x40)
        write32(mu, pool_vtbl + 0x10, SCRATCH + 0x600)
        write32(mu, pool_vtbl + 0x1C, SCRATCH + 0x604)
        write32(mu, pool, pool_vtbl)

        # Set up cMmfVideoEncoder instance
        enc = alloc(0x180)
        port_info = alloc(0x20)
        write32(mu, port_info + 0x0C, pool)
        write32(mu, enc + 0x28, port_info)
        write32(mu, enc + 0x54, hal)
        write32(mu, enc + 0x80, codec)          # target codec (0x0b = HEVC)
        write32(mu, enc + 0x84, 80_000_000)     # bitrate
        write32(mu, enc + 0xD8, 15)             # intra period

        # Set up upstream tMmfVideoInfo packet from cMmfVideoSrc (color_range @ +0x20)
        vinfo = alloc(0x40)
        write32(mu, vinfo + 0x00, 2)
        write32(mu, vinfo + 0x04, codec)
        write32(mu, vinfo + 0x08, 3840)
        write32(mu, vinfo + 0x0C, 2160)
        mu.mem_write(vinfo + 0x10, struct.pack("<f", 29.97))
        write32(mu, vinfo + 0x14, 1)
        write32(mu, vinfo + 0x18, 0)
        write32(mu, vinfo + 0x1C, 0)
        write32(mu, vinfo + 0x20, color_range_selector)

        # Execute cMmfVideoEncoder::ProcessMetadata(enc, frameData_by_value)
        # Stack args for tMmfFrameData: flags=0x10 @ sp+0x28 (sp_in_fn + 0xb8 -> caller sp + 0x10), vinfo @ sp+0x44
        stack_args = [0] * 24
        stack_args[4] = 0x10    # flags bit 4 (METADATA) @ caller sp + 0x10
        stack_args[17] = vinfo  # pExtraInfo (vinfo) @ caller sp + 0x44
        call_arm(CORE_BASE + 0x37D08, enc, 0, 0, 0, stack_words=stack_args)

        hvcc_ptr = captured_meta["hvcc_ptr"]
        hvcc_len = captured_meta["hvcc_len"]
        vinfo_downstream = captured_meta["video_info_ptr"]

        # Execute cMP4Writer::SetVideoInfo(writer, vinfo_downstream + 4, hvcc_ptr, hvcc_len, NULL)
        writer = alloc(0x400)
        mp4_out = alloc(0x1000)
        write32(mu, writer + 0x26C, 90000)
        write32(mu, writer + 0x274, mp4_out)
        write32(mu, writer + 0x278, 0x1000)
        write32(mu, writer + 0x27C, 0)
        write32(mu, writer + 0x238, 0x72000000)
        call_arm(CORE_BASE + 0x1FE10, writer, vinfo_downstream + 4, hvcc_ptr, hvcc_len, stack_words=[0])

        track = writer + 0x58
        # Execute cMP4Writer::mp4_write_hvcC(writer, track)
        call_arm(CORE_BASE + 0x20B20, writer, track)
        hvcc_end = read32(mu, writer + 0x27C)
        hvcc_box = bytes(mu.mem_read(mp4_out, hvcc_end))

        # Execute cMP4Writer::mp4_write_colr(writer, track)
        write32(mu, writer + 0x27C, 0)
        call_arm(CORE_BASE + 0x22484, writer, track)
        colr_end = read32(mu, writer + 0x27C)
        colr_box = bytes(mu.mem_read(mp4_out, colr_end))

        # Execute cTimeLapseWriter::mp4_write_colr(tl_writer, track)
        tl_writer = alloc(0x100)
        call_arm(CORE_BASE + 0x1A1DC, tl_writer, track)
        tl_colr_box = bytes(tl_buf)

        return hvcc_box, colr_box, tl_colr_box, writer, track

    return mu, CORE_BASE, alloc, call_arm, run_encode_and_mux


def test_stby_to_record_updates_color_range_for_normal_and_timelapse():
    """Reproduce SAM_2184 bug: cMmfRecorder::StbyToRecord (0x3e128) must copy m_param.color_range (+0xe8) -> m_colorRange (+0x1dc)."""
    mu, CORE_BASE, alloc, call_arm, _ = build_real_pipeline_emulator(patched=True)
    eng_vtbl = alloc(0x40)
    STATE_GET = SCRATCH + 0x700
    STATE_SET = SCRATCH + 0x704
    VSRC_SET = SCRATCH + 0x708
    eng_state = [1]
    vsrc_params = []

    def hook_stby(m, address, _size, _ud):
        if address == STATE_GET:
            m.reg_write(UC_ARM_REG_R0, eng_state[0])
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == STATE_SET:
            eng_state[0] = m.reg_read(UC_ARM_REG_R1)
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == CORE_BASE + 0x13890:  # cMmfThread::Sleep
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == VSRC_SET:
            kptr = m.reg_read(UC_ARM_REG_R1)
            kname = bytes(m.mem_read(kptr, 32)).split(b"\x00")[0].decode()
            vsrc_params.append((kname, m.reg_read(UC_ARM_REG_R2)))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook_stby)
    write32(mu, eng_vtbl + 0x14, STATE_SET)
    write32(mu, eng_vtbl + 0x18, STATE_GET)
    vsrc_vtbl = alloc(0x40)
    write32(mu, vsrc_vtbl + 0x1C, VSRC_SET)

    rec = alloc(0x220)
    vsrc = alloc(0x40)
    write32(mu, vsrc, vsrc_vtbl)
    write32(mu, rec + 0x04, eng_vtbl)
    write32(mu, rec + 0x170, vsrc)
    write32(mu, rec + 0x1DC, 0)  # Initially 0 from Movie Standby entry in Original mode

    param = alloc(0x100)
    for rec_mode in (1, 0x100, 0x101):
        for sel in (3, 4, 2, 0):
            eng_state[0] = 1
            vsrc_params.clear()
            write32(mu, param + 0x00, rec_mode)
            write32(mu, param + 0x90, sel)  # tMmfRecorderParam.color_range -> copied to rec + 0xe8
            rc = call_arm(CORE_BASE + 0x3E128, rec, param)
            assert rc == 0
            assert read32(mu, rec + 0x1DC) == sel, f"mode={rec_mode:#x} sel={sel}"
            # Also verify SetVideoSrcParam (0x40160..0x40180) forwards rec+0x1dc as 'video-color-range'
            mu.reg_write(UC_ARM_REG_CPSR, 0x13)
            mu.reg_write(UC_ARM_REG_SP, SCRATCH + 0x180000)
            mu.reg_write(UC_ARM_REG_R4, rec)
            mu.emu_start(CORE_BASE + 0x40160, CORE_BASE + 0x40180, count=5000)
            assert ("video-color-range", sel) in vsrc_params


def test_end_to_end_hevc_vui_and_mp4_colr_all_modes():
    mu, CORE_BASE, alloc, call_arm, run_encode_and_mux = build_real_pipeline_emulator(patched=True)

    # 1. Original / Vivid / Gamma DR (selector 0, 1, 2):
    for label, selector, expected_matrix in [
        ("Original/Vivid/DR (0..255)", 0, 1),
        ("Original/Vivid/DR (SMPTE240M)", 1, 7),
        ("Original/Vivid/DR (BT.601)", 2, 6),
    ]:
        hvcc_box, colr_box, tl_colr_box, _, _ = run_encode_and_mux(selector)
        assert hvcc_box[:8] == struct.pack(">I4s", 116, b"hvcC")
        sps_nal = extract_sps_from_hvcc(hvcc_box[8:])
        vui = parse_hevc_sps_vui(sps_nal)
        assert (vui["colour_primaries"], vui["transfer_characteristics"],
                vui["matrix_coeffs"], vui["video_full_range_flag"]) == (1, 1, 1, 1), label
        expected_colr = struct.pack(">I4s4s3HB", 19, b"colr", b"nclc", 1, 1, expected_matrix, 0)
        assert colr_box == expected_colr, label
        assert tl_colr_box == expected_colr, label

    # 2. S-Log2 (Tone=1 -> selector=3) & S-Log3 (Tone=2 -> selector=3) -> (2, 2, 1),
    #    and HLG (Tone=3 -> selector=4) -> ITU-R BT.2100 HLG (9=BT.2020, 18=ARIB STD-B67, 1=BT.709 R2Y):
    for selector, exp_cp, exp_tc, exp_mc in ((3, 2, 2, 1), (4, 9, 18, 1)):
        hvcc_box, colr_box, tl_colr_box, _, _ = run_encode_and_mux(selector)
        assert hvcc_box[:8] == struct.pack(">I4s", 116, b"hvcC")
        sps_nal = extract_sps_from_hvcc(hvcc_box[8:])
        vui = parse_hevc_sps_vui(sps_nal)
        assert vui["width"] == 3840 and vui["height"] == 2160
        assert (vui["colour_primaries"], vui["transfer_characteristics"],
                vui["matrix_coeffs"], vui["video_full_range_flag"]) == (exp_cp, exp_tc, exp_mc, 1)
        expected_colr = struct.pack(">I4s4s3HB", 19, b"colr", b"nclc", exp_cp, exp_tc, exp_mc, 0)
        assert colr_box == expected_colr
        assert tl_colr_box == expected_colr

        # 3. Verify in-camera playback parser cMP4Parser::mp4_parse_colr (0x26328) accepts both nclc(2,2,1) & nclc(9,18,1):
        parser = alloc(0x100)
        parsed_track = alloc(0x80)
        write32(mu, parser + 0x30, 0)
        write32(mu, parser + 0x1C, parsed_track)
        write32(mu, parsed_track + 0x20, 0xDEADBEEF)
        atom_buf = alloc(0x40)
        colr_payload = alloc(32)
        mu.mem_write(colr_payload, expected_colr[8:])
        write32(mu, atom_buf + 4, colr_payload)
        atom_hdr = alloc(0x20)
        write32(mu, atom_hdr + 4, 19)
        call_arm(CORE_BASE + 0x26328, parser, atom_buf, atom_hdr)
        assert read32(mu, parsed_track + 0x20) == 0


def build_synthetic_sps_for_shift_t(t: int) -> bytes:
    """Construct a valid H.265 SPS NAL whose rbsp_stop_one_bit lands at bit position t (0..7) from LSB."""
    bits = []

    def put_u(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    def put_ue(val):
        v = val + 1
        nb = v.bit_length()
        for _ in range(nb - 1):
            bits.append(0)
        put_u(v, nb)

    # Prefix matching DRIMeV structure, varying pic_width / conf_win / scaling_list_enabled to hit every t in 0..7!
    for sl_flag in (0, 1):
        for w_cand in range(640, 4200, 8):
            for cw_flag in (0, 1):
                for cw_b in ((0,) if not cw_flag else range(1, 32)):
                    bits.clear()
                    put_u(0, 4); put_u(0, 3); put_u(1, 1)  # vps=0, msl=0, nest=1
                    put_u(0, 2); put_u(0, 1); put_u(1, 5)  # profile=1
                    put_u(0x60000000, 32); put_u(0, 48); put_u(153, 8)
                    put_ue(0); put_ue(1)                   # sps_id=0, chroma=1
                    put_ue(w_cand); put_ue(1088)
                    put_u(cw_flag, 1)
                    if cw_flag:
                        put_ue(0); put_ue(0); put_ue(0); put_ue(cw_b)
                    put_ue(0); put_ue(0); put_ue(4)        # bit_depth=8/8, poc=4
                    put_u(1, 1); put_ue(1); put_ue(0); put_ue(0)
                    for c in (0, 3, 0, 2, 0, 0):
                        put_ue(c)
                    put_u(sl_flag, 1)
                    if sl_flag:
                        put_u(0, 1)                        # sps_scaling_list_data_present_flag=0
                    put_u(0, 1); put_u(1, 1); put_u(0, 1)
                    put_ue(1); put_ue(1); put_ue(0); put_ue(0); put_u(1, 1)
                    put_u(0, 1); put_u(1, 1); put_u(0, 1)
                    # 42-bit VUI + sps_ext + rbsp_stop_one_bit (0x137 = 1_0011_0111)
                    put_u(0x137, 9)                        # vui=1, ar=0, ov=0, vst=1, fmt=5, full=1, cdp=1
                    put_u(1, 8); put_u(1, 8); put_u(1, 8)  # cp=1, tc=1, mc=1
                    put_u(0, 8)                            # 7 VUI flags + sps_ext=0
                    put_u(1, 1)                            # rbsp_stop_one_bit
                    rem = (8 - (len(bits) & 7)) & 7
                    if rem == t:
                        for _ in range(rem):
                            bits.append(0)
                        rbsp = bytearray()
                        for b_idx in range(0, len(bits), 8):
                            byte_val = 0
                            for k in range(8):
                                byte_val = (byte_val << 1) | bits[b_idx + k]
                            rbsp.append(byte_val)
                        ebsp = bytearray()
                        zeros = 0
                        for b in rbsp:
                            if zeros >= 2 and b <= 3:
                                ebsp.append(3)
                                zeros = 0
                            ebsp.append(b)
                            zeros = zeros + 1 if b == 0 else 0
                        return b"\x42\x01" + bytes(ebsp)
    raise RuntimeError(f"Could not construct SPS for t={t}")


def test_hvcc_vui_rewriter_all_8_bit_alignments_and_fail_closed():
    _, _, _, _, run_encode_and_mux = build_real_pipeline_emulator(patched=True)

    # Test all 8 stop-bit alignments t = 0..7 for BOTH S-Log2/3 (3 -> 2,2,1) and HLG (4 -> 9,18,1)!
    for t in range(8):
        sps_t = build_synthetic_sps_for_shift_t(t)
        vui_before = parse_hevc_sps_vui(sps_t)
        assert vui_before["trailing_zero_bits"] == t
        assert (vui_before["colour_primaries"], vui_before["transfer_characteristics"], vui_before["matrix_coeffs"]) == (1, 1, 1)

        annexb = b"\x00\x00\x00\x01" + STOCK_VPS_NAL + b"\x00\x00\x00\x01" + sps_t + b"\x00\x00\x00\x01" + STOCK_PPS_NAL
        for selector, exp_cp, exp_tc, exp_mc in ((3, 2, 2, 1), (4, 9, 18, 1)):
            hvcc_box, colr_box, _, _, _ = run_encode_and_mux(selector, annexb=annexb)
            sps_after = extract_sps_from_hvcc(hvcc_box[8:])
            assert len(sps_after) == len(sps_t)
            vui_after = parse_hevc_sps_vui(sps_after)
            assert vui_after["trailing_zero_bits"] == t
            assert (vui_after["colour_primaries"], vui_after["transfer_characteristics"],
                    vui_after["matrix_coeffs"], vui_after["video_full_range_flag"]) == (exp_cp, exp_tc, exp_mc, 1)
            assert colr_box == struct.pack(">I4s4s3HB", 19, b"colr", b"nclc", exp_cp, exp_tc, exp_mc, 0)

    # Fail-closed test 1: if SPS has custom/HLG VUI (9, 18, 9) instead of DRIMeV (1, 1, 1), it MUST NOT be altered!
    non_drimev_sps = bytearray(STOCK_SPS_NAL)
    non_drimev_sps[-4:-1] = bytes([9 << 1, 18 << 1, 9 << 1])
    annexb_custom = b"\x00\x00\x00\x01" + STOCK_VPS_NAL + b"\x00\x00\x00\x01" + bytes(non_drimev_sps) + b"\x00\x00\x00\x01" + STOCK_PPS_NAL
    hvcc_box, _, _, _, _ = run_encode_and_mux(3, annexb=annexb_custom)
    sps_untouched = extract_sps_from_hvcc(hvcc_box[8:])
    assert sps_untouched == bytes(non_drimev_sps)

    # Fail-closed test 2: directly exercise patch_hvcc_slog_vui (0x4f98c) against non-HEVC codec,
    # bad configurationVersion, and truncated hvcC / NALU bounds!
    mu, CORE_BASE, alloc, call_arm, _ = build_real_pipeline_emulator(patched=True)
    raw_hvcc = bytes.fromhex(
        "01016000000000000000000099f000fcfdf8f800000f03"
        "2000010018" + STOCK_VPS_NAL.hex()
        + "2100010025" + STOCK_SPS_NAL.hex()
        + "2200010009" + STOCK_PPS_NAL.hex()
    )
    assert len(raw_hvcc) == 108

    def invoke_vui_helper(hvcc_bytes: bytes, codec: int = 0x0B, color_range: int = 3, r5_status: int = 0) -> bytes:
        vinfo = alloc(0x40)
        write32(mu, vinfo + 0x04, codec)
        write32(mu, vinfo + 0x20, color_range)
        buf = alloc(len(hvcc_bytes) + 16)
        mu.mem_write(buf, hvcc_bytes)
        sp = SCRATCH + 0x180000
        write32(mu, sp + 0x7C, len(hvcc_bytes))
        mu.reg_write(UC_ARM_REG_CPSR, 0x13)
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_LR, RETURN_VA)
        mu.reg_write(UC_ARM_REG_R4, vinfo)
        mu.reg_write(UC_ARM_REG_R5, r5_status)
        mu.reg_write(UC_ARM_REG_R8, buf)
        mu.emu_start(CORE_BASE + 0x4F98C, RETURN_VA, count=50000)
        assert mu.reg_read(UC_ARM_REG_PC) == RETURN_VA
        assert mu.reg_read(UC_ARM_REG_R10) == len(hvcc_bytes)
        return bytes(mu.mem_read(buf, len(hvcc_bytes)))

    # Non-HEVC (AVC codec=4, MJPEG codec=8) -> 100% untouched even if selector==3
    assert invoke_vui_helper(raw_hvcc, codec=4, color_range=3) == raw_hvcc
    assert invoke_vui_helper(raw_hvcc, codec=8, color_range=3) == raw_hvcc
    # Bad configurationVersion=2 -> untouched
    bad_ver = b"\x02" + raw_hvcc[1:]
    assert invoke_vui_helper(bad_ver, codec=0x0B, color_range=3) == bad_ver
    # Truncated SPS (declared SPS length exceeds sl: 88 < 94) -> untouched, no out-of-bounds read/write
    trunc_sps = raw_hvcc[:-20]
    assert invoke_vui_helper(trunc_sps, codec=0x0B, color_range=3) == trunc_sps


def test_exact_surgical_byte_diffs_on_all_three_binaries():
    """Prove every single byte outside the declared patch windows is 100% untouched."""
    # 1. RTOS (0xd610 + 3*0x4c = 0xd6f4 .. 0xd610 + 5*0x4c = 0xd78c)
    rtos_orig = (PARENT / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin").read_bytes()
    rtos_new = (BUILD / "caf-hardware-slog-curve-rtos.bin").read_bytes()
    assert len(rtos_orig) == len(rtos_new)
    allowed_rtos = [
        (0xAEF4, 0xB100), (0xB8C4, 0xB8C8), (0xC194, 0xC198),
        (0xD6F4, 0xD78C), (0xD878, 0xD888), (0xE064, 0xE068),
        (0xE0F0, 0xE0F4), (0xE110, 0xE114), (0xE130, 0xE134),
        (0xE150, 0xE1E8), (0xE674, 0xE748), (0x3866E8, 0x3866EC),
    ]
    check = bytearray(rtos_new)
    for a, b in allowed_rtos:
        check[a:b] = rtos_orig[a:b]
    assert bytes(check) == rtos_orig

    # 2. di-camera-app
    app_orig = (SHIPPED / "di-camera-app").read_bytes()
    app_new = (BUILD / "di-camera-app-slog-color").read_bytes()
    assert len(app_orig) == len(app_new)
    allowed_app = [(0x178, 0x18C), (0x1F31AC, 0x1F31B0), (0x4C94B0, 0x4C94C0), (0x4C9768, 0x4C9800), (0x4C9808, 0x4C980C), (0x4C9814, 0x4C9818)]
    check_app = bytearray(app_new)
    for a, b in allowed_app:
        check_app[a:b] = app_orig[a:b]
    assert bytes(check_app) == app_orig

    # 3. libmmfcore.so
    core_orig = (SHIPPED / "libmmfcore.so").read_bytes()
    core_new = (BUILD / "libmmfcore-slog-color.so").read_bytes()
    assert len(core_orig) == len(core_new)
    allowed_core = [
        (0x64, 0x6C), (0x104, 0x118),
        (0x1A1DC, 0x1A1E0), (0x1A280, 0x1A284), (0x1A28C, 0x1A290), (0x1A2AC, 0x1A2B0),
        (0x22484, 0x22488), (0x2252C, 0x22530), (0x22538, 0x2253C), (0x2256C, 0x22570),
        (0x37F24, 0x37F28), (0x3E2A0, 0x3E2A4), (0x4F944, 0x4FB60),
    ]
    check_core = bytearray(core_new)
    for a, b in allowed_core:
        check_core[a:b] = core_orig[a:b]
    assert bytes(check_core) == core_orig


# ---------------------------------------------------------------------------
# 3. RTOS 0x80392868 Tone-Curve & Sub-Black Clamp Verification in Unicorn A32
# ---------------------------------------------------------------------------

def sony_ideal_cv10(mode: int, sx: float) -> float:
    scene_max = (0.18 * 16383.0 / 1169.0) * 8.0
    r = scene_max * (sx / 16383.0)
    if mode == 3:
        scaled = r / 0.9 * 155.0 / 219.0
        sig = 0.432699 * math.log10(scaled + 0.037584) + 0.616596 + 0.03
        v = 64.0 + 876.0 * sig
    elif mode == 4:
        v = (420.0 + math.log10((r + 0.01) / 0.19) * 261.5) if r >= 0.01125 else (
            r * (171.2102946929 - 95.0) / 0.01125 + 95.0
        )
    elif mode == 5:
        hlg_max = ((0.38 * 0.38) / 3.0) * 16383.0 / (1169.0 / 2.0)
        e = hlg_max * (sx / 16383.0)
        ep = math.sqrt(3.0 * e) if e <= 1.0 / 12.0 else (0.17883277 * math.log(12.0 * e - 0.28466892) + 0.55991073)
        v = 64.0 + 876.0 * ep
    else:
        raise ValueError(mode)
    return max(0.0, min(1023.0, v))


def decode_and_eval_half(blk: bytes):
    assert len(blk) == 216
    X = [struct.unpack_from("<H", blk, 2 * i)[0] & 0x7FFF for i in range(22)]
    X = [x - 0x8000 if x & 0x4000 else x for x in X]
    Y = [struct.unpack_from("<H", blk, 0x2C + 2 * i)[0] & 0x7FF for i in range(22)]
    Y = [y - 0x800 if y & 0x400 else y for y in Y]
    A = [struct.unpack_from("<H", blk, 0x58 + 2 * i)[0] for i in range(21)]
    B_raw = [struct.unpack_from("<H", blk, 0x82 + 2 * i)[0] for i in range(21)]
    B = [((rb >> 13) & 7, (rb & 0x1FFF) - 0x2000 if (rb & 0x1000) else (rb & 0x1FFF)) for rb in B_raw]
    C = [struct.unpack_from("<H", blk, 0xAC + 2 * i)[0] for i in range(21)]
    assert C == [0] * 21

    def ev(sx: float) -> float:
        if sx <= X[0]:
            return float(Y[0])
        if sx >= X[-1]:
            return float(Y[-1])
        seg = 0
        while seg < 20 and sx >= X[seg + 1]:
            seg += 1
        dx = sx - X[seg]
        es, mt = B[seg]
        y = Y[seg] + (A[seg] * dx) / 4096.0 + (mt * dx * dx * (1 << (2 * es))) / 16777216.0
        return max(0.0, min(1023.0, y))

    return {"X": X, "Y": Y, "A": A, "B": B}, ev


def run_rtos_lut_builder(rtos_bytes: bytes) -> dict:
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    _UC_KEEPALIVE.append(mu)
    mu.mem_map(0x80000000, 0x03000000)
    mu.mem_write(0x80000000, rtos_bytes)
    mu.mem_map(0x90000000, 0x00100000)
    mu.mem_map(SCRATCH, 0x00100000)

    ERRNO_ADDR = SCRATCH + 0x300
    IQ_GET = SCRATCH + 0x200
    IQ_OBJ = SCRATCH + 0x1000
    IQ_VTBL = SCRATCH + 0x1800
    TC_OBJ = SCRATCH + 0x2000
    FRAME = SCRATCH + 0x4000
    TARGET = SCRATCH + 0x4400
    heap_cur = [0x90000000]
    st = {"mode": 0, "recording": 1, "app_mode": 22, "lum": 2, "mbl": 0, "last_tc": None}

    write32(mu, IQ_VTBL + 0x10, IQ_GET)
    write32(mu, IQ_OBJ, IQ_VTBL)
    write32(mu, IQ_GET, 0xE12FFF1E)

    def hook_rtos(m, address, _size, _ud):
        if address == 0x802C3458:
            m.reg_write(UC_ARM_REG_R0, IQ_OBJ)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0x8053C1D4:
            m.reg_write(UC_ARM_REG_R0, ERRNO_ADDR)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == IQ_GET:
            iq_id = m.reg_read(UC_ARM_REG_R1)
            out_p = m.reg_read(UC_ARM_REG_R2)
            val = {0xB4: st["mode"], 0x76: st["recording"], 0x6F: st["app_mode"],
                   0xB6: st["lum"], 0xB5: st["mbl"] & 0xFFFFFFFF}.get(iq_id, 0)
            write32(m, out_p, val)
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0x804F3D90:
            n = m.reg_read(UC_ARM_REG_R0)
            p = heap_cur[0]
            heap_cur[0] = (p + n + 15) & ~15
            m.mem_write(p, b"\x00" * n)
            m.reg_write(UC_ARM_REG_R0, p)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address in (0x804F56EC, 0x8038A4CC, 0x80011E70, 0x802A12F8, 0x8004175C, 0x80146888, 0x80146820):
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))
        elif address == 0x801740A4:
            st["last_tc"] = bytes(m.mem_read(m.reg_read(UC_ARM_REG_R1), 432))
            m.reg_write(UC_ARM_REG_R0, 1)
            m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook_rtos)

    def call_rtos(fn, r0=0, r1=0):
        mu.reg_write(UC_ARM_REG_CPSR, 0x13)
        mu.reg_write(UC_ARM_REG_SP, SCRATCH + 0x80000)
        mu.reg_write(UC_ARM_REG_LR, RETURN_VA)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.emu_start(fn, RETURN_VA, count=500000)
        assert mu.reg_read(UC_ARM_REG_PC) == RETURN_VA
        return mu.reg_read(UC_ARM_REG_R0)

    call_rtos(0x803909AC, TC_OBJ)
    mu.mem_write(TC_OBJ + 8, struct.pack("<II", FRAME, TARGET))
    mu.mem_write(FRAME + 0x3C, struct.pack("<i", 197))

    outputs = {}
    for mode in range(6):
        st["mode"] = mode
        st["last_tc"] = None
        write32(mu, IQ_OBJ + 0x2D4, mode)
        key = call_rtos(0x80390580, TC_OBJ, FRAME)
        mu.mem_write(SCRATCH + 0x7F000, b"\x00" * 0x1000)
        rc = call_rtos(0x80392868, TC_OBJ, key)
        assert rc == 0 and st["last_tc"] is not None
        outputs[mode] = st["last_tc"]
    return outputs


def test_rtos_slog_curves_and_dual_half_subblack():
    before_rtos = (PARENT / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin").read_bytes()
    after_rtos = (BUILD / "caf-hardware-slog-curve-rtos.bin").read_bytes()

    tc_before = run_rtos_lut_builder(before_rtos)
    tc_after = run_rtos_lut_builder(after_rtos)

    # 1. Stock Movie modes 0 (Normal), 1 (Vivid), 2 (Gamma DR) are 100% bit-for-bit identical!
    for m in (0, 1, 2):
        assert tc_after[m] == tc_before[m], f"Stock mode {m} changed!"

    # 2. Verify baseline defects reproduced & patched fixes proven:
    report = {"modes": {}}
    for mode, name, floor_cv10 in [(3, "S-Log2", 90.0), (4, "S-Log3", 95.0), (5, "HLG", 64.0)]:
        b_low, b_high = tc_before[mode][:216], tc_before[mode][216:]
        a_low, a_high = tc_after[mode][:216], tc_after[mode][216:]

        # Baseline had high-half sub-black corruption from 0x8000b8c4 -> 0x80392a00!
        assert b_low != b_high
        # Patched has 100% byte-identical 216B halves!
        assert a_low == a_high

        b_dec_l, b_ev_l = decode_and_eval_half(b_low)
        b_dec_h, _ = decode_and_eval_half(b_high)
        a_dec_l, a_ev_l = decode_and_eval_half(a_low)
        a_dec_h, a_ev_h = decode_and_eval_half(a_high)

        # Evaluate across all 16,384 coordinates
        b_worst = max((abs(b_ev_l(sx) - sony_ideal_cv10(mode, sx)), sx) for sx in range(16384))
        a_worst = (0.0, 0)
        sq = 0.0
        prev = -1.0
        for sx in range(16384):
            # Exclude sx=16383 endpoint snap of 0.009 CV10 on S-Log3 segment 20? Check monotonicity with 0.02 CV10 tolerance or exact!
            val = a_ev_l(sx)
            if mode == 3:
                assert val + 1e-6 >= prev
            else:
                assert val + 0.02 >= prev
            prev = val
            err = abs(val - sony_ideal_cv10(mode, sx))
            sq += err * err
            if err > a_worst[0]:
                a_worst = (err, sx)
        rms = math.sqrt(sq / 16384.0)

        if mode in (3, 4):
            # Both halves strictly clamped at floor_cv10 across all sub-black sx in [-1024..0]
            for sx in range(-1024, 1):
                assert a_ev_l(sx) == floor_cv10
                assert a_ev_h(sx) == floor_cv10

            gray_sx = 1169.0 / 8.0
            white90_sx = 730.625
            black_val = a_ev_l(0.0)
            gray_val = a_ev_l(gray_sx)
            white_val = a_ev_l(white90_sx)
            assert abs(black_val - sony_ideal_cv10(mode, 0.0)) < 0.35
            assert abs(gray_val - sony_ideal_cv10(mode, gray_sx)) < 0.45
            assert abs(white_val - sony_ideal_cv10(mode, white90_sx)) < 0.35
            # Max error across ALL 0..16383 reduced below 0.50 CV10!
            assert b_worst[0] > 3.0
            assert a_worst[0] < 0.50
        else:
            # HLG low-half is 100% bit-for-bit unchanged; high-half now matches low-half!
            assert a_low == b_low
            assert a_high == b_low

        report["modes"][name] = {
            "before_halves_identical": b_low == b_high,
            "before_high_half_Y_subblack": b_dec_h["Y"][:4],
            "before_max_err_cv10": round(b_worst[0], 4),
            "before_max_err_at_sx": b_worst[1],
            "after_halves_identical": a_low == a_high,
            "after_both_halves_Y_subblack": a_dec_l["Y"][:4],
            "after_X": a_dec_l["X"],
            "after_Y": a_dec_l["Y"],
            "after_max_err_cv10": round(a_worst[0], 4),
            "after_max_err_at_sx": a_worst[1],
            "after_rms_err_cv10": round(rms, 4),
            "black_cv10": round(a_ev_l(0.0), 4),
            "gray18_cv10": round(a_ev_l(1169.0 / (8.0 if mode in (3, 4) else 2.0)), 4),
            "white90_cv10": round(a_ev_l(730.625), 4) if mode in (3, 4) else None,
            "clip_16383_cv10": round(a_ev_l(16383.0), 4),
        }

    (EVIDENCE / "slog-curve-and-signaling-verification.json").write_text(
        json.dumps({
            "status": "PASS",
            "hevc_vui_slog2_slog3": {"colour_primaries": 2, "transfer_characteristics": 2, "matrix_coeffs": 1, "video_full_range_flag": 1},
            "mp4_colr_slog2_slog3": "nclc(2, 2, 1)",
            "hevc_vui_hlg": {"colour_primaries": 9, "transfer_characteristics": 18, "matrix_coeffs": 1, "video_full_range_flag": 1},
            "mp4_colr_hlg": "nclc(9, 18, 1)",
            "hevc_vui_original": {"colour_primaries": 1, "transfer_characteristics": 1, "matrix_coeffs": 1, "video_full_range_flag": 1},
            "mp4_colr_original": {"selector_0": "nclc(1, 1, 1)", "selector_1": "nclc(1, 1, 7)", "selector_2": "nclc(1, 1, 6)"},
            "tone_curve_audit": report,
        }, indent=2) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 4. R23 Color Accuracy & Chroma Banding Fixes (4-Ch OOC, Exact CCSums=128, Exact BT.709 R2Y)
# ---------------------------------------------------------------------------

RW_DELTA = 0x80893F00


def _make_color_pipeline_emulator(rtos_bytes: bytes):
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    _UC_KEEPALIVE.append(mu)
    mu.mem_map(0x80000000, 0x03000000)
    mu.mem_write(0x80000000, rtos_bytes)
    mu.mem_write(0x81000000, rtos_bytes[0x81000000 - RW_DELTA:])
    mu.mem_protect(0x80000000, 0x01000000, UC_PROT_READ | UC_PROT_EXEC)
    mu.mem_map(0x20800000, 0x00010000)

    IQ_GUARD = 0x81B37D10
    IQ = 0x81B37D14
    STOP = 0x82E00000
    SP_TOP = 0x82F00000

    def call_fn(va, r0=0, r1=0, r2=0):
        mu.reg_write(UC_ARM_REG_CPSR, 0x600001D3)
        mu.reg_write(UC_ARM_REG_SP, SP_TOP)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_R2, r2)
        mu.emu_start(va, STOP, count=500000)
        assert mu.reg_read(UC_ARM_REG_PC) == STOP
        return mu.reg_read(UC_ARM_REG_R0)

    call_fn(0x802C33C4, IQ)
    write32(mu, IQ_GUARD, 1)
    call_fn(0x803879F4, 0x81D68B2C)
    write32(mu, 0x81D68AF8 + 0x30, 1)

    def set_iq(idx: int, val: int):
        write32(mu, IQ + 4 + 4 * idx, val)

    return mu, call_fn, set_iq


def test_rtos_cc_gamut_preserves_exact_128_row_sums_across_all_illuminants():
    """SAM_2198 pink-white vs green-shadow fix: cc_gamut_apply must keep every CC row sum == 128 across all AWB matrices."""
    rtos_bytes = (BUILD / "caf-hardware-slog-curve-rtos.bin").read_bytes()
    mu, call_fn, set_iq = _make_color_pipeline_emulator(rtos_bytes)
    OUT = 0x82D00000

    # Test default stock CC + tungsten + daylight + fluorescent AWB CC matrices (each row sums to 128)
    awb_matrices = [
        ((219, -72, -19), (-14, 147, -5), (6, -36, 158)),     # Stock default
        ((182, -45, -9), (-22, 162, -12), (4, -68, 192)),     # Warm tungsten 2850K
        ((238, -89, -21), (-10, 143, -5), (9, -29, 148)),     # Cool daylight 6500K
        ((204, -63, -13), (-19, 155, -8), (-3, -44, 175)),    # Office LED / fluorescent
    ]

    for m0, m1, m2 in awb_matrices:
        packed = struct.pack("<9h", *m0, *m1, *m2)
        for off in (4, 22, 40):
            mu.mem_write(0x81D68B2C + off, packed)

        for app_mode, is_rec in ((22, 0), (22, 1), (2, 1)):
            for gamma in (0, 3, 4, 5):
                set_iq(0x6F, app_mode)
                set_iq(0x76, is_rec)
                set_iq(0xB4, gamma)
                set_iq(0x4F, 0)
                set_iq(0x51, 0x080000FF)
                set_iq(0x52, 0x080000FF)
                set_iq(0x53, 0x080000FF)

                # Movie CC builder (0x80386090)
                mu.mem_write(OUT, b"\x00" * 256)
                call_fn(0x80386090, OUT)
                for m_off in (16, 34, 52):
                    cc = struct.unpack("<9h", bytes(mu.mem_read(OUT + m_off, 18)))
                    sums = [sum(cc[i:i + 3]) for i in (0, 3, 6)]
                    assert sums == [128, 128, 128], f"Movie CC+{m_off} gamma={gamma}: {cc} sums={sums}"
                    if gamma == 0:
                        assert cc == (*m0, *m1, *m2)

                # Liveview CC builder (0x80385374 -> test via 0x80385370 entry if present or check 0x8000e0c0 directly)
                # Also verify Photo Standby (app_mode=2, is_rec=0) keeps 100% stock CC even if Movie Gamma==3!
                if (app_mode, is_rec, gamma) == (2, 1, 3):
                    set_iq(0x76, 0)
                    mu.mem_write(OUT, b"\x00" * 256)
                    call_fn(0x80386090, OUT)
                    assert struct.unpack("<9h", bytes(mu.mem_read(OUT + 16, 18))) == (*m0, *m1, *m2)


def test_rtos_movie_r2y_uses_exact_unboosted_bt709_for_slog_hlg_and_preserves_original():
    """SAM_2198 S-Gamut color-fidelity fix: Movie R2Y must emit exact ITU-R BT.709 [-29,-99,128; 128,-116,-12] for S-Log2/3/HLG."""
    rtos_bytes = (BUILD / "caf-hardware-slog-curve-rtos.bin").read_bytes()
    mu, call_fn, set_iq = _make_color_pipeline_emulator(rtos_bytes)
    OUT = 0x82D00000

    for gamma in range(6):
        set_iq(0x6F, 22)
        set_iq(0x76, 1)
        set_iq(0xB4, gamma)
        set_iq(0xA5, 0)          # Normal shooting (Smart Filter Off)
        set_iq(0x4F, 0)
        set_iq(0x54, 0x000FD80A) # Hue = 0 deg
        set_iq(0x55, 0x000FD80A) # Saturation = 0 (1.0x)
        set_iq(0xB6, 0)          # 0..255 Full Range
        set_iq(0x78, 0)
        mu.mem_write(OUT, b"\x00" * 256)
        call_fn(0x80386560, OUT)
        r2y = struct.unpack("<9h", bytes(mu.mem_read(OUT + 70, 18)))
        rows = [r2y[0:3], r2y[3:6], r2y[6:9]]
        if gamma in (0, 1, 2):
            # Stock Original / Vivid / Gamma DR preserve Samsung's 1.12x consumer chroma matrix verbatim
            assert rows == [(54, 183, 19), (-32, -111, 143), (142, -130, -12)]
        else:
            # S-Log2 (3), S-Log3 (4), HLG (5) use exact unboosted ITU-R BT.709 Full-Range R2Y
            assert rows == [(54, 183, 19), (-29, -99, 128), (128, -116, -12)], f"gamma={gamma}: {rows}"


def test_rtos_uhd_movie_per_channel_ooc_eliminates_shadow_green_cast_and_preserves_original():
    """SAM_2198 / clip_400 & clip_388 root-cause fix: 0x8000c194 must program per-Bayer-channel OBD into 0x20800504/508."""
    rtos_bytes = (BUILD / "caf-hardware-slog-curve-rtos.bin").read_bytes()
    mu, call_fn, set_iq = _make_color_pipeline_emulator(rtos_bytes)

    PP_OBJ = 0x81D68D00
    sbrk_base, sbrk_end = struct.unpack_from("<2I", rtos_bytes, 0x11DA4)
    assert (sbrk_base, sbrk_end) == (0x81DC2F40, 0x81DC6F40)
    sbrk_before = bytes(mu.mem_read(sbrk_base, sbrk_end - sbrk_base))

    # Seed Samsung's scalar 8-entry OB ring with 2024 (matching clip_400 SAM_2198 scalar average)
    for k in range(8):
        write32(mu, 0x8116A494 + 4 * k, 2024)

    # 1. Original (gamma=0): must preserve exact stock 0x8038eca8(r4, 3) scalar OOC (2024, 2024)
    set_iq(0x6F, 22); set_iq(0x76, 1); set_iq(0xB4, 0)
    mu.mem_write(PP_OBJ + 0x8DC, b"\x00" * 16)
    write32(mu, 0x20800420, (2022 << 16) | 2023)
    write32(mu, 0x20800424, (2030 << 16) | 2030)
    write32(mu, 0x20800504, 0)
    write32(mu, 0x20800508, 0)
    ret = call_fn(0x8000C194, PP_OBJ, 3)
    assert ret == 2024
    assert read32(mu, 0x20800504) == ((2024 << 16) | 2024)
    assert read32(mu, 0x20800508) == ((2024 << 16) | 2024)

    # 2. Frame-0 unlatched OBD=(0,0) (real clip_399 tick 0 edge case!) in S-Log2/3/HLG:
    #    Even if scalar ring is completely cold (0), must clamp fallback to safe 2024 instead of 0!
    OOC_BSS = 0x813C9048
    for gamma in (3, 4, 5):
        set_iq(0x6F, 22); set_iq(0x76, 1); set_iq(0xB4, gamma)
        mu.mem_write(OOC_BSS, b"\x00" * 16)
        stock_photo_ob = struct.pack("<4I", 2015, 2016, 2025, 2026)
        mu.mem_write(PP_OBJ + 0x8DC, stock_photo_ob)

        # Cold ring (0) + OBD=(0,0) + OOC=(0,0) -> safe 2024 fallback & OOC control enabled!
        for k in range(8):
            write32(mu, 0x8116A494 + 4 * k, 0)
        write32(mu, 0x20800420, 0)
        write32(mu, 0x20800424, 0)
        write32(mu, 0x20800500, 0)
        write32(mu, 0x20800504, 0)
        write32(mu, 0x20800508, 0)
        ret_cold = call_fn(0x8000C194, PP_OBJ, 3)
        assert ret_cold == 0
        assert read32(mu, 0x20800504) == ((2024 << 16) | 2024)
        assert read32(mu, 0x20800508) == ((2024 << 16) | 2024)
        assert (read32(mu, 0x20800500) & 0x01030100) == 0x01020000

        # Seed scalar ring to 2020 and verify valid scalar ring is used when OOC invalid
        for k in range(8):
            write32(mu, 0x8116A494 + 4 * k, 2020)
        write32(mu, 0x20800500, 0)
        write32(mu, 0x20800504, 0)
        write32(mu, 0x20800508, 0)
        ret0 = call_fn(0x8000C194, PP_OBJ, 3)
        assert ret0 == 2020
        assert read32(mu, 0x20800504) == ((2020 << 16) | 2020)
        assert (read32(mu, 0x20800500) & 0x01030100) == 0x01020000
        for k in range(8):
            write32(mu, 0x8116A494 + 4 * k, 2024)

        # Frame 1: real clip_400 (SAM_2198) OBD420=(2022, 2023), OBD424=(2030, 2030) -> must immediately lock 4-ch!
        write32(mu, 0x20800420, (2022 << 16) | 2023)
        write32(mu, 0x20800424, (2030 << 16) | 2030)
        ret1 = call_fn(0x8000C194, PP_OBJ, 3)
        assert ret1 == 2024
        assert read32(mu, 0x20800504) == ((2022 << 16) | 2023), f"gamma={gamma} 504={read32(mu, 0x20800504):#x}"
        assert read32(mu, 0x20800508) == ((2030 << 16) | 2030), f"gamma={gamma} 508={read32(mu, 0x20800508):#x}"
        assert (read32(mu, 0x20800500) & 0x01030100) == 0x01020000

        # If OOC control register 0x20800500 was cleared externally while 0x504/508 stayed valid,
        # BOTH steady-state and unlatched OBD=(0,0) paths must re-enable 0x20800500!
        write32(mu, 0x20800500, 0)
        call_fn(0x8000C194, PP_OBJ, 3)
        assert (read32(mu, 0x20800500) & 0x01030100) == 0x01020000
        write32(mu, 0x20800500, 0)
        write32(mu, 0x20800420, 0)
        write32(mu, 0x20800424, 0)
        call_fn(0x8000C194, PP_OBJ, 3)
        assert (read32(mu, 0x20800500) & 0x01030100) == 0x01020000
        assert read32(mu, 0x20800504) == ((2022 << 16) | 2023)

        # Steady-state +-1 ADU jitter (2021,2024 / 2031,2029) must NOT chatter/rewrite OOC MMIO registers!
        ooc_mmio_writes = []
        h_id = mu.hook_add(
            UC_HOOK_MEM_WRITE,
            lambda m, access, addr, sz, val, ud: ooc_mmio_writes.append((addr, val)),
            begin=0x20800500,
            end=0x2080050B,
        )
        try:
            write32(mu, 0x20800420, (2021 << 16) | 2024)
            write32(mu, 0x20800424, (2031 << 16) | 2029)
            call_fn(0x8000C194, PP_OBJ, 3)
            assert ooc_mmio_writes == [], f"Unexpected OOC MMIO chatter on +-1 ADU jitter for gamma={gamma}: {ooc_mmio_writes}"

            # Gradual +6 ADU thermal drift (2022->2028) converges smoothly via 8-frame Q4 IIR without >=16 jump
            write32(mu, 0x20800420, (2028 << 16) | 2023)
            write32(mu, 0x20800424, (2030 << 16) | 2030)
            for _ in range(20):
                call_fn(0x8000C194, PP_OBJ, 3)
            assert (read32(mu, 0x20800504) >> 16) == 2028
            ooc_mmio_writes.clear()

            # Large ISO shift (clip_388 ISO 5868 -> clip_392: OBD jumps from 2028 to 1973/2005, >=16 ADU) re-seeds in 1 frame!
            write32(mu, 0x20800420, (1973 << 16) | 1980)
            write32(mu, 0x20800424, (2006 << 16) | 2002)
            call_fn(0x8000C194, PP_OBJ, 3)
            assert [addr for addr, _ in ooc_mmio_writes] == [0x20800504, 0x20800508, 0x20800500]
            assert read32(mu, 0x20800504) == ((1973 << 16) | 1980)
            assert read32(mu, 0x20800508) == ((2006 << 16) | 2002)

            # Verify [PP_OBJ + 0x8dc..0x8e8] was 100% UNTOUCHED so switching back to Photo/FHD cmd=5 programs exact stock OB!
            assert bytes(mu.mem_read(PP_OBJ + 0x8DC, 16)) == stock_photo_ob
            call_fn(0x8038ECA8, PP_OBJ, 5)
            assert read32(mu, 0x20800504) == ((2015 << 16) | 2016)
            assert read32(mu, 0x20800508) == ((2025 << 16) | 2026)
        finally:
            mu.hook_del(h_id)

    assert bytes(mu.mem_read(sbrk_base, sbrk_end - sbrk_base)) == sbrk_before


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-p", "no:faulthandler", "-v", str(Path(__file__).resolve())]))

