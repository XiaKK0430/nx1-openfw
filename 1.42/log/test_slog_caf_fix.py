"""End-to-end A32 replay of S-Log CAF coring, Knee, and normalization."""
import hashlib
import os
import struct
import sys
from pathlib import Path

import pytest
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R7


ROOT = Path(__file__).resolve().parent
R5 = ROOT.parent / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin"
R5_SHA = "68ae79e0cee47e280a94bdfa17f8badf4c175c16bf580d46441d07528cfae60c"
CANDIDATE = ROOT / "build" / "caf-slog-fix-rtos.bin"

sys.path.insert(0, str(ROOT.parent / "nx1-slog-video-nr-r1-142-20261118" / "tests"))
from test_full_comp import (
    CAFIF_OBJ, FullCompNative, SLOG_KNEE_S, SLOG_KNEE_X,
    STOCK_PR0_S, STOCK_PR0_X, STOCK_PR0_Y,
)
from native_harness import IQ, IQ_GUARD, MANAGER, MASTER, REGS, STATE, STOP, registers, u32, word, words

CACHE_OFFSETS = (0x5D0, 0x650, 0x6D0)
CORING_REGS = (0x2080423C, 0x2080427C, 0x208042BC)
CAF_SOURCE = 0x81E55000
CAF_DMA = 0x81E56000
EVALUATION = MASTER + 0xE0
AF_RETURN = 0x803586CC


@pytest.fixture(scope="session")
def images():
    baseline = R5.read_bytes()
    assert hashlib.sha256(baseline).hexdigest() == R5_SHA
    target = baseline if os.getenv("NX1_REPLAY_R5_ONLY") == "1" or not CANDIDATE.is_file() else CANDIDATE.read_bytes()
    return baseline, target


class EndToEndCafNative(FullCompNative):
    """Executes real CAFIF tiled reader -> caf_record_compensate -> norm_caf -> floor."""
    width = 6144
    height = 3852  # 6144 * 3852 = 23,666,688 (~clip_290's 23,671,424 area)

    def _code(self, m, address, size, user):
        if address == 0x803358B4:
            m.mem_write(m.reg_read(UC_ARM_REG_R1), words(0, self.width, 0, self.height))
            self.ret()
        elif address in (0x802AF10C, 0x8034FFB4):
            m.reg_write(UC_ARM_REG_R0, 0)
            self.ret()
        elif address == 0x80379B44:
            m.reg_write(UC_ARM_REG_R0, CAF_SOURCE)
            self.ret()
        elif address == 0x80355F4C and registers(m)[3] == 3:
            m.mem_write(m.reg_read(UC_ARM_REG_R1), words(self.caf_value, *([0] * 34)))
            m.reg_write(UC_ARM_REG_R0, 0)
            self.ret()
        elif address == 0x804D9940 and registers(m)[2] == 4096:
            dest, fill, count = registers(m)[:3]
            m.mem_write(dest, bytes([fill & 255]) * count)
            self.ret()
        else:
            super()._code(m, address, size, user)


def machine(image, *, gamma=3, recording=1, app=22):
    n = EndToEndCafNative(image, gamma=gamma, recording=recording, app=app, guard=1)
    for offset, value in ((0, 0x80081004), (0xB0C, 6), (0x5C, 1)):
        word(n.mu, MASTER + offset, value)
    n.af_properties.update({0x20008: 80, 0x40005: 1, 0x4001C: 0, 0x6001E: 3, 0x6006F: 0, 0x6003E: 199})
    return n


def set_coring(n, af_iso=800, offset=0):
    for reg, value in zip(REGS[:4], (0x81E53000, af_iso, 0, offset), strict=True):
        n.mu.reg_write(reg, value)
    n.mu.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x803B649C) == STOP


def set_knee(n, preset=0):
    n.mu.reg_write(UC_ARM_REG_R0, CAFIF_OBJ)
    n.mu.reg_write(UC_ARM_REG_R1, preset)
    n.mu.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x803B5BB8) == STOP


def evaluate_tile(image, *, raw_y, raw_iir1, raw_iir2, raw_fir=0, raw_ymax=57, raw_ymin=0, gamma=3, recording=1, app=22, gain_q4=3, width=6144, height=3852):
    n = machine(image, gamma=gamma, recording=recording, app=app)
    n.width, n.height = width, height
    n.af_properties[0x6001E] = gain_q4
    m = n.mu
    word(m, STATE + 0xD0, 0x33464143)
    word(m, MASTER + 0xC98, 1)
    m.mem_write(MASTER + 0xAEC, b"\x00")
    m.mem_write(0x8109FCB4, b"\x01")
    word(m, 0x8107DED0, 1)
    word(m, 0x8107DECC, 0)
    word(m, 0x8107DED4, 2)
    m.mem_write(CAF_SOURCE, words(0, 2, 1))
    word(m, CAFIF_OBJ + 0x14, CAF_DMA)
    word(m, CAF_DMA + 0x00, raw_y)
    word(m, CAF_DMA + 0x90, raw_fir)
    word(m, CAF_DMA + 0xF0, raw_fir)
    word(m, CAF_DMA + 0x120, ((raw_ymax & 0xFFFF) << 14) | (raw_ymin & 0x3FFF))
    word(m, CAF_DMA + 0x150, raw_iir1)
    word(m, CAF_DMA + 0x180, raw_iir2)
    m.reg_write(UC_ARM_REG_R0, 1)
    m.reg_write(UC_ARM_REG_R1, EVALUATION)
    m.reg_write(UC_ARM_REG_LR, AF_RETURN)
    assert n.run(0x803586C8, AF_RETURN, count=80000) == AF_RETURN
    roi_iir1 = u32(m, EVALUATION + 4)
    roi_iir2 = u32(m, EVALUATION + 8)
    roi_fir = u32(m, EVALUATION + 12)
    roi_ylevel = u32(m, EVALUATION + 16)
    packed_ym = u32(m, MASTER + 0x42C)
    pair = struct.unpack("<18I", m.mem_read(STATE + 0xD8, 72))
    return roi_iir1, roi_iir2, roi_fir, roi_ylevel, packed_ym, pair


def cached(n):
    return tuple(u32(n.mu, CAFIF_OBJ + off) for off in CACHE_OFFSETS)


def hardware(n):
    return tuple(u32(n.mu, reg) & 0xFF for reg in CORING_REGS)


@pytest.mark.parametrize("gamma,recording,display_iso,dark_offset,native_expected,slog_expected", [
    (3, 1, 800, 0, (43, 43, 21), (22, 22, 22)),      # Display ISO 800 -> phys 100 (1x floor 22)
    (3, 1, 1600, 0, (68, 68, 34), (22, 22, 22)),     # Display ISO 1600 -> phys 200 (1x floor 22)
    (3, 1, 3200, 0, (105, 105, 52), (29, 29, 29)),   # SAM_2128 Display ISO 3200 -> 1x phys 400 (29/29/29)
    (3, 1, 6400, 0, (163, 163, 81), (43, 43, 43)),   # Medium/bright ISO 6400 -> 1x phys 800 (43/43/43)
    (3, 1, 6400, 35, (128, 128, 81), (42, 42, 43)),  # clip_358 Y=260k ISO 6400 -> 1x phys (42/42/43)
    (3, 1, 6400, 75, (88, 88, 81), (20, 20, 48)),
    (3, 1, 6400, 84, (79, 79, 81), (20, 20, 48)),    # Measured low-light bank in SAM_2166
    (3, 0, 6400, 90, (73, 73, 81), (20, 20, 48)),
    (4, 1, 6400, 85, (78, 78, 81), (20, 20, 48)),
    (4, 1, 8000, 0, (163, 163, 81), (49, 49, 49)),   # >6400 restored to 1x (phys 1000 -> C1=C3=49)
    (4, 1, 12800, 0, (163, 163, 81), (68, 68, 68)),  # Movie Auto ISO 12800 -> phys 1600 (1x native 68)
    (4, 1, 12800, 82, (81, 81, 81), (63, 63, 68)),   # Dark Movie Auto ISO 12800 (68 - round(82*68/1024) = 63)
    (3, 1, 25600, 0, (163, 163, 81), (105, 105, 105)),  # Movie Auto ISO 25600 -> phys 3200 (1x native 105)
    (3, 1, 25600, 82, (81, 81, 81), (97, 97, 105)),   # Dark SAM_2154 ISO 25600 (105 - round(82*105/1024) = 97)
])
def test_slog_coring_maps_display_iso_and_adaptive_dark_offset(images, gamma, recording, display_iso, dark_offset, native_expected, slog_expected):
    ref = machine(images[0], gamma=0, recording=recording)
    new = machine(images[1], gamma=gamma, recording=recording)
    set_knee(ref)
    set_knee(new)
    set_coring(ref, af_iso=display_iso, offset=dark_offset)
    set_coring(new, af_iso=display_iso, offset=dark_offset)
    assert hardware(ref) == cached(ref) == native_expected
    assert hardware(new) == cached(new) == slog_expected
    assert new.mu.reg_read(UC_ARM_REG_CPSR) == ref.mu.reg_read(UC_ARM_REG_CPSR)


def test_af_iso_display_domain_activates_40_step_dark_climb_and_true_af_lv(images):
    n = machine(images[1], gamma=3, recording=1, app=22)
    m = n.mu
    # 1. Writing 0x20007 = 6400 via 0x8000b7ec must keep Display ISO 6400 (NOT 800!)
    m.reg_write(UC_ARM_REG_R0, 0x81E53000)
    m.reg_write(UC_ARM_REG_R1, 0x20007)
    m.reg_write(UC_ARM_REG_R2, 6400)
    assert n.run(0x8000B7EC, 0x803B7D04) == 0x803B7D04
    assert m.reg_read(UC_ARM_REG_R2) == 6400

    # 2. Writing 0x20002 (AF_Lv) adds +10 (matching measured solver_lv delta, NOT +48!)
    for raw_lv, exp_lv in ((-1, 9), (0, 10), (68, 78)):
        m.reg_write(UC_ARM_REG_R0, 0x81E53000)
        m.reg_write(UC_ARM_REG_R1, 0x20002)
        m.reg_write(UC_ARM_REG_R2, raw_lv & 0xFFFFFFFF)
        assert n.run(0x8000B7EC, 0x803B7D04) == 0x803B7D04
        assert struct.unpack("<i", struct.pack("<I", m.reg_read(UC_ARM_REG_R2)))[0] == exp_lv

    # 3. Climb uses the native brightness boundary and keeps the original
    # speed limit where moving too fast can skip a narrow focus peak.
    for img, gamma, af_iso, ylevel, expected_step in (
        (images[0], 3, 800, 75_000, 300),
        (images[1], 3, 6400, 75_000, 40),
        (images[1], 3, 6400, 260_000, 40),
        (images[1], 0, 6400, 260_000, 40),
        (images[1], 4, 6400, 420_480, 300),
        (images[1], 3, 800, 260_000, 300),
    ):
        c = machine(img, gamma=gamma, recording=1, app=22)
        c.af_properties[0x20007] = af_iso
        c.caf_value = ylevel
        word(c.mu, MASTER + 0xC94, 1)
        climb_obj = 0x81E57000
        c.mu.mem_write(climb_obj, b"\x00" * 0x200)
        word(c.mu, climb_obj + 0x08, 0x81E53000)
        word(c.mu, climb_obj + 0x0C, MANAGER)
        word(c.mu, climb_obj + 0xD0, 0)
        word(c.mu, MASTER + (0x48C * 4), 2200)
        word(c.mu, MASTER + (0x4D2 * 4), 1400)  # range 800 > 450 -> coarse=300 if not low-light!
        c.mu.reg_write(UC_ARM_REG_R0, climb_obj)
        c.mu.reg_write(UC_ARM_REG_R1, 0)
        c.mu.reg_write(UC_ARM_REG_LR, STOP)
        assert c.run(0x8036DE60) == STOP
        assert c.mu.reg_read(UC_ARM_REG_R0) == expected_step

    # 4. DynamicDarkCoringOffset (0x803682a0): at Display ISO 6400 & Ylevel=76,473, returns 81 (vs 0 when AF_ISO=800!)
    n.af_properties[0x20007] = 6400
    obs_obj = 0x81E57400
    m.mem_write(obs_obj, b"\x00" * 0x140)
    word(m, obs_obj + 0x08, 0x81E53000)
    word(m, obs_obj + 0x11C, 76_473)
    m.reg_write(UC_ARM_REG_R0, obs_obj)
    m.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x803682A0) == STOP
    assert 80 <= m.reg_read(UC_ARM_REG_R0) <= 82

    # 5. PAF S-Log thresholds are 1/24x (0x00040002 at 0x20805114), sentinel r8 stays 999 (never 800!),
    #    sub-bank contrast floor is 400 in S-Log (999 in Stock), and DMA1 kfd cap=350!
    word(m, 0x20805114, 0x0064000A)
    word(m, 0x20805160, 0x0032004B)
    m.reg_write(UC_ARM_REG_R7, 3)
    m.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x8000B54C) == STOP
    assert u32(m, 0x20805114) == 0x00040002
    assert u32(m, 0x20805160) == 0x00020003

    # Verify PAF sub-bank gate 0x80316608..0x80316614 keeps r8 == 999 (>998 invalid sentinel!) while accepting r0=450 > 400!
    m.reg_write(UC_ARM_REG_R0, 450)
    assert n.run(0x80316608, 0x80316614) == 0x80316614
    assert m.reg_read(REGS[8]) == 999  # r8 MUST stay 999 so rejected sub-banks never write 800<=998!
    m.reg_write(UC_ARM_REG_R0, 350)
    assert n.run(0x80316608, 0x803166B4) == 0x803166B4
    assert m.reg_read(REGS[8]) == 999


@pytest.mark.parametrize("gamma", (3, 4))
def test_monitor_phase_bank_is_scoped_and_reversible(images, gamma):
    n = machine(images[1], gamma=gamma)
    m = n.mu
    gate, cfg = 0x81CA8D08, 0x81CA8D10
    n.real_af_get = True
    word(m, gate, 1)
    word(m, cfg + 0xC, 0x81E59000)
    word(m, 0x81E59008, 0x10)
    word(m, 0x81E59014, 0x81E59100)
    word(m, MASTER + 0xC94, 3)
    word(m, MASTER + 0x60, 1)
    word(m, MASTER + 0x64, 0)

    correlation = (0x20805114, 0x2080512C, 0x20805130, 0x2080513C)
    noise = (0x2080514C, 0x20805150, 0x20805160, 0x20805164)
    stock = tuple(u32(m, a) for a in (*correlation, *noise))
    control = tuple(u32(m, a) for a in (0x20805124, 0x20805158, 0x20805170))
    dim = (0x00040002, 0x0004000C, 0x00200055, 0x002A0004)
    bright = (0x00020001, 0x00010005, 0x000D0020, 0x00100002)
    noise_guard = (0x00030001, 0x001D0001, 0x00020003, 10)
    low_iso_noise = (0x00010001, 0x000B0001, 0x00010001, 4)

    def sync(y, iso, mode, app=22, rec=1):
        word(m, MASTER + 0xF0, y)
        word(m, 0x81E5911C, iso)
        for offset, value in ((0x2D4, mode), (0x1C0, app), (0x1DC, rec)):
            word(m, IQ + offset, value)
        assert n.run(0x8000F160, 0x8000F164) == 0x8000F164
        assert tuple(u32(m, a) for a in (0x20805124, 0x20805158, 0x20805170)) == control
        return tuple(u32(m, a) for a in (*correlation, *noise))

    assert sync(34_060, 6400, gamma) == dim + noise_guard
    assert sync(165_410, 800, gamma) == bright + low_iso_noise
    assert sync(361_416, 1600, gamma) == bright + low_iso_noise
    # High ISO and the historical matte-black foreground ISO band stay conservative.
    assert sync(361_416, 3200, gamma) == dim + noise_guard
    assert sync(361_416, 8000, gamma) == dim + noise_guard
    assert sync(361_416, 800, gamma) == bright + low_iso_noise
    assert sync(361_416, 800, 0) == stock
    assert sync(361_416, 800, gamma) == bright + low_iso_noise
    assert sync(361_416, 800, 5) == stock
    assert sync(361_416, 800, gamma) == bright + low_iso_noise
    assert sync(361_416, 800, gamma, app=2, rec=0) == stock
    word(m, gate, 0)
    assert sync(361_416, 800, gamma) == dim + noise_guard


def run_climb_peak_eval(image, *, cur_i1, cur_i2, cur_fir, prev_i1, prev_i2, prev_fir, peak_i1, peak_i2, frame_count=12):
    n = machine(image, gamma=3, recording=1, app=22)
    n.af_properties.update({0x20007: 6400, 0x40012: 0, 0x60054: 4, 0x60062: 0, 0x6006C: 0, 0x60070: 0})
    m = n.mu
    climb_obj = 0x81E57000
    m.mem_write(climb_obj, b"\x00" * 0x200)
    word(m, climb_obj + 0x08, 0x81E53000)
    word(m, climb_obj + 0x0C, MANAGER)
    word(m, climb_obj + 0xB0, 1)
    word(m, climb_obj + 0xB4, 1800)
    word(m, climb_obj + 0xB8, cur_i1)
    word(m, climb_obj + 0xBC, cur_i2)
    word(m, climb_obj + 0xC0, cur_fir)
    word(m, climb_obj + 0xC4, prev_i1)
    word(m, climb_obj + 0xC8, prev_i2)
    word(m, climb_obj + 0xCC, prev_fir)
    word(m, climb_obj + 0xDC, frame_count)
    word(m, climb_obj + 0xE0, peak_i1)
    word(m, climb_obj + 0xE4, peak_i2)
    word(m, climb_obj + 0x108, 150)
    word(m, MASTER + 0xC64, 1400)
    word(m, MASTER + 0xC70, 2380)
    m.reg_write(UC_ARM_REG_R0, climb_obj)
    m.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x8036E554, STOP, count=40000) == STOP
    return m.reg_read(UC_ARM_REG_R0)


def test_sam2126_dark_rail_and_sam2128_matte_black_lock_in_climb_without_blank_wall_false_lock(images):
    # 1. Blank wall at ultra-dark ISO 6400 (C1=29, raw_oof=1200 -> 12x -> < 1000, never false-locks!)
    wall_i1, wall_i2, _, oof_y, _, _ = evaluate_tile(images[1], raw_y=354328, raw_iir1=1200, raw_iir2=1300, raw_ymax=36, raw_ymin=4)
    assert wall_i1 < 1000
    assert 70000 <= oof_y <= 78000
    assert run_climb_peak_eval(
        images[1], cur_i1=wall_i1, cur_i2=wall_i2, cur_fir=200,
        prev_i1=wall_i1 + 40, prev_i2=wall_i2 + 40, prev_fir=220,
        peak_i1=wall_i1 + 80, peak_i2=wall_i2 + 80,
    ) != 4

    # 2. SAM_2128 matte-black foreground at ISO 3200 (C1=22 -> raw_oof=180 -> norm_oof=0!, real focus gain_q4=16 locks!)
    m_oof_i1, m_oof_i2, m_oof_fir, _, _, _ = evaluate_tile(
        images[1], raw_y=450000, raw_iir1=180, raw_iir2=190, raw_fir=90, raw_ymax=75, raw_ymin=35, gain_q4=16
    )
    m_pk_i1, m_pk_i2, m_pk_fir, _, _, _ = evaluate_tile(
        images[1], raw_y=450000, raw_iir1=6200, raw_iir2=6600, raw_fir=3100, raw_ymax=95, raw_ymin=25, gain_q4=16
    )
    assert m_oof_i1 == 0 and m_pk_i1 >= 1800
    assert run_climb_peak_eval(
        images[1], cur_i1=m_oof_i1, cur_i2=m_oof_i2, cur_fir=m_oof_fir,
        prev_i1=m_pk_i1, prev_i2=m_pk_i2, prev_fir=m_pk_fir,
        peak_i1=m_pk_i1, peak_i2=m_pk_i2,
    ) == 4

    # 3. SAM_2124 & SAM_2126 ultra-dark ISO 6400 under-desk corner (C1=29 + 40 steps/frame, 12x IIR & 16x Ylevel/Ymax/Ymin)
    pk_i1, pk_i2, pk_fir, _, ym_paper, pair = evaluate_tile(
        images[1], raw_y=165000, raw_iir1=13800, raw_iir2=14500, raw_fir=6800, raw_ymax=96, raw_ymin=68
    )
    oof_i1, oof_i2, oof_fir, _, _, _ = evaluate_tile(
        images[1], raw_y=165000, raw_iir1=1200, raw_iir2=1300, raw_fir=600, raw_ymax=24, raw_ymin=8
    )
    assert pk_i1 >= 1800 and pk_i1 > 4 * max(oof_i1, 1)
    assert run_climb_peak_eval(
        images[1], cur_i1=oof_i1, cur_i2=oof_i2, cur_fir=oof_fir,
        prev_i1=pk_i1, prev_i2=pk_i2, prev_fir=pk_fir,
        peak_i1=pk_i1, peak_i2=pk_i2,
    ) == 4
    ymax_out = ym_paper & 0xFFFF
    ymin_out = (ym_paper >> 16) & 0xFFFF
    assert (ymax_out, ymin_out, ymax_out - ymin_out) == (1536, 1088, 448)
    assert pair[13:17] == (1, 13800, 14500, 165000)


def test_bright_highlight_saturation_never_overflows_norm_caf_or_100x_ratio(images):
    i1, i2, fir, y, ym, _ = evaluate_tile(
        images[1], raw_y=80_000_000, raw_iir1=8_000_000, raw_iir2=8_000_000, raw_fir=8_000_000,
        raw_ymax=500, raw_ymin=300, gain_q4=16, width=2000, height=1000
    )
    assert i1 > 100_000 and i2 > 100_000 and fir > 100_000 and y > 100_000
    assert 100 * (i1 - 398) < (1 << 32)
    assert 10 * y < (1 << 32)  # No 32-bit wrap in 0x80368bc8
    assert (ym & 0xFFFF) == 4095 and ((ym >> 16) & 0xFFFF) == 4095


@pytest.mark.parametrize("gamma", [3, 4])
def test_slog_knee_has_continuous_segments_in_factory_q8_encoding(images, gamma):
    n = machine(images[1], gamma=gamma)
    set_knee(n)
    knees, slopes, offsets = n.read_knee()
    for i, x in enumerate(knees):
        left = offsets[i] + ((slopes[i] * x) >> 8)
        right = offsets[i + 1] + ((slopes[i + 1] * x) >> 8)
        assert left == right, f"Knee join at x={x}: {left} -> {right}"


def test_pasm_red_button_rec_and_warm_original_switch_sync_knee_and_coring(images):
    n = machine(images[1], gamma=3, recording=0, app=5)
    set_knee(n, preset=0)
    assert n.read_knee() == (STOCK_PR0_X, STOCK_PR0_S, STOCK_PR0_Y)

    word(n.mu, IQ + 0x1C0, 22)
    word(n.mu, IQ + 0x1DC, 1)
    set_coring(n, af_iso=800)
    assert hardware(n) == cached(n) == (22, 22, 22)
    assert n.read_knee() == (SLOG_KNEE_X, SLOG_KNEE_S, [0, 0, 0, 1022, 2046, 2814, 4094, 4094])

    word(n.mu, IQ + 0x2D4, 0)
    set_coring(n, af_iso=800)
    assert hardware(n) == cached(n) == (43, 43, 21)
    assert n.read_knee() == (STOCK_PR0_X, STOCK_PR0_S, STOCK_PR0_Y)
    assert u32(n.mu, IQ_GUARD) == 1


@pytest.mark.parametrize("gamma,app,recording", [(0, 22, 1), (5, 22, 1), (3, 2, 0)])
def test_original_hlg_and_photo_stay_bit_identical_to_r5(images, gamma, app, recording):
    ref_res = evaluate_tile(images[0], raw_y=500000, raw_iir1=40000, raw_iir2=45000, gamma=gamma, app=app, recording=recording)
    new_res = evaluate_tile(images[1], raw_y=500000, raw_iir1=40000, raw_iir2=45000, gamma=gamma, app=app, recording=recording)
    assert new_res == ref_res


def test_climb_keeps_native_samples_and_flags(images):
    from unicorn.arm_const import UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R8, UC_ARM_REG_R12

    for gamma, app, rec in ((3, 22, 1), (0, 22, 1), (3, 2, 0)):
        n = machine(images[1], gamma=gamma, recording=rec, app=app)
        m = n.mu
        climb_obj = 0x81E57000
        m.mem_write(climb_obj, b"\x00" * 0x200)

        # Verify r0 == 0 preserves CPSR Z-flag through 0x8036E93C -> takes beq 0x8036EA78
        m.reg_write(UC_ARM_REG_R0, 0)
        m.reg_write(UC_ARM_REG_R1, 111)
        m.reg_write(UC_ARM_REG_R2, 222)
        m.reg_write(UC_ARM_REG_R3, 1500)
        m.reg_write(UC_ARM_REG_R4, climb_obj)
        m.reg_write(UC_ARM_REG_R5, MASTER)
        m.reg_write(UC_ARM_REG_R8, 500)
        m.reg_write(UC_ARM_REG_R12, 700)
        assert n.run(0x8036E938, 0x8036EA78, count=2000) == 0x8036EA78
        assert u32(m, climb_obj + 0xB8) == 500 and u32(m, climb_obj + 0xBC) == 700
        assert u32(m, climb_obj + 0xC0) == 111 and u32(m, climb_obj + 0xD8) == 222 and u32(m, climb_obj + 0xB4) == 1500

        # A previous position's contrast must not be mixed into the new position.
        word(m, climb_obj + 0xB0, 1)
        m.reg_write(UC_ARM_REG_R0, 1)
        m.reg_write(UC_ARM_REG_R1, 300)
        m.reg_write(UC_ARM_REG_R8, 900)
        m.reg_write(UC_ARM_REG_R12, 1101)
        assert n.run(0x8036E938, 0x8036E954, count=2000) == 0x8036E954
        assert (u32(m, climb_obj + 0xB8), u32(m, climb_obj + 0xBC), u32(m, climb_obj + 0xC0)) == (900, 1101, 300)
        assert (u32(m, climb_obj + 0x118), u32(m, climb_obj + 0x11C), u32(m, climb_obj + 0x120)) == (0, 0, 0)


def test_small_drop_does_not_reverse_climb(images):
    # 120 < the native 3/128 * 6400 = 150, so both modes keep climbing.
    for entry, st in ((0x8036E554, 1), (0x8036E270, 2)):
        for gamma in (3, 0):
            n = machine(images[1], gamma=gamma, recording=1, app=22)
            n.af_properties.update({0x20007: 6400, 0x40012: 0, 0x60054: 4, 0x60062: 0, 0x6006C: 0, 0x60070: 0})
            m = n.mu
            climb_obj = 0x81E57000
            m.mem_write(climb_obj, b"\x00" * 0x200)
            word(m, climb_obj + 0x08, 0x81E53000)
            word(m, climb_obj + 0x0C, MANAGER)
            word(m, climb_obj + 0xB0, st)
            word(m, climb_obj + 0xB4, 1800)
            word(m, climb_obj + 0xB8, 6280)
            word(m, climb_obj + 0xBC, 6280)
            word(m, climb_obj + 0xC0, 0)
            word(m, climb_obj + 0xC4, 6400)
            word(m, climb_obj + 0xC8, 6400)
            word(m, climb_obj + 0xCC, 0)
            word(m, climb_obj + 0xDC, 12)
            word(m, climb_obj + 0xE0, 6400)
            word(m, climb_obj + 0xE4, 6400)
            word(m, climb_obj + 0x108, 40)
            word(m, MASTER + 0xC64, 1400)
            word(m, MASTER + 0xC70, 2380)
            m.reg_write(UC_ARM_REG_R0, climb_obj)
            m.reg_write(UC_ARM_REG_LR, STOP)
            assert n.run(entry, STOP, count=40000) == STOP
            assert m.reg_read(UC_ARM_REG_R0) == 1


def test_factory_peakcheck_thresholds_are_preserved(images):
    from unicorn.arm_const import UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R12

    for gamma, pct_in in ((3, 81), (3, 36), (0, 81), (0, 36)):
        n = machine(images[1], gamma=gamma, recording=1, app=22)
        m = n.mu
        m.reg_write(UC_ARM_REG_R5, pct_in)
        assert n.run(0x803BBE7C, 0x803BBE80, count=500) == 0x803BBE80
        assert m.reg_read(UC_ARM_REG_R5) == pct_in
        assert m.reg_read(UC_ARM_REG_R1) == 0

    for gamma, hpf_in in ((3, 270), (3, 120), (0, 270)):
        for site, ret_addr in ((0x803BBA50, 0x803BBA54), (0x803BBC8C, 0x803BBC90)):
            n = machine(images[1], gamma=gamma, recording=1, app=22)
            n.af_properties[0x6003E] = hpf_in
            m = n.mu
            m.reg_write(UC_ARM_REG_R0, 0x81E53000)
            m.reg_write(UC_ARM_REG_R1, 0x6003E)
            m.reg_write(UC_ARM_REG_R2, 0x1111)
            m.reg_write(UC_ARM_REG_R3, 0x2222)
            m.reg_write(UC_ARM_REG_R12, 0x3333)
            assert n.run(site, ret_addr, count=1000) == ret_addr
            assert m.reg_read(UC_ARM_REG_R0) == hpf_in

    for gamma in (3, 0):
        n = machine(images[1], gamma=gamma, recording=1, app=22)
        m = n.mu
        m.reg_write(UC_ARM_REG_R2, 0x1234)
        m.reg_write(UC_ARM_REG_R3, 50)
        m.reg_write(UC_ARM_REG_R9, 0x5678)
        m.reg_write(UC_ARM_REG_R12, 0x9ABC)
        assert n.run(0x803BBB10, 0x803BBB18, count=500) == 0x803BBB18
        assert m.reg_read(UC_ARM_REG_R3) == 200
        assert (m.reg_read(UC_ARM_REG_R2), m.reg_read(UC_ARM_REG_R9), m.reg_read(UC_ARM_REG_R12)) == (0x1234, 0x5678, 0x9ABC)


def test_climb_no_peak_can_start_a_slog_sweep(images):
    from unicorn.arm_const import UC_ARM_REG_R4, UC_ARM_REG_R5

    for gamma, rc_val, exp_target in ((3, 4, 0x8036B2BC), (3, 3, 0x8036BDF0), (0, 4, 0x8036BDF0)):
        n = machine(images[1], gamma=gamma, recording=1, app=22)
        m = n.mu
        mgr = 0x81E58000
        m.mem_write(mgr, b"\x00" * 0x100)
        m.mem_write(mgr + 116, b"\x01")
        m.reg_write(UC_ARM_REG_R0, mgr)
        m.reg_write(UC_ARM_REG_R1, 0)
        m.reg_write(UC_ARM_REG_R3, 0x8036BDF0)
        m.reg_write(UC_ARM_REG_R4, rc_val)
        m.reg_write(UC_ARM_REG_R5, mgr)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x8036A9C8, exp_target, count=500) == exp_target
        assert m.mem_read(mgr + 116, 1)[0] == (0 if exp_target == 0x8036B2BC else 1)


def test_paf_kfd_low_iso_650_and_unconditional_dma0_guard(images):
    from unicorn.arm_const import UC_ARM_REG_R4, UC_ARM_REG_SP

    class PafKfdMachine(EndToEndCafNative):
        vec_max = 12000

        def _code(self, m, address, size, user):
            if address == 0x8031B930:
                m.reg_write(UC_ARM_REG_R0, self.vec_max)
                self.ret()
            else:
                super()._code(m, address, size, user)

    def run_kfd(gamma, iso, caller_lr, init_kfd, vec_max, exp_stop, fm0=0, dma1_max=100_000, dma_mode=0):
        n = PafKfdMachine(images[1], gamma=gamma, recording=1, app=22, guard=1)
        n.real_af_get = True
        n.vec_max = vec_max
        m = n.mu
        gate, cfg = 0x81CA8D08, 0x81CA8D10
        word(m, gate, 1)
        word(m, cfg + 0xC, 0x81E59000)
        word(m, 0x81E59008, 0x10)
        word(m, 0x81E59014, 0x81E59100)
        word(m, 0x81E5911C, iso)
        word(m, MASTER + 0xC94, 3)
        word(m, MASTER + 0x60, 1)
        word(m, MASTER + 0x64, 0)
        paf_obj = 0x81E5A000
        m.mem_write(paf_obj, b"\x00" * 0x500)
        word(m, paf_obj + 0x60, init_kfd)
        word(m, paf_obj + 0x350, dma_mode)
        m.mem_write(paf_obj + 0x41E, struct.pack("<H", fm0))
        sp = m.reg_read(UC_ARM_REG_SP) - 0x80
        m.reg_write(UC_ARM_REG_SP, sp)
        word(m, sp + 0x1C, caller_lr)
        word(m, sp + 0x40, 300)
        word(m, sp + 0x44, dma1_max)
        m.reg_write(UC_ARM_REG_R0, paf_obj)
        m.reg_write(UC_ARM_REG_R4, paf_obj)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x8000B6E4, exp_stop, count=2000) == exp_stop
        return u32(m, paf_obj + 0x60)

    # 1. DMA1 (0x8031825C): ISO 800..1600 -> Kfd=650; ISO 3200/6400 -> Kfd=350; Original -> stock 300
    assert run_kfd(3, 800, 0x8031825C, 300, 90_000, 0x80316570) == 650
    assert run_kfd(4, 1600, 0x8031825C, 300, 90_000, 0x80316570) == 650
    assert run_kfd(3, 3200, 0x8031825C, 300, 90_000, 0x80316570) == 350
    assert run_kfd(3, 6400, 0x8031825C, 300, 90_000, 0x80316570) == 350
    assert run_kfd(0, 800, 0x8031825C, 300, 90_000, 0x80316570) == 300

    # 2. Persistent Kfd normalization: after Single-DMA1 wrote 650, stepping to ISO 6400 -> 350,
    #    warm-switching to Original -> 300, while stock 500 stays 500!
    assert run_kfd(3, 6400, 0x803243C0, 650, 90_000, 0x80316570, dma_mode=2) == 350
    assert run_kfd(0, 800, 0x803243C0, 650, 90_000, 0x80316570, dma_mode=2) == 300
    assert run_kfd(0, 800, 0x803243C0, 500, 90_000, 0x80316570, dma_mode=2) == 500

    # 3. DMA0 (Dual-DMA 0x80318324 AND Single-DMA0 dma_mode=1): MUST keep Kfd<=300 and reject weak DMA0 (< 8192)
    assert run_kfd(3, 800, 0x80318324, 650, 4096, 0x8031658C, fm0=0) == 300
    assert run_kfd(3, 800, 0x80318324, 650, 12000, 0x80316570, fm0=0) == 300
    assert run_kfd(3, 800, 0x803243C0, 650, 4096, 0x8031658C, dma_mode=1, dma1_max=10_000_000) == 300
    assert run_kfd(3, 800, 0x803243C0, 650, 12000, 0x80316570, dma_mode=1, dma1_max=10_000_000) == 300
    assert run_kfd(3, 800, 0x80318324, 650, 9000, 0x8031658C, fm0=2, dma1_max=10_000_000) == 300
    assert run_kfd(3, 800, 0x80318324, 650, 12000, 0x80316570, fm0=2, dma1_max=1_000_000) == 300


def test_paf_zero_caf_contrast_does_not_reject_grade2_phase_rois(images):
    from unicorn.arm_const import UC_ARM_REG_R4, UC_ARM_REG_R5

    class PafSelectMachine(EndToEndCafNative):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.passed_rois = []

        def _code(self, m, address, size, user):
            if address == 0x8033B1A0:
                self.passed_rois.append(m.reg_read(UC_ARM_REG_R5))
                m.reg_write(UC_ARM_REG_R0, 0)
                self.ret()
            else:
                super()._code(m, address, size, user)

    def run_grade2_select(gamma, roi_cvals, modef_map):
        n = PafSelectMachine(images[1], gamma=gamma, recording=1, app=22, guard=1)
        n.af_properties[0x10002] = 100
        m = n.mu
        word(m, MASTER + 0x2C, 15)
        word(m, MASTER + 0xC98, 15)
        m.mem_write(0x8109FB9C, bytes(range(15)))
        for i in range(15):
            # CAF roi evaluation at +0xe4 + 24*i: +0=contrast_val, +16=kfd(10 < 60)
            cval = roi_cvals[i]
            m.mem_write(MASTER + 0xE4 + 24 * i, words(cval, cval, 0, 270_000, 10, 0))
            m.mem_write(MASTER + 0x598 + i, bytes([modef_map.get(i, 0)]))
        m.reg_write(UC_ARM_REG_R4, MASTER)
        m.reg_write(UC_ARM_REG_R5, 0)
        assert n.run(0x803584EC, 0x80358540, count=20_000) == 0x80358540
        for i in range(15):
            assert u32(m, MASTER + 0xE4 + 24 * i) == roi_cvals[i]
        sel_obj = 0x81E5A800
        active_mask = 0x81E5A900
        m.mem_write(sel_obj, b"\x00" * 0x40)
        word(m, sel_obj + 0x0C, 0x81E53000)
        m.mem_write(active_mask, b"\x01" * 15)
        m.reg_write(UC_ARM_REG_R0, sel_obj)
        m.reg_write(UC_ARM_REG_R1, active_mask)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x80350DC0, STOP, count=20_000) == STOP
        return sorted(n.passed_rois), [u32(m, MASTER + 0x6D4 + 24 * i) for i in range(15)]

    # 1. clip_377 ticks 325..331: CAF roi_iir1 == 0 everywhere, PAF ROIs 10..13 have ModeF == 2:
    modef_377 = {10: 2, 11: 2, 12: 2, 13: 2}
    assert run_grade2_select(3, [0] * 15, modef_377) == ([10, 11, 12, 13], [1] * 15)
    assert run_grade2_select(4, [0] * 15, modef_377) == ([10, 11, 12, 13], [1] * 15)
    assert run_grade2_select(0, [0] * 15, modef_377) == ([], [0] * 15)

    # 2. Foreground contrast (500 on 4 ROIs -> threshold = 2011 / 150 = 13 > 1) still rejects cval=0->1 background ROI 0!
    cvals_fg = [500 if i in (6, 7, 8, 11) else 0 for i in range(15)]
    passed, _ = run_grade2_select(3, cvals_fg, {0: 2, 6: 2, 7: 2})
    assert passed == [6, 7]


def test_roughscan_skips_useless_wobble_in_dark_or_zero_iir1_slog(images):
    from unicorn.arm_const import UC_ARM_REG_R4

    class WobbleMachine(EndToEndCafNative):
        ymax = 1584
        ymin = 0

        def _code(self, m, address, size, user):
            if address == 0x80355F4C and registers(m)[3] in (5, 6):
                val = self.ymax if registers(m)[3] == 5 else self.ymin
                m.mem_write(m.reg_read(UC_ARM_REG_R1), words(0, val, 0))
                m.reg_write(UC_ARM_REG_R0, 0)
                self.ret()
            else:
                super()._code(m, address, size, user)

    def check_wobble(gamma, af_lv, roi0_iir1, ymax, ymin=0):
        n = WobbleMachine(images[1], gamma=gamma, recording=1, app=22, guard=1)
        n.ymax, n.ymin = ymax, ymin
        n.af_properties[0x20002] = af_lv & 0xFFFFFFFF
        m = n.mu
        word(m, MASTER + 0xE4, roi0_iir1)
        mgr = 0x81E58000
        m.mem_write(mgr, b"\x00" * 0x100)
        word(m, mgr + 4, MANAGER)
        word(m, mgr + 8, 0x81E53000)
        m.reg_write(UC_ARM_REG_R4, mgr)
        assert n.run(0x8036B3EC, 0x8036B3F8, count=5000) == 0x8036B3F8
        return m.reg_read(UC_ARM_REG_R0)

    # Dark S-Log (clip_374: AF_Lv=-9 <= 63, 16x single-pixel Ymax=1584): skips 2.1s wobble!
    assert check_wobble(3, -9, 1095, 1584) == 0
    # Defocused monitor S-Log (clip_377: AF_Lv=92, roi0_iir1=0, Ymax=4095): skips 1.05s wobble!
    assert check_wobble(3, 92, 0, 4095) == 0
    # Bright textured S-Log (AF_Lv=85 > 63, roi0_iir1=2500 > 0, Ymax=2000 > 300): keeps wobble!
    assert check_wobble(3, 85, 2500, 2000) == 1
    # Original mode is bit-identical to stock (Ymax=1584 > 300 -> 1; Ymax=269 <= 300 -> 0)
    assert check_wobble(0, -9, 1095, 1584) == 1
    assert check_wobble(0, -9, 2942, 269) == 0


def test_observation_holds_focus_against_16x_dark_ymax_noise_spikes(images):
    def run_obs_check(gamma, mode_r1, *, ylevel=36_244, cur_iir1=1095, ref_iir1=1135,
                      cur_lv=-9, ref_lv=-9, cur_yd1=1968, ref_yd1=240, cur_yd2=1900, ref_yd2=300):
        n = machine(images[1], gamma=gamma, recording=1, app=22)
        n.af_properties.update({
            0x20002: cur_lv & 0xFFFFFFFF,
            0x40008: 0,
            0x6003E: 270,
            0x60062: 1,
            0x6005B: ref_iir1,
            0x6005D: ref_lv & 0xFFFFFFFF,
            0x6005F: ref_yd1,
            0x60060: ref_yd2,
            0x60056: ref_iir1,
            0x60058: ref_lv & 0xFFFFFFFF,
            0x6005A: ref_yd1,
        })
        m = n.mu
        word(m, MASTER + 0xF0, ylevel)
        word(m, MASTER + 4 + 0xD44, cur_iir1)       # ROI 1 cur_iir1
        word(m, MASTER + 0x1234, cur_yd1)           # ROI 1 YMAX
        word(m, MASTER + 0x134C, 0)                 # ROI 1 YMIN
        word(m, MASTER + 0x1230, cur_yd2)           # ROI 2 YMAX
        word(m, MASTER + 0x1348, 0)                 # ROI 2 YMIN
        word(m, MASTER + 0xC78, 1962)               # CurrentZ in distant zone (>3) so 0x8036c9b8 == 0
        obs = 0x81E58400
        m.mem_write(obs, b"\x00" * 0x200)
        word(m, obs + 8, 0x81E53000)
        # Stub 0x8036C9B8 -> return 0 (no macro/near override, matching clip_374 & clip_375 at Z=1916..1962)
        m.mem_write(0x8036C9B8, words(0xE3A00000, 0xE12FFF1E))
        m.reg_write(UC_ARM_REG_R0, obs)
        m.reg_write(UC_ARM_REG_R1, mode_r1)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x8036CA14, STOP, count=10_000) == STOP
        return m.reg_read(UC_ARM_REG_R0)

    # 1. clip_374 dark S-Log2/3 single-pixel 16x YMAX spikes (240 -> 1968 on ROI1, 300 -> 1900 on ROI2): holds 0!
    assert run_obs_check(3, 0) == 0
    assert run_obs_check(3, 1) == 0
    assert run_obs_check(4, 0) == 0

    # 2. Real scene changes in dark S-Log STILL trigger 1 immediately:
    assert run_obs_check(3, 0, cur_yd1=3000, ref_yd1=240) == 1          # Bright object > 2400 enters ROI 1
    assert run_obs_check(3, 0, cur_yd1=400, cur_yd2=3000) == 1          # Bright object > 2400 enters ROI 2
    assert run_obs_check(3, 0, cur_iir1=3500, ref_iir1=1135) == 1       # Contrast / focus shift
    assert run_obs_check(3, 0, cur_lv=15, ref_lv=-9) == 1               # Brightness shift > 20 Lv

    # 3. Bright S-Log uses exact 1600 (100 << 4) floor; Original keeps stock 100 floor:
    assert run_obs_check(3, 0, ylevel=300_000, cur_yd1=1500, ref_yd1=200, cur_yd2=300) == 0
    assert run_obs_check(3, 0, ylevel=300_000, cur_yd1=2000, ref_yd1=200, cur_yd2=300) == 1
    assert run_obs_check(0, 0, cur_yd1=500, ref_yd1=240, cur_yd2=300) == 1

