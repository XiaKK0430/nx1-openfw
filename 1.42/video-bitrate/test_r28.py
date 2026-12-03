"""Unicorn ARMv7-A / Thumb-2 + Cortex-M4 tests for NX1 v1.42 R28 (+50% bitrates + Log HEVC tuning)."""
from __future__ import annotations

import os
from pathlib import Path
import struct

import pytest
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2, UC_ARM_REG_CPSR, UC_ARM_REG_FPEXC, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)


def _enable_vfp(mu: Uc) -> None:
    cpsr = mu.reg_read(UC_ARM_REG_C1_C0_2)
    mu.reg_write(UC_ARM_REG_C1_C0_2, cpsr | (0xF << 20))
    mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)


def _load_elf_so(mu: Uc, data: bytes, base: int) -> None:
    e_phoff, e_shoff = struct.unpack_from("<II", data, 28)
    e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHHHH", data, 42)
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _, p_filesz, p_memsz = struct.unpack_from("<6I", data, e_phoff + i * e_phentsize)
        if p_type == 1:
            mu.mem_write(base + p_vaddr, data[p_off:p_off + p_filesz])
            if p_memsz > p_filesz:
                mu.mem_write(base + p_vaddr + p_filesz, bytes(p_memsz - p_filesz))

    shstr_off, shstr_sz = struct.unpack_from("<II", data, e_shoff + e_shstrndx * e_shentsize + 16)
    shstr = data[shstr_off:shstr_off + shstr_sz]
    secs = {}
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name, _, _, _, sh_off, sh_sz, sh_link, _, _, sh_entsize = struct.unpack_from("<10I", data, off)
        name = shstr[sh_name:shstr.index(0, sh_name)].decode()
        secs[name] = (sh_off, sh_sz, sh_link, sh_entsize)
    dynsym_off, _, _, dynsym_es = secs[".dynsym"]
    for rname in (".rel.dyn", ".rel.plt"):
        if rname not in secs:
            continue
        roff, rsz, _, res = secs[rname]
        for a in range(roff, roff + rsz, res):
            r_offset, r_info = struct.unpack_from("<II", data, a)
            rt, rs = r_info & 0xFF, r_info >> 8
            if rt == 23:
                val, = struct.unpack_from("<I", mu.mem_read(base + r_offset, 4))
                mu.mem_write(base + r_offset, struct.pack("<I", base + val))
            elif rt in (21, 22):
                st_val, = struct.unpack_from("<I", data, dynsym_off + rs * dynsym_es + 4)
                if st_val:
                    mu.mem_write(base + r_offset, struct.pack("<I", base + st_val))


def _make_mmutil_vm(data: bytes):
    BASE = 0x10000
    STOP = 0x20000
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0x0, 0x100000)
    _load_elf_so(mu, data, BASE)
    mu.mem_write(BASE + 0x66C, struct.pack("<I", 0xE12FFF1E))
    _enable_vfp(mu)

    def bitrate(size: int, fps: int, qual: int, user_mode: int = 0) -> int:
        mu.reg_write(UC_ARM_REG_SP, 0x80000)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.reg_write(UC_ARM_REG_R0, user_mode)
        mu.emu_start((BASE + 0x700) | 1, STOP)
        mu.reg_write(UC_ARM_REG_SP, 0x80000)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.reg_write(UC_ARM_REG_R0, size)
        mu.reg_write(UC_ARM_REG_R1, fps)
        mu.reg_write(UC_ARM_REG_R2, qual)
        mu.emu_start((BASE + 0x7A4) | 1, STOP)
        return mu.reg_read(UC_ARM_REG_R0)

    def record_time(free_bytes: int, video_bps: int, audio_bps: int) -> int:
        mu.reg_write(UC_ARM_REG_SP, 0x80000)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.reg_write(UC_ARM_REG_R0, free_bytes & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_R1, (free_bytes >> 32) & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_R2, video_bps)
        mu.reg_write(UC_ARM_REG_R3, audio_bps)
        mu.emu_start((BASE + 0x710) | 1, STOP)
        return mu.reg_read(UC_ARM_REG_R0)

    def audio_setting(qual: int) -> tuple[int, int]:
        sr_p, br_p = 0x70000, 0x70004
        mu.reg_write(UC_ARM_REG_SP, 0x80000)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.reg_write(UC_ARM_REG_R0, qual)
        mu.reg_write(UC_ARM_REG_R1, sr_p)
        mu.reg_write(UC_ARM_REG_R2, br_p)
        mu.emu_start((BASE + 0xA98) | 1, STOP)
        return struct.unpack("<II", bytes(mu.mem_read(sr_p, 8)))

    return bitrate, record_time, audio_setting


@pytest.fixture(scope="module")
def paths():
    root = Path(os.environ["NX1_SOURCE_ROOT"])
    cand = Path(os.environ["NX1_R28_BUILD_DIR"])
    stock_util = root / "video-controls-142-20261118" / "evidence" / "shipped-54579032" / "libmmutil_movie.so.0"
    stock_mods = root / "nx1-slog-signaling-and-curve-142-20261119" / "evidence" / "libmmfmodules.so"
    r27_core = root / "nx1-unified-r6-142-20261119" / "build" / "r27" / "libmmfcore.so"
    return {
        "root": root,
        "cand": cand,
        "stock_util": stock_util,
        "stock_mods": stock_mods,
        "r27_core": r27_core,
        "cand_util": cand / "libmmutil_movie.so.0" if (cand / "libmmutil_movie.so.0").exists() else stock_util,
        "cand_mods": cand / "libmmfmodules.so" if (cand / "libmmfmodules.so").exists() else stock_mods,
        "cand_core": cand / "libmmfcore.so" if (cand / "libmmfcore.so").exists() else r27_core,
    }


def test_all_video_formats_and_qualities_scale_bitrate_by_exact_50_percent(paths):
    stock_br, stock_rt, stock_aud = _make_mmutil_vm(paths["stock_util"].read_bytes())
    cand_br, cand_rt, cand_aud = _make_mmutil_vm(paths["cand_util"].read_bytes())

    checked = 0
    for user_mode in (0, 1):
        for sz in range(8):
            for fps in (15, 24, 25, 30, 50, 60, 120, 23976, 29970, 59940, 119880):
                for qual in (1, 2, 3):
                    old = stock_br(sz, fps, qual, user_mode)
                    new = cand_br(sz, fps, qual, user_mode)
                    assert new == (old * 3) // 2, (
                        f"user_mode={user_mode} sz={sz} fps={fps} qual={qual}: {new} != 1.5*{old}"
                    )
                    assert new % 100_000 == 0
                    assert 0 < new <= 120_000_000
                    checked += 1
    assert checked == 2 * 8 * 11 * 3

    assert cand_br(6, 30, 3, 0) == 120_000_000
    assert cand_br(6, 30, 2, 0) == 75_000_000
    assert cand_br(6, 30, 1, 0) == 48_000_000
    assert cand_br(7, 24, 3, 0) == 120_000_000
    assert cand_br(4, 30, 3, 0) == 90_000_000
    assert cand_br(4, 60, 3, 0) == 120_000_000
    assert cand_br(4, 60, 2, 0) == 55_500_000
    assert cand_br(3, 60, 2, 0) == 28_500_000
    assert cand_br(1, 30, 2, 0) == 6_000_000

    t64_old = stock_rt(64 * 1024**3, 80_000_000, 192_000)
    t64_new = cand_rt(64 * 1024**3, 120_000_000, 192_000)
    assert 4400 < t64_new < 4700 and t64_new < t64_old
    t4_new = cand_rt(4 * 1024**3, 120_000_000, 192_000)
    assert 250 < t4_new < 300

    for q in (0, 1, 2, 3, 0x20):
        assert cand_aud(q) == stock_aud(q)


def _run_hevc_pipeline(core_bytes: bytes, mods_bytes: bytes, *, width: int, height: int,
                       fps: float, bitrate: int, color_range: int,
                       force_gop_type: int | None = None,
                       media_input_mode: int = 0) -> dict:
    CORE_BASE = 0x100000
    MODS_BASE = 0x200000
    HEAP_BASE = 0x300000
    STOP = 0x00090000

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00080000, 0x00080000)
    mu.mem_map(CORE_BASE, 0x00100000)
    mu.mem_map(MODS_BASE, 0x00100000)
    mu.mem_map(HEAP_BASE, 0x00100000)
    _load_elf_so(mu, core_bytes, CORE_BASE)
    _load_elf_so(mu, mods_bytes, MODS_BASE)
    _enable_vfp(mu)

    CORE_OBJ = HEAP_BASE + 0x1000
    MODS_OBJ = HEAP_BASE + 0x2000
    MODS_VTBL = HEAP_BASE + 0x2800
    OUT_PORT = HEAP_BASE + 0x3000
    OUT_VTBL = HEAP_BASE + 0x3400
    MEDIA_INFO = HEAP_BASE + 0x4000
    EXTRA_BUF = HEAP_BASE + 0x5000
    ADDR_BASE = HEAP_BASE + 0x6000
    NEW_POOL = [HEAP_BASE + 0x10000]

    mu.mem_write(MODS_VTBL + 0x0C, struct.pack("<I", MODS_BASE + 0x2DA10))
    mu.mem_write(MODS_OBJ, struct.pack("<I", MODS_VTBL))
    mu.mem_write(MODS_OBJ + 0x54, struct.pack("<I", 42))
    mu.mem_write(MODS_OBJ + 0x58, struct.pack("<I", 0))
    mu.mem_write(MODS_OBJ + 0x108, struct.pack("<I", ADDR_BASE))
    mu.mem_write(MODS_OBJ + 0x168, struct.pack("<I", 0xCAFE0000))

    PORTS_ARR = HEAP_BASE + 0x3800
    mu.mem_write(PORTS_ARR + 0x0C, struct.pack("<I", OUT_PORT))
    mu.mem_write(CORE_OBJ + 0x28, struct.pack("<I", PORTS_ARR))
    mu.mem_write(CORE_OBJ + 0x54, struct.pack("<I", MODS_OBJ))
    mu.mem_write(CORE_OBJ + 0x80, struct.pack("<I", 0x0B))
    mu.mem_write(CORE_OBJ + 0x84, struct.pack("<I", bitrate))
    mu.mem_write(CORE_OBJ + 0xDC, struct.pack("<I", 1))
    mu.mem_write(CORE_OBJ + 0xE0, struct.pack("<I", 1))
    mu.mem_write(CORE_OBJ + 0xE4, struct.pack("<I", 1))
    mu.mem_write(CORE_OBJ + 0xE8, struct.pack("<I", 0))

    mu.mem_write(MEDIA_INFO + 0x04, struct.pack("<I", 1))
    mu.mem_write(MEDIA_INFO + 0x08, struct.pack("<II", width, height))
    mu.mem_write(MEDIA_INFO + 0x10, struct.pack("<f", fps))
    mu.mem_write(MEDIA_INFO + 0x14, struct.pack("<I", media_input_mode))
    mu.mem_write(MEDIA_INFO + 0x20, struct.pack("<I", color_range))

    GET_BUF_STUB = 0x00081000
    PUSH_BUF_STUB = 0x00081010
    mu.mem_write(OUT_VTBL + 0x10, struct.pack("<I", GET_BUF_STUB))
    mu.mem_write(OUT_VTBL + 0x1C, struct.pack("<I", PUSH_BUF_STUB))
    mu.mem_write(OUT_PORT, struct.pack("<I", OUT_VTBL))
    mu.mem_write(GET_BUF_STUB, struct.pack("<I", 0xE12FFF1E))
    mu.mem_write(PUSH_BUF_STUB, struct.pack("<I", 0xE12FFF1E))

    vps = b"\x00\x00\x00\x01\x40\x01\x0c\x01\xff\xff\x01\x60\x00\x00\x03\x00\x00\x03\x00\x00\x03\x00\x00\x03\x00\x99\xac\x09"
    sps = b"\x00\x00\x00\x01\x42\x01\x01\x01\x60\x00\x00\x03\x00\x00\x03\x00\x00\x03\x00\x99\x00\x02\x6e\x02\x02\x02\x01"
    pps = b"\x00\x00\x00\x01\x44\x01\xc0\xf2\xf0\x3c\x90"
    annexb = vps + sps + pps

    captured = {"ioctl": None, "hvcc": None}

    CORE_STUBS = {
        CORE_BASE + 0x13DAC: "nop0",
        CORE_BASE + 0x13938: "timescale",
        CORE_BASE + 0x1350C: "uidiv",
        CORE_BASE + 0x13A94: "idiv",
        CORE_BASE + 0x1347C: "setgop",
        MODS_BASE + 0x144A8: "nop0",
        MODS_BASE + 0x1383C: "nop0",
        MODS_BASE + 0x142E0: "nop0",
        MODS_BASE + 0x13278: "setencmode",
        MODS_BASE + 0x1365C: "ioctl",
        MODS_BASE + 0x13B90: "new_arr",
        MODS_BASE + 0x137C4: "memcpy",
        GET_BUF_STUB: "get_buf",
        PUSH_BUF_STUB: "push_buf",
    }

    def hook_code(m, addr, _sz, _ud):
        kind = CORE_STUBS.get(addr)
        if not kind:
            return
        lr = m.reg_read(UC_ARM_REG_LR)
        if kind == "nop0":
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "timescale":
            m.reg_write(UC_ARM_REG_R0, 90000)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "uidiv":
            a, b = m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1)
            m.reg_write(UC_ARM_REG_R0, (a // b) if b else 0)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "idiv":
            a = struct.unpack("<i", struct.pack("<I", m.reg_read(UC_ARM_REG_R0)))[0]
            b = struct.unpack("<i", struct.pack("<I", m.reg_read(UC_ARM_REG_R1)))[0]
            q = int(a / b) if b else 0
            m.reg_write(UC_ARM_REG_R0, q & 0xFFFFFFFF)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "setgop":
            if force_gop_type is not None:
                m.mem_write(m.reg_read(UC_ARM_REG_R0) + 0xD4, struct.pack("<I", force_gop_type))
                m.reg_write(UC_ARM_REG_R0, 0)
                m.reg_write(UC_ARM_REG_PC, lr)
            else:
                m.reg_write(UC_ARM_REG_PC, CORE_BASE + 0x37C90)
        elif kind == "setencmode":
            m.reg_write(UC_ARM_REG_PC, MODS_BASE + 0x2D8B4)
        elif kind == "get_buf":
            buf_desc = m.reg_read(UC_ARM_REG_R1)
            m.mem_write(buf_desc, struct.pack("<I", EXTRA_BUF))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "push_buf":
            buf_desc = m.reg_read(UC_ARM_REG_R1)
            ptr, sz = struct.unpack("<II", bytes(m.mem_read(buf_desc, 8)))
            captured["hvcc"] = bytes(m.mem_read(ptr, sz))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "ioctl":
            cmd = m.reg_read(UC_ARM_REG_R1)
            p = m.reg_read(UC_ARM_REG_R2)
            assert cmd == 0xC10C7408
            raw = bytes(m.mem_read(p, 0x10C))
            captured["ioctl"] = {
                "multi_enable": struct.unpack_from("<I", raw, 0x00)[0],
                "frame_width": struct.unpack_from("<I", raw, 0x08)[0],
                "frame_height": struct.unpack_from("<I", raw, 0x0C)[0],
                "gop_type": struct.unpack_from("<I", raw, 0x10)[0],
                "gop_size": raw[0x14],
                "enc_mode": struct.unpack_from("<I", raw, 0x18)[0],
                "use_rc": struct.unpack_from("<I", raw, 0x1C)[0],
                "target_bitrate": struct.unpack_from("<I", raw, 0x20)[0],
                "framerate": struct.unpack_from("<H", raw, 0x24)[0],
                "intra_period": struct.unpack_from("<H", raw, 0x26)[0],
                "slice_qp": raw[0x28],
                "me_8x8_off": struct.unpack_from("<I", raw, 0x2C)[0],
                "md_mrg_search_level": struct.unpack_from("<I", raw, 0x30)[0],
                "h_DBLK_Beta_OffsetDiv2": struct.unpack_from("<i", raw, 0xD8)[0],
                "h_DBLK_TC_OffsetDiv2": struct.unpack_from("<i", raw, 0xDC)[0],
                "h_CB_QP_Offset": struct.unpack_from("<i", raw, 0xE0)[0],
                "h_CR_QP_Offset": struct.unpack_from("<i", raw, 0xE4)[0],
            }
            m.mem_write(EXTRA_BUF, annexb)
            m.mem_write(p + 0xC4, struct.pack("<I", len(annexb)))
            m.mem_write(p + 0xD4, struct.pack("<I", 2))
            m.reg_write(UC_ARM_REG_R0, 0)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "new_arr":
            n = m.reg_read(UC_ARM_REG_R0)
            ptr = NEW_POOL[0]
            NEW_POOL[0] = (ptr + n + 15) & ~15
            m.reg_write(UC_ARM_REG_R0, ptr)
            m.reg_write(UC_ARM_REG_PC, lr)
        elif kind == "memcpy":
            dst, src, n = m.reg_read(UC_ARM_REG_R0), m.reg_read(UC_ARM_REG_R1), m.reg_read(UC_ARM_REG_R2)
            m.mem_write(dst, bytes(m.mem_read(src, n)))
            m.reg_write(UC_ARM_REG_R0, dst)
            m.reg_write(UC_ARM_REG_PC, lr)

    mu.hook_add(UC_HOOK_CODE, hook_code)

    sp = HEAP_BASE + 0x80000
    mu.mem_write(sp, bytes(256))
    mu.mem_write(sp + 16, struct.pack("<I", 0x10))
    mu.mem_write(sp + 68, struct.pack("<I", MEDIA_INFO))

    mu.reg_write(UC_ARM_REG_CPSR, 0x13)
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.reg_write(UC_ARM_REG_LR, STOP)
    mu.reg_write(UC_ARM_REG_R0, CORE_OBJ)
    mu.reg_write(UC_ARM_REG_R1, 0)
    mu.reg_write(UC_ARM_REG_R2, 0)
    mu.reg_write(UC_ARM_REG_R3, 0)
    mu.emu_start(CORE_BASE + 0x37D08, STOP, count=200000)
    assert mu.reg_read(UC_ARM_REG_PC) == STOP
    assert captured["ioctl"] is not None
    return captured


@pytest.mark.parametrize("width,height,fps,bitrate,force_gop,exp_mode,exp_qp,exp_ip", [
    (3840, 2160, 29.97, 120_000_000, None, 1, 16, 15),
    (4096, 2160, 24.00, 120_000_000, None, 1, 16, 12),
    (1920, 1080, 29.97,  90_000_000, None, 3, 21, 17),
    (1920, 1080, 59.94, 120_000_000, None, 3, 21, 33),
    (1920, 1080, 119.88, 120_000_000, None, 1, 20, 30),
    (1280,  720, 59.94,  28_500_000, None, 3, 21, 33),
    (3840, 2160, 29.97, 120_000_000, 2,    1, 20,  1),
])
def test_log_mode_applies_tuned_hevc_hardware_params(paths, width, height, fps, bitrate, force_gop,
                                                     exp_mode, exp_qp, exp_ip):
    res = _run_hevc_pipeline(
        paths["cand_core"].read_bytes(), paths["cand_mods"].read_bytes(),
        width=width, height=height, fps=fps, bitrate=bitrate, color_range=3,
        force_gop_type=force_gop,
    )
    p = res["ioctl"]
    assert p["target_bitrate"] == bitrate // 1000
    assert p["enc_mode"] == exp_mode
    assert p["intra_period"] == exp_ip
    assert p["h_CB_QP_Offset"] == 0
    assert p["h_CR_QP_Offset"] == 0
    assert p["h_DBLK_Beta_OffsetDiv2"] == 4
    assert p["h_DBLK_TC_OffsetDiv2"] == 4
    assert p["slice_qp"] == exp_qp
    assert res["hvcc"] is not None and b"\x00\x02\x6e\x04\x04\x02\x01" in res["hvcc"]


@pytest.mark.parametrize("color_range", [0, 1, 2, 4])
@pytest.mark.parametrize("width,height,fps,bitrate,force_gop", [
    (3840, 2160, 29.97, 120_000_000, None),
    (1920, 1080, 29.97,  90_000_000, None),
    (1920, 1080, 119.88, 120_000_000, None),
    (3840, 2160, 29.97, 120_000_000, 2),
])
def test_non_log_and_hlg_preserve_exact_stock_hevc_params(paths, color_range, width, height, fps, bitrate, force_gop):
    stock = _run_hevc_pipeline(
        paths["r27_core"].read_bytes(), paths["stock_mods"].read_bytes(),
        width=width, height=height, fps=fps, bitrate=bitrate, color_range=color_range,
        force_gop_type=force_gop,
    )["ioctl"]
    cand = _run_hevc_pipeline(
        paths["cand_core"].read_bytes(), paths["cand_mods"].read_bytes(),
        width=width, height=height, fps=fps, bitrate=bitrate, color_range=color_range,
        force_gop_type=force_gop,
    )["ioctl"]
    assert cand == stock
    assert (cand["h_CB_QP_Offset"], cand["h_CR_QP_Offset"],
            cand["h_DBLK_Beta_OffsetDiv2"], cand["h_DBLK_TC_OffsetDiv2"]) == (1, 1, 3, 2)


def test_unknown_gop_type_in_log_mode_never_underflows_slice_qp(paths):
    res = _run_hevc_pipeline(
        paths["cand_core"].read_bytes(), paths["cand_mods"].read_bytes(),
        width=3840, height=2160, fps=30.0, bitrate=120_000_000, color_range=3,
        force_gop_type=5,
    )["ioctl"]
    assert res["slice_qp"] == 0
    assert (res["h_CB_QP_Offset"], res["h_CR_QP_Offset"]) == (0, 0)
    assert (res["h_DBLK_Beta_OffsetDiv2"], res["h_DBLK_TC_OffsetDiv2"]) == (4, 4)


def test_actual_enc_m4_pps_init_accepts_r28_coding_cntl_without_sign_corruption():
    """Verify real Cortex-M4 enc_m4.bin decodes kernel MD_api(beta=4,tc=4,cb=0,cr=0) into exact legal PPS fields."""
    m4_path = Path(os.environ.get("NX1_ENC_M4", "enc_m4.bin"))
    if not m4_path.exists():
        pytest.skip("Stock enc_m4.bin not available locally")
    m4 = m4_path.read_bytes()

    def md(val: int, bits: int, pos: int) -> int:
        return (val & ((1 << bits) - 1)) << pos

    reg20 = (md(0, 1, 31) | md(153, 8, 23) | md(0, 1, 22)
             | md(4, 4, 15) | md(4, 4, 11) | md(0, 5, 5) | md(0, 5, 0))

    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0x0, 0x20000)
    mu.mem_map(0x400F0000, 0x1000)
    mu.mem_write(0x0, m4)
    mu.mem_write(0x400F0020, struct.pack("<I", reg20))

    CTX = 0x10000
    PPS = 0x10400
    HOST = 0x10800
    mu.mem_write(CTX + 0x0C, struct.pack("<I", PPS))
    mu.mem_write(CTX + 0x18, struct.pack("<I", HOST))
    mu.mem_write(HOST + 0x30, struct.pack("<I", 1))
    mu.mem_write(HOST + 0x14, struct.pack("<I", 0))
    mu.mem_write(HOST + 0x0C, struct.pack("<I", 3840))

    STOP = 0x1FF00
    mu.reg_write(UC_ARM_REG_SP, 0x1F000)
    mu.reg_write(UC_ARM_REG_LR, STOP | 1)
    mu.reg_write(UC_ARM_REG_R0, CTX)
    mu.emu_start(0x34CC | 1, STOP, count=100000)
    assert mu.reg_read(UC_ARM_REG_PC) == STOP

    pps = bytes(mu.mem_read(PPS, 0x40))
    cb_qp = struct.unpack_from("<b", pps, 24)[0]
    cr_qp = struct.unpack_from("<b", pps, 25)[0]
    dblk_ctrl = pps[39]
    beta_div2 = pps[43]
    tc_div2 = pps[44]
    assert (cb_qp, cr_qp, dblk_ctrl, beta_div2, tc_div2) == (0, 0, 1, 4, 4)
