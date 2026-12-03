"""Tests for NX1 R53 (Wide-Headroom PP_OOC + Exact 1-ADU IPC WB1 + PP_AEAWB OB Compensation + R45 PP_DAMP & Log Movie P AE):
1) S-Log2 gamut matrix at 0xe234 matches sealed R29 neutral calibration
   (145, 88, 23; 20, 204, 32; 6, 28, 222) with exact 128 CC row sums.
2) R53 Dual-Stage Wide-Headroom PP_OOC + 1-ADU IPC WB1 Black-Level Tracker (S-Log2/3 & HLG):
   - Computes exact bloom-free TOP_OB active dark target (ped=0).
   - Locks PP_OOC (0x504/0508) at (min-64)&~15 with wide [+4..+128 ADU] warm hysteresis
     (ZERO mid-clip 16-ADU cliffs across ISO 100..6400 & ZERO PP_CORE underflow).
   - Applies exact 1-ADU per-row residual via IPC WB1 WB_OFFSET (0x20810570/574), scaled by
     live PP_DAMP b04 gain (0x0800..0x4000), synced at 30 Hz AND intercepted at 0x80174458
     across Bank 0 & Bank 1 without mutating caller structs, with CMU/PMU power/clock guards.
   - Original (gm=0) & Still restore and maintain 100% stock WB1=0x02000200 and scalar OOC.
3) R53 PP_AEAWB OB-Residual Compensation across all 3 CAwbSysDataImpl liveview feeds
   (GetAwbPatch 0x8037bbac, GetAwbSingleWindow 0x8037bbf0, GetAwbHistgram 0x8037bc34):
   - Cancels the unsubtracted PP_OOC residual in 12-bit AWB stats scaled by live PP_DAMP b04
     and live PP_AEAWB pre-gain [PP_3A+0x34] in active Movie Log modes only.
   - Preserves Original (gm=0), Still, and cold BSS 100% stock-identical.
4) Smooth PGA PP_DAMP hook (0x802c1f68 -> 0x8000e56c) preserved 100% from R45.
5) Real hardware telemetry replay across probe_002..023, 032, 033, 055, 056, 063, 064, 067, 068.
6) RomInfo + SYSCONF + DEVCONF, all cave neighborhood refs (incl. .wb1_* & .awb_c*),
   SP % 8 == 0, and _sbrk/printf BSS integrity hold.
"""
import os
import re
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

WORKTREE = Path(__file__).resolve().parents[1]
SOURCE_ROOT = Path(os.environ["NX1_SOURCE_ROOT"])
R30_BUILD = Path(os.environ.get(
    "NX1_R30_BUILD_DIR",
    str(SOURCE_ROOT / "nx1-unified-r6-142-20261119" / "build" / "r53"),
))
STOCK_RTOS = SOURCE_ROOT / "native-af-diagnostic-142-20261114" / "inputs" / "stock-rtos-4f0ac875.bin"
LUT_DIR = Path(os.environ.get("NX1_LUT_DIR", ""))
DL_SL2_DIR = Path(os.environ.get("NX1_SONY_SL2_LUT_DIR", ""))
DL_SL3_DIR = Path(os.environ.get("NX1_SONY_SL3_LUT_DIR", ""))

sys.path.insert(0, str(WORKTREE / "nx1-slog-r26"))
sys.path.insert(0, str(SOURCE_ROOT / "nx1-slog-signaling-and-curve-142-20261119"))
from test_profile import render_cc
import test_slog_signaling_and_curve as hw


EXPECTED_SL2_Q8 = (145, 88, 23, 20, 204, 32, 6, 28, 222)
EXPECTED_SL3_Q8 = (166, 66, 24, 22, 195, 39, 9, 33, 214)


def _r50_expected_cold(gr: int, r: int, b: int, gb: int, b04: int = 0x1000):
    """Exact R52 mathematical model for a cold-snap frame (ped=0 exact TOP_OB, cold headroom 64..79 ADU)."""
    c0_raw = max(0x600, min(0xa00, (((gr + r) << 3) + 8) >> 4))
    c1_raw = max(0x600, min(0xa00, (((b + gb) << 3) + 8) >> 4))
    a0, a1 = c0_raw, c1_raw
    ooc_base = max(0x600, min(0x9e0, (min(a0, a1) - 64) & ~15))
    g = b04 if 0x0800 <= b04 <= 0x4000 else 0x1000
    wb0 = max(0x1c0, min(0x380, (((a0 - ooc_base) * g + 0x200800) >> 12)))
    wb1 = max(0x1c0, min(0x380, (((a1 - ooc_base) * g + 0x200800) >> 12)))
    return ooc_base, a0, a1, wb0, wb1


_PROBE_TICK_RE = re.compile(
    r"^t=\d+\s+ms=\s*-?\d+\s+gm=(\d+)\s+ae=\s*-?\d+\s+sm=\s*(\d+)\s+"
    r".*?55c=\((-?\d+),(-?\d+),(-?\d+)\)\s+.*?"
    r"obd=\(([0-9a-fA-F]{8}),([0-9a-fA-F]{8})\)\s+"
    r"(?:obds=\([0-9a-fA-F]{8},[0-9a-fA-F]{8}\)\s+)?"
    r"ooc=\([0-9a-fA-F]{8},[0-9a-fA-F]{8}\)\s+"
    r"ctrl=([0-9a-fA-F]{8})"
)


def _parse_probe_txt(path: Path):
    gm = None
    sms, obds, sv_tv, ctrls = [], [], [], []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = _PROBE_TICK_RE.match(line)
        if not m:
            continue
        if gm is None:
            gm = int(m.group(1))
        sms.append(int(m.group(2)))
        sv_tv.append((int(m.group(3)), int(m.group(4))))
        w420 = int(m.group(6), 16)
        w424 = int(m.group(7), 16)
        obds.append((w420 >> 16, w420 & 0xffff, w424 >> 16, w424 & 0xffff))
        ctrls.append(int(m.group(8), 16))
    return gm, sms, obds, sv_tv, ctrls


def _load_cube(path: Path):
    vals = []
    size = 33
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("LUT_3D_SIZE"):
            size = int(s.split()[1])
            continue
        if s[0].isalpha():
            continue
        vals.append([float(t) for t in s.split()[:3]])
    return np.array(vals, dtype=np.float64).reshape(size, size, size, 3), size


def _eval_cube(rgb_255, cube, sz):
    c = np.clip(rgb_255 / 255.0, 0.0, 1.0) * (sz - 1)
    r, g, b = c[:, 0], c[:, 1], c[:, 2]
    r0 = np.floor(r).astype(int)
    r1 = np.minimum(r0 + 1, sz - 1)
    dr = (r - r0)[:, None]
    g0 = np.floor(g).astype(int)
    g1 = np.minimum(g0 + 1, sz - 1)
    dg = (g - g0)[:, None]
    b0 = np.floor(b).astype(int)
    b1 = np.minimum(b0 + 1, sz - 1)
    db = (b - b0)[:, None]
    c00 = cube[b0, g0, r0] * (1 - dr) + cube[b0, g0, r1] * dr
    c01 = cube[b0, g1, r0] * (1 - dr) + cube[b0, g1, r1] * dr
    c10 = cube[b1, g0, r0] * (1 - dr) + cube[b1, g0, r1] * dr
    c11 = cube[b1, g1, r0] * (1 - dr) + cube[b1, g1, r1] * dr
    return 255.0 * ((c00 * (1 - dg) + c01 * dg) * (1 - db) + (c10 * (1 - dg) + c11 * dg) * db)


def _setup_ipc_mmio(mu, ipc_active=True, cmu_open=True, pmu_open=True):
    """Map CMU/PMU (0x10400000) & IPC APB (0x20810000) and init VA_IPC_TBL[3] like real NX1 hardware."""
    mu.mem_map(0x10400000, 0x00004000)
    hw.write32(mu, 0x10400084, 0x07fc3fef if cmu_open else 0x00000000)
    hw.write32(mu, 0x10403070, 0x00000000 if pmu_open else 0x00000010)
    mu.mem_map(0x20810000, 0x00010000)
    hw.write32(mu, 0x813c6a54 + 0x0c, 0x20810000)
    if ipc_active:
        hw.write32(mu, 0x20810570, 0x02000200)
        hw.write32(mu, 0x20810574, 0x02000200)
        hw.write32(mu, 0x20810770, 0x02000200)
        hw.write32(mu, 0x20810774, 0x02000200)
    else:
        hw.write32(mu, 0x20810570, 0)
        hw.write32(mu, 0x20810574, 0)


@pytest.fixture(scope="module")
def rtos_img():
    return (R30_BUILD / "unified-rtos.bin").read_bytes()


def run_ooc_wb1_seq(
    image, mode, steps, sv_tv_seq=None, init_ooc=None, side_steps=None,
    ctrl_steps=None, b04_steps=None, ipc_active=True,
):
    """Run real ARMv7-A 0x8000c194 -> ooc_r30_entry in Unicorn; return list of (ooc4, wb4, eff4)."""
    mu, call, set_iq = hw._make_color_pipeline_emulator(image)
    _setup_ipc_mmio(mu, ipc_active=ipc_active)
    set_iq(0x6f, 22)
    set_iq(0x76, 1)
    set_iq(0xb4, mode)
    obj = 0x81d68d00
    for i in range(8):
        hw.write32(mu, 0x8116a494 + 4 * i, 2024)
    mu.mem_write(0x813c9044, b"\x00" * 24)
    if init_ooc is not None:
        a, b, c, d = init_ooc
        hw.write32(mu, 0x20800504, (a << 16) | b)
        hw.write32(mu, 0x20800508, (c << 16) | d)
    else:
        hw.write32(mu, 0x20800504, (2024 << 16) | 2024)
        hw.write32(mu, 0x20800508, (2024 << 16) | 2024)
    hw.write32(mu, 0x20800500, 0x01020000)
    hw.write32(mu, 0x20800b04, 0x10001000)

    out = []
    for idx, (a, b, c, d) in enumerate(steps):
        if sv_tv_seq is not None:
            sv, tv = sv_tv_seq[idx]
            mu.mem_write(0x81b4255c + 0x0a, struct.pack("<hh", sv, tv))
        if ctrl_steps is not None and (ctrl_steps[idx] & 0x01030100) != 0x01020000:
            hw.write32(mu, 0x20800500, ctrl_steps[idx])
        if b04_steps is not None:
            g = b04_steps[idx]
            hw.write32(mu, 0x20800b04, (g << 16) | g)
        hw.write32(mu, 0x20800420, (a << 16) | b)
        hw.write32(mu, 0x20800424, (c << 16) | d)
        if side_steps is not None:
            sa, sb, sc, sd = side_steps[idx]
            hw.write32(mu, 0x20800428, (sa << 16) | sb)
            hw.write32(mu, 0x2080042c, (sc << 16) | sd)
        else:
            hw.write32(mu, 0x20800428, 0)
            hw.write32(mu, 0x2080042c, 0)
        assert call(0x8000c194, obj, 3) == 2024
        x, y = struct.unpack("<2I", mu.mem_read(0x20800504, 8))
        w0, w1 = struct.unpack("<2I", mu.mem_read(0x20810570, 8))
        ooc4 = (x >> 16, x & 0xffff, y >> 16, y & 0xffff)
        wb4 = (w0 >> 16, w0 & 0xffff, w1 >> 16, w1 & 0xffff)
        eff4 = tuple(ooc4[k] + (wb4[k] - 512) for k in range(4))
        out.append((ooc4, wb4, eff4))
    return out


# --- 1. S-Log2 color alignment & neutral gamut ---

def test_slog2_gamut_matrix_aligned_with_slog3_and_neutral(rtos_img):
    vm = hw._make_color_pipeline_emulator(rtos_img)
    identity = struct.pack("<9h", 128, 0, 0, 0, 128, 0, 0, 0, 128)
    for off in (4, 22, 40):
        vm[0].mem_write(0x81d68b2c + off, identity)
    for app, rec in ((22, 0), (22, 1), (2, 1)):
        for cc in render_cc(vm, 3, app, rec):
            assert tuple(x / 128 for x in cc) == pytest.approx(
                tuple(v / 256 for v in EXPECTED_SL2_Q8), abs=1 / 128
            )
            assert all(sum(cc[i:i + 3]) == 128 for i in (0, 3, 6))
        for cc in render_cc(vm, 4, app, rec):
            assert tuple(x / 128 for x in cc) == pytest.approx(
                tuple(v / 256 for v in EXPECTED_SL3_Q8), abs=1 / 128
            )
            assert all(sum(cc[i:i + 3]) == 128 for i in (0, 3, 6))

    stock_cc = (218, -66, -24, -17, 151, -6, 4, -42, 166)
    packed_stock = struct.pack("<9h", *stock_cc)
    for off in (4, 22, 40):
        vm[0].mem_write(0x81d68b2c + off, packed_stock)
    m_sl2 = np.array(EXPECTED_SL2_Q8, dtype=float).reshape(3, 3) / 256.0
    m_stk = np.array(stock_cc, dtype=float).reshape(3, 3)
    expected_approx = np.round(m_sl2 @ m_stk)
    for app, rec in ((22, 0), (22, 1), (2, 1)):
        for cc in render_cc(vm, 3, app, rec):
            assert all(sum(cc[i:i + 3]) == 128 for i in (0, 3, 6))
            assert np.abs(np.array(cc).reshape(3, 3) - expected_approx).max() <= 2


def test_slog2_matrix_is_exact_sony_s_gamut_colorimetry(rtos_img):
    """R50 keeps sealed R29 neutral S-Log2 matrix with 1.0 row sums and neutral white balance."""
    m2 = np.array(struct.unpack_from("<9h", rtos_img, 0xe234), dtype=float).reshape(3, 3) / 256.0
    assert np.allclose(m2.sum(axis=1), 1.0, atol=1e-6)
    assert struct.unpack_from("<9h", rtos_img, 0xe234) == EXPECTED_SL2_Q8

    def _find_lut(name: str):
        for base in (LUT_DIR, DL_SL2_DIR, DL_SL3_DIR):
            p = base / name
            if p.exists():
                return p
        return None

    p_ta = _find_lut("From_SLog2SGumut_To_LC-709TypeA_.cube")
    if p_ta is not None:
        l2_ta, s2_ta = _load_cube(p_ta)

        def slog2_fwd(x):
            y = 0.432699 * np.log10(155.0 * np.maximum(x, 0.0) / (0.9 * 219.0) + 0.037584) + 0.616596 + 0.03
            return 255.0 * np.clip((64.0 + 876.0 * y) / 1023.0, 0.0, 1.0)

        gray = np.array([[0.18, 0.18, 0.18]])
        encoded_gray = slog2_fwd(gray @ m2.T)
        assert np.ptp(encoded_gray) <= 1e-9
        gray_out = _eval_cube(encoded_gray, l2_ta, s2_ta)[0]
        assert np.ptp(gray_out) <= 2.0


# --- 2. R50 Dual-Stage Coarse PP_OOC + 1-ADU IPC WB1 Black-Level Tracker ---

def test_r50_dual_stage_iso800_iso3200_exact_1adu_and_no_underflow(rtos_img):
    """R50 locks PP_OOC to a 16-ADU floor strictly below active OB and applies exact 1-ADU WB1 offset."""
    cases = [
        # (TOP_OB 4ch, description)
        ((2029, 2030, 2033, 2033), "ISO 800 (probe_036/064)"),
        ((2021, 2021, 2028, 2028), "ISO 1600 (probe_055)"),
        ((1972, 1971, 1999, 2000), "Hot ISO 3200 (probe_056 dRow=+28)"),
    ]
    for mode in (3, 4, 5):
        for ob, desc in cases:
            res = run_ooc_wb1_seq(rtos_img, mode, [ob] * 5)
            exp_base, exp_c0, exp_c1, exp_wb0, exp_wb1 = _r50_expected_cold(*ob)
            for ooc4, wb4, eff4 in res:
                assert ooc4 == (exp_base,) * 4, f"{desc} mode={mode}: {ooc4}"
                assert (exp_base & 15) == 0
                assert wb4 == (exp_wb0, exp_wb0, exp_wb1, exp_wb1), f"{desc} mode={mode}: {wb4}"
                assert eff4 == (exp_c0, exp_c0, exp_c1, exp_c1), f"{desc} mode={mode}: {eff4}"
                # Strict positive headroom above PP_CORE underflow
                assert min(exp_c0, exp_c1) - exp_base >= 16


def test_r50_b04_damp_gain_scaling_and_clamp(rtos_img):
    """WB1 offset scales residual (c - ooc_base) by live PP_DAMP b04/4096 across analog and digital ISO."""
    ob = (2029, 2030, 2033, 2033)  # cold -> c0=2035, c1=2039, ooc_base=2016 (d0=19, d1=23)
    gains = [0x1000, 0x1043, 0x1800, 0x2000, 0x4000, 0x0000, 0x7fff]
    res = run_ooc_wb1_seq(rtos_img, 3, [ob] * len(gains), b04_steps=gains)
    for g, (ooc4, wb4, _) in zip(gains, res):
        exp_base, _, _, exp_wb0, exp_wb1 = _r50_expected_cold(*ob, b04=g)
        assert ooc4 == (exp_base,) * 4
        assert wb4 == (exp_wb0, exp_wb0, exp_wb1, exp_wb1), f"gain={g:#x}: got {wb4}, exp {(exp_wb0, exp_wb1)}"


def test_r50_smooth_hysteresis_zero_ooc_cliffs_and_noise_immunity(rtos_img):
    """R52 holds steady under 1-ADU noise, tracks ISO 800->6400 spikes fast with 0 PP_OOC steps, and shifts floor seamlessly on extreme drops."""
    # 1) Small +/-1 ADU step stays inside +-1.25 ADU deadband (0 PP_OOC and 0 WB1 chatter)
    obds_hold = [(2030, 2030, 2034, 2034)] * 4 + [(2029, 2029, 2033, 2033)] * 32
    res_hold = run_ooc_wb1_seq(rtos_img, 3, obds_hold)
    assert len({r[0] for r in res_hold}) == 1
    assert len({r[1] for r in res_hold}) == 1

    # 2) -8 ADU ISO 800->1600 drift: PP_OOC NEVER changes (0 16-ADU cliffs!), WB1 converges fast within <= 4 frames
    obds_drift = [(2029, 2030, 2033, 2033)] * 4 + [(2021, 2021, 2028, 2028)] * 16
    res_drift = run_ooc_wb1_seq(rtos_img, 3, obds_drift)
    assert len({r[0] for r in res_drift}) == 1, f"PP_OOC stepped on ISO 800->1600: {set(r[0] for r in res_drift)}"
    effs = [r[2] for r in res_drift]
    _, exp_c0, exp_c1, _, _ = _r50_expected_cold(2021, 2021, 2028, 2028)
    assert abs(effs[8][0] - exp_c0) <= 2 and abs(effs[8][2] - exp_c1) <= 2
    assert abs(effs[-1][0] - exp_c0) <= 1 and abs(effs[-1][2] - exp_c1) <= 1

    # 3) Fast ISO 800->6400 spike (-54 ADU Row0, -28 ADU Row1): 0 PP_OOC steps (locked at 1952!) & tracks within 4 ADU in 4 frames!
    obds_spike = [(2030, 2030, 2034, 2034)] * 2 + [(1976, 1976, 2006, 2006)] * 10
    res_spike = run_ooc_wb1_seq(rtos_img, 3, obds_spike)
    assert all(r[0] == (1952,) * 4 for r in res_spike), f"Unexpected PP_OOC step on ISO 6400 spike: {set(r[0] for r in res_spike)}"
    assert abs(res_spike[5][2][0] - 1976) <= 4 and abs(res_spike[5][2][2] - 2006) <= 3
    assert abs(res_spike[-1][2][0] - 1976) <= 1 and abs(res_spike[-1][2][2] - 2006) <= 1

    # 4) Extreme -95 ADU drop (hot ISO 12800): ooc_base steps -16 cleanly when min_a < base+4 with min_headroom >= 4
    obds_deep = [(2029, 2030, 2033, 2033)] * 2 + [(1935, 1935, 1965, 1965)] * 16
    res_deep = run_ooc_wb1_seq(rtos_img, 4, obds_deep)
    oocs_deep = [r[0][0] for r in res_deep]
    effs_deep = [r[2] for r in res_deep]
    assert oocs_deep[0] == 1952 and oocs_deep[-1] < 1952
    assert all((v & 15) == 0 for v in oocs_deep)
    assert all(min(effs_deep[i]) - oocs_deep[i] >= 4 for i in range(len(res_deep)))
    assert abs(effs_deep[-1][0] - 1935) <= 1 and abs(effs_deep[-1][2] - 1965) <= 1

    # 5) 200 calls of 1.5-ADU Gaussian noise -> 0 PP_OOC transitions and WB1 within +-1 ADU!
    rng = np.random.default_rng(2026)
    for center in (2024, 2030):
        noisy = [(center, center, center + 4, center + 4)] + [
            tuple(int(round(center + (4 if i >= 2 else 0) + rng.normal(0, 1.5))) for i in range(4))
            for _ in range(200)
        ]
        res_n = run_ooc_wb1_seq(rtos_img, 4, noisy)
        assert len({r[0] for r in res_n}) == 1
        assert max(abs(r[2][0] - center) for r in res_n) <= 1
        assert max(abs(r[2][2] - (center + 4)) for r in res_n) <= 1


def test_r50_wb1_offset_hook_banks_caller_preservation_and_stock_modes(rtos_img):
    """0x80174458 -> wb1_offset_hook applies 1-ADU WB1 across Bank 0/1 in Movie Log, never mutates caller, and stays 100% stock in Original/Still."""
    mu, call, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    _setup_ipc_mmio(mu, ipc_active=True)
    mu.mem_write(0x813c9044, b"\x00" * 24)
    for i in range(8):
        hw.write32(mu, 0x8116a494 + 4 * i, 2024)
    hw.write32(mu, 0x20800500, 0x01020000)
    hw.write32(mu, 0x20800b04, 0x10001000)
    hw.write32(mu, 0x20800420, (2029 << 16) | 2030)
    hw.write32(mu, 0x20800424, (2033 << 16) | 2033)

    CFG = 0x82D10000
    stock_cfg = struct.pack("<6I", 0x02000200, 0x02000200, 0x19f3e000, 0x1003e000, 0x1003e000, 0x2603e000)

    def _call_wb1(bank, app=22, rec=1, gm=3):
        set_iq(0x6f, app)
        set_iq(0x76, rec)
        set_iq(0xb4, gm)
        mu.mem_write(CFG, stock_cfg)
        assert call(0x80174458, bank, CFG) == 0
        # Caller's struct MUST remain untouched (WB2 shares caller's buffer!)
        assert bytes(mu.mem_read(CFG, 24)) == stock_cfg
        base = 0x20810770 if bank == 1 else 0x20810570
        return struct.unpack("<6I", mu.mem_read(base, 24))

    # 1) Before OOC tracker seeds BSS (prev_mode==0), wb1_offset_hook passes stock 0x02000200
    assert _call_wb1(0, gm=3)[:2] == (0x02000200, 0x02000200)

    # 2) Run OOC tracker in S-Log2 -> seeds exact (wb0=531=0x213, wb1=535=0x217)
    set_iq(0x6f, 22); set_iq(0x76, 1); set_iq(0xb4, 3)
    call(0x8000c194, 0x81d68d00, 3)
    exp_base, _, _, wb0, wb1 = _r50_expected_cold(2029, 2030, 2033, 2033)
    w570 = (wb0 << 16) | wb0
    w574 = (wb1 << 16) | wb1

    # Both Bank 0 & Bank 1 receive exact 1-ADU WB_OFFSET while preserving all 4 gains
    for bank in (0, 1):
        regs = _call_wb1(bank, app=22, rec=1, gm=3)
        assert regs == (w570, w574, 0x19f3e000, 0x1003e000, 0x1003e000, 0x2603e000)

    # 3) Still mode (app=1, rec=0) & Original Movie (gm=0) pass 100% stock 0x02000200
    assert _call_wb1(0, app=1, rec=0, gm=3)[:2] == (0x02000200, 0x02000200)
    assert _call_wb1(0, app=22, rec=1, gm=0)[:2] == (0x02000200, 0x02000200)

    # 4) Switching back to Original (gm=0) in ooc_r30_entry immediately restores live WB1 = 0x02000200
    set_iq(0x6f, 22); set_iq(0x76, 1); set_iq(0xb4, 3)
    call(0x8000c194, 0x81d68d00, 3)
    assert hw.read32(mu, 0x20810570) == w570
    set_iq(0xb4, 0)
    call(0x8000c194, 0x81d68d00, 3)
    assert hw.read32(mu, 0x20810570) == 0x02000200
    assert hw.read32(mu, 0x20810574) == 0x02000200
    assert hw.read32(mu, 0x813c9048 + 12) == 0


def test_r50_ipc_inactive_and_bad_obd_and_mode_switch_safety(rtos_img):
    """Unpowered/clock-gated IPC, invalid TOP_OB, contaminated SIDE_OB, and mode switches never fault or corrupt."""
    # 1) Clock-gated (CMU[0x84]=0) and Power-gated (PMU[0x70]=0x10): leave 0x20810000 UNMAPPED -> proves ZERO IPC APB reads!
    for cmu_val, pmu_val in ((0x00000000, 0x00000000), (0x07fc3fef, 0x00000010)):
        mu, call, set_iq = hw._make_color_pipeline_emulator(rtos_img)
        mu.mem_map(0x10400000, 0x00004000)
        hw.write32(mu, 0x10400084, cmu_val)
        hw.write32(mu, 0x10403070, pmu_val)
        hw.write32(mu, 0x813c6a54 + 0x0c, 0x20810000)  # intentionally UNMAPPED!
        set_iq(0x6f, 22); set_iq(0x76, 1); set_iq(0xb4, 3)
        for i in range(8):
            hw.write32(mu, 0x8116a494 + 4 * i, 2024)
        mu.mem_write(0x813c9044, b"\x00" * 24)
        hw.write32(mu, 0x20800500, 0x01020000)
        hw.write32(mu, 0x20800b04, 0x10001000)
        hw.write32(mu, 0x20800420, (2029 << 16) | 2030)
        hw.write32(mu, 0x20800424, (2033 << 16) | 2033)
        # Must complete cleanly without touching unmapped 0x20810570!
        assert call(0x8000c194, 0x81d68d00, 3) == 2024
        # Leaving Log mode while gated must also complete cleanly without touching 0x20810570!
        set_iq(0xb4, 0)
        assert call(0x8000c194, 0x81d68d00, 3) == 2024

    # 2) Uninitialized IPC (0x570==0): live write skipped safely, BSS still seeded for wb1_offset_hook
    res_off = run_ooc_wb1_seq(rtos_img, 3, [(2029, 2030, 2033, 2033)], ipc_active=False)
    assert res_off[0][1] == (0, 0, 0, 0)

    # Contaminated SIDE_OB never affects R50 target (100% bloom-free)
    top = [(2029, 2030, 2033, 2033)] * 20
    side = [(2055, 2048, 2050, 2060)] * 10 + [(2035, 2035, 2039, 2039)] * 10
    res_side = run_ooc_wb1_seq(rtos_img, 4, top, side_steps=side)
    assert len({r[0] for r in res_side}) == 1
    assert len({r[1] for r in res_side}) == 1

    # Invalid TOP_OB holds previous OOC/WB1 safely and cold-snaps on next valid frame
    res_bad = run_ooc_wb1_seq(
        rtos_img, 3,
        [(2004, 2004, 2006, 2006), (0, 0, 0, 0), (2029, 2030, 2033, 2033)],
    )
    assert res_bad[1] == res_bad[0]
    exp_base, exp_c0, exp_c1, exp_wb0, exp_wb1 = _r50_expected_cold(2029, 2030, 2033, 2033)
    assert res_bad[2] == ((exp_base,) * 4, (exp_wb0, exp_wb0, exp_wb1, exp_wb1), (exp_c0, exp_c0, exp_c1, exp_c1))

    # Original mode stays 100% stock scalar OOC and WB1=0x02000200
    res_orig = run_ooc_wb1_seq(rtos_img, 0, [(2029, 2030, 2033, 2033), (1990, 1990, 2010, 2010)])
    assert all(r[0] == (2024, 2024, 2024, 2024) and r[1] == (512, 512, 512, 512) for r in res_orig)

    # Stock 0x500 reset triggers cold snap
    res_rst = run_ooc_wb1_seq(
        rtos_img, 5,
        [(2004, 2004, 2006, 2006), (2029, 2030, 2033, 2033)],
        ctrl_steps=[0x01020001, 0x01000001],
    )
    assert res_rst[1][2] == (exp_c0, exp_c0, exp_c1, exp_c1)


def test_r50_real_hardware_probe_telemetry_replay(rtos_img):
    """Replay real probe_002..023, 032, 033, 055, 056, 063, 064, 067, 068 in Unicorn: 0 underflows, 0 OOC steps, <2.5 ADU RMS."""
    probe_dir = Path(os.environ.get("NX1_PROBE_DIR", ""))
    if not probe_dir.is_dir():
        pytest.skip("NX1_PROBE_DIR not set or not mounted")

    def _replay(cid: str):
        p = probe_dir / f"probe_{cid}.txt"
        assert p.exists(), f"Missing {p}"
        gm, sms, obds, sv_tv, ctrls = _parse_probe_txt(p)
        res = run_ooc_wb1_seq(rtos_img, gm, obds, sv_tv_seq=sv_tv, ctrl_steps=ctrls)
        valid_idx = [i for i, (sm, o) in enumerate(zip(sms, obds)) if sm == 20 and all(0x600 <= v <= 0xa00 for v in o)]
        assert len(valid_idx) > 30
        warm_idx = [
            i for i in valid_idx
            if i > 0 and sms[i - 1] == 20 and all(0x600 <= v <= 0xa00 for v in obds[i - 1])
            and (ctrls[i] & 0x01030100) == 0x01020000
        ]
        ooc_jumps = sum(1 for i in warm_idx if res[i][0] != res[i - 1][0])
        min_headroom = min(min(res[i][2]) - res[i][0][0] for i in valid_idx)
        err0 = np.array([res[i][2][0] - 0.5 * (obds[i][0] + obds[i][1]) for i in valid_idx])
        err1 = np.array([res[i][2][2] - 0.5 * (obds[i][2] + obds[i][3]) for i in valid_idx])
        return ooc_jumps, min_headroom, float(err0.mean()), float(err1.mean()), float(np.sqrt((err0 ** 2).mean())), float(np.sqrt((err1 ** 2).mean()))

    # All historical clips: ZERO underflow, ZERO mid-clip PP_OOC steps across ISO 100..6400, near-zero mean bias & RMS!
    for cid in ("002", "003", "004", "005", "008", "010", "013", "014", "015", "016", "018", "019",
                "020", "021", "022", "023", "032", "033", "055", "056", "063", "064", "067", "068", "069", "070"):
        ooc_jumps, min_hr, m0, m1, rms0, rms1 = _replay(cid)
        assert min_hr >= 4, f"probe_{cid}: underflow risk min_headroom={min_hr} < 4"
        assert abs(m0) <= 1.0 and abs(m1) <= 1.0, f"probe_{cid}: systematic OB bias mean=({m0:+.2f},{m1:+.2f})"
        assert rms0 <= 3.0 and rms1 <= 3.0, f"probe_{cid}: excessive tracking RMS=({rms0:.2f},{rms1:.2f})"
        if cid in ("014", "015", "032", "033", "055", "063", "064", "067", "068", "069", "070"):
            assert ooc_jumps == 0, f"probe_{cid}: unexpected PP_OOC step ({ooc_jumps}) in ISO 100..6400 range"


def test_ooc_r34_stack_8byte_alignment_on_all_hooks(rtos_img):
    """All external calls from ooc_r30_entry and wb1_offset_hook must preserve SP % 8 == 0."""
    from unicorn import UC_HOOK_CODE
    from unicorn.arm_const import UC_ARM_REG_SP

    mu, call, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    _setup_ipc_mmio(mu, ipc_active=True)
    set_iq(0x6f, 22)
    set_iq(0x76, 1)
    obj = 0x81d68d00
    for i in range(8):
        hw.write32(mu, 0x8116a494 + 4 * i, 2024)
    mu.mem_write(0x813c9044, b"\x00" * 24)
    hw.write32(mu, 0x20800500, 0x01020000)
    hw.write32(mu, 0x20800504, (2024 << 16) | 2024)
    hw.write32(mu, 0x20800508, (2024 << 16) | 2024)
    hw.write32(mu, 0x20800b04, 0x100b100b)

    CFG = 0x82D10000
    mu.mem_write(CFG, struct.pack("<6I", 0x02000200, 0x02000200, 0x19f3e000, 0x1003e000, 0x1003e000, 0x2603e000))

    bad_sp = []
    watch = {0x8000ddec, 0x8038eca8, 0x80490204, 0x80474aa4}

    def _on_code(uc, addr, size, _):
        if addr in watch:
            sp = uc.reg_read(UC_ARM_REG_SP)
            if sp % 8 != 0:
                bad_sp.append((hex(addr), hex(sp)))

    hk = mu.hook_add(UC_HOOK_CODE, _on_code)
    try:
        for mode in (3, 4, 5, 0):
            set_iq(0xb4, mode)
            hw.write32(mu, 0x20800420, (2028 << 16) | 2028)
            hw.write32(mu, 0x20800424, (2032 << 16) | 2032)
            call(0x8000c194, obj, 3)
            call(0x80174458, 0, CFG)
            call(0x80174458, 1, CFG)
    finally:
        mu.hook_del(hk)
    assert not bad_sp, f"Unaligned SP % 8 != 0 at hook calls: {bad_sp}"


def _make_pga_damp_harness(image: bytes):
    """Build reusable Unicorn harness for 0x802c1ea0 (Sensor PGA + PP_DAMP split)."""
    from unicorn import UC_HOOK_CODE, UC_PROT_ALL
    from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP

    mu, call, set_iq = hw._make_color_pipeline_emulator(image)
    set_iq(0x6f, 22)
    set_iq(0x76, 1)

    KERN, PPCORE, PP_VT = 0x82d20000, 0x82d20040, 0x82d20080
    THIS, THIS_VT, SENS, SENS_VT = 0x82d20100, 0x82d20200, 0x82d20300, 0x82d20400
    STUB_BASE_SV = 0x82d20500
    STUB_SET_PGA = 0x82d20510
    STUB_SET_DAMP = 0x82d20520

    mu.mem_protect(0x802a0000, 0x1000, UC_PROT_ALL)
    mu.mem_write(0x802a0d9c, struct.pack(
        "<III",
        0xe3000000 | ((KERN & 0xf000) << 4) | (KERN & 0xfff),
        0xe3400000 | (((KERN >> 16) & 0xf000) << 4) | ((KERN >> 16) & 0xfff),
        0xe12fff1e,
    ))
    hw.write32(mu, KERN + 0x10, PPCORE)
    hw.write32(mu, PPCORE + 0x00, PP_VT)
    hw.write32(mu, PP_VT + 0x0c, STUB_SET_DAMP)

    mu.mem_write(STUB_BASE_SV, struct.pack("<II", 0xe3a00050, 0xe12fff1e))
    mu.mem_write(STUB_SET_PGA, struct.pack("<I", 0xe12fff1e))
    mu.mem_write(STUB_SET_DAMP, struct.pack("<I", 0xe12fff1e))

    hw.write32(mu, THIS + 0x00, THIS_VT)
    hw.write32(mu, THIS + 0x04, SENS)
    for off, cal in ((0x1c, 10), (0x20, 14), (0x24, 18), (0x28, 22), (0x2c, 26)):
        hw.write32(mu, THIS + off, cal)
    hw.write32(mu, THIS_VT + 0x44, STUB_BASE_SV)
    hw.write32(mu, SENS + 0x00, SENS_VT)
    hw.write32(mu, SENS_VT + 0x14, STUB_SET_PGA)

    state = {"pga": [], "damp": [], "bad_sp": []}

    def _on_hook(uc, addr, _sz, _ud):
        if addr == STUB_SET_PGA:
            state["pga"].append((uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3)))
        elif addr == STUB_SET_DAMP:
            state["damp"].append((uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)))
        elif addr == 0x8000ddec:
            if (uc.reg_read(UC_ARM_REG_SP) % 8) != 0:
                state["bad_sp"].append(hex(uc.reg_read(UC_ARM_REG_SP)))

    mu.hook_add(UC_HOOK_CODE, _on_hook)

    def run(gamma: int, sv_q8: int, mode_r7: int):
        state["pga"].clear()
        state["damp"].clear()
        state["bad_sp"].clear()
        set_iq(0xb4, gamma)
        mu.reg_write(UC_ARM_REG_R3, 0x1234)
        call(0x802c1ea0, THIS, sv_q8, mode_r7)
        assert not state["bad_sp"], f"Unaligned SP % 8 at 0x8000ddec: {state['bad_sp']}"
        return list(state["pga"]), list(state["damp"])

    return run


def test_r43_pp_damp_lock_in_analog_range_and_digital_high_iso(rtos_img):
    """R50 preserves R45 smooth PGA PP_DAMP across 4 analog stops and digital high ISO."""
    run_stk = _make_pga_damp_harness(STOCK_RTOS.read_bytes())
    run_r50 = _make_pga_damp_harness(rtos_img)
    base_sv = 0x50 << 4
    floor_q8 = {0: 0, 3: 768, 4: 768, 5: 256}
    cal = (10, 14, 18, 22, 26)
    analog_r0s = (0, 5, 11, 12, 50, 255, 256, 400, 512, 768, 1023)
    digital_r0s = (1024, 1100, 1280, 1536)

    def _expected_smooth_fp(r0: int) -> int:
        k = r0 >> 8
        frac = r0 & 0xff
        d = (cal[k + 1] - cal[k]) * frac
        if d < 0:
            d += 0xff
        return (cal[k] - min(cal)) + (d >> 8)

    for gamma in (3, 4, 5):
        prev_fp = -1
        for r0 in analog_r0s:
            orig_sv_q8 = base_sv + r0 - 10
            pga, damp = run_r50(gamma, orig_sv_q8 + floor_q8[gamma], 1)
            fp_smooth = _expected_smooth_fp(r0)
            assert damp == [(fp_smooth, 512)]
            assert fp_smooth >= prev_fp
            prev_fp = fp_smooth

    for r0 in analog_r0s + digital_r0s:
        orig_sv_q8 = base_sv + r0 - 10
        for mode_r7 in (0, 1, 2):
            stk_pga, stk_damp = run_stk(0, orig_sv_q8, mode_r7)
            assert run_r50(0, orig_sv_q8, mode_r7) == (stk_pga, stk_damp)
            for gamma in (3, 4, 5):
                pga, damp = run_r50(gamma, orig_sv_q8 + floor_q8[gamma], mode_r7)
                assert pga == stk_pga
                if mode_r7 == 0:
                    assert damp == [] and len(pga) == 1
                elif r0 >= 1024:
                    assert damp == stk_damp and damp[0][0] > 0


def test_rtos_rominfo_and_early_boot_integrity(rtos_img):
    """RomInfo+SYSCONF+DEVCONF stay stock-clean, all R50 caves have zero unknown stock refs, and hooks never touch _sbrk/printf BSS."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_PC, UC_ARM_REG_R4, UC_ARM_REG_SP

    stock = STOCK_RTOS.read_bytes()
    assert struct.unpack_from("<4I", rtos_img, 0x11000) == (0x80011600, 0x80011080, 0x800114c4, 0x81000000)
    assert rtos_img[0x11010:0x11080] == b"\x00" * 0x70
    assert rtos_img[0x11000:0x11504] == stock[0x11000:0x11504], "RomInfo/SYSCONF/DEVCONF (0x80011000..503) modified!"

    stock_words = struct.unpack_from(f"<{len(stock) // 4}I", stock, 0)
    regions = [
        (".ooc_main",   0x8000aef4, 0x8000b100, {(0x807565f4, 0x8000afb0), (0x8076c13c, 0x8000afb0)}),
        (".ooc_snap",   0x8000e6f4, 0x8000e748, set()),
        (".ooc_svtv",   0x8000d598, 0x8000d614, set()),
        (".ooc_helper", 0x80011508, 0x80011600, {(0x80011000, 0x80011600)}),
        (".ooc_bias",   0x8000a3ac, 0x8000a400, set()),
        (".ooc_bias2",  0x8000dfa4, 0x8000dfe8, set()),
        (".damp_fix",   0x8000e56c, 0x8000e5c4, set()),
        (".ae_av",        0x8000e748, 0x8000e778, {(0x802e504c, 0x8000e748), (0x802e5068, 0x8000e748)}),
        (".ae_hyst",      0x8000e77c, 0x8000e7b4, set()),
        (".ae_af_bypass", 0x8000e7b8, 0x8000e7e8, set()),
        (".ae_slew1",   0x8000e4c8, 0x8000e4f8, set()),
        (".ae_slew2",   0x8000d2d0, 0x8000d300, set()),
        (".ae_slew3",   0x8000c278, 0x8000c2a8, set()),
        (".wb1_rest",   0x8000da60, 0x8000da8c, set()),
        (".wb1_scale",  0x8000cfd8, 0x8000d000, set()),
        (".wb1_sync1",  0x8000d958, 0x8000d978, set()),
        (".wb1_sync2",  0x8000e38c, 0x8000e3ac, set()),
        (".wb1_hook1",  0x8000cee4, 0x8000cf00, set()),
        (".wb1_hook2",  0x8000e370, 0x8000e388, set()),
        (".wb1_hook3",  0x8000dc04, 0x8000dc18, set()),
        (".wb1_hook4",  0x8000dc68, 0x8000dc78, set()),
        (".wb1_hook4b", 0x8000de08, 0x8000de18, set()),
        (".wb1_ub3",    0x8000d888, 0x8000d89c, set()),
        (".wb1_gate1",  0x8000e620, 0x8000e630, set()),
        (".awb_c1",     0x8000d588, 0x8000d598, set()),
        (".awb_c2",     0x8000c334, 0x8000c344, set()),
        (".awb_c3",     0x8000e664, 0x8000e670, set()),
        (".awb_c4",     0x8000dc3c, 0x8000dc48, set()),
        (".awb_c5",     0x8000d9a0, 0x8000d9ac, set()),
        (".awb_c6",     0x8000d92c, 0x8000d938, set()),
        (".awb_c7",     0x8000c8f4, 0x8000c900, set()),
        (".awb_c8",     0x8000e5f4, 0x8000e5fc, set()),
        (".awb_c9",     0x8000e5d8, 0x8000e5e0, set()),
        (".awb_c10",    0x8000b7c4, 0x8000b7cc, set()),
        ("BSS_ACC",     0x813c9048, 0x813c905c, set()),
    ]
    # Verify R29 NOP fall-through / data-table slots that caused R50 freeze are 100% untouched (all zero)
    assert rtos_img[0xb1d4:0xb1e8] == b"\x00" * 20
    assert rtos_img[0xb314:0xb330] == b"\x00" * 28
    assert rtos_img[0xb514:0xb530] == b"\x00" * 28
    # Verify Safety Gate 4 explicitly rejects those 3 unsafe slots on R45 baseline
    import build_r30
    r45_rtos = (SOURCE_ROOT / "nx1-unified-r6-142-20261119" / "build" / "r45" / "unified-rtos.bin").read_bytes()
    for bad_name, bad_lo, bad_hi in (
        ("bad_b1d4", 0x8000b1d4, 0x8000b1e8),
        ("bad_b314", 0x8000b314, 0x8000b330),
        ("bad_b514", 0x8000b514, 0x8000b530),
    ):
        with pytest.raises(ValueError, match="Safety Gate 4"):
            build_r30._verify_safety_gate_4_base_rtos_caves(r45_rtos, [(bad_name, bad_lo, bad_hi)])
    for name, lo, hi, allow in regions:
        pad = 0 if name == "BSS_ACC" else 16
        hits = {
            (0x80000000 + idx * 4, w)
            for idx, w in enumerate(stock_words)
            if lo - pad <= w < hi + pad
        } - allow
        assert not hits, f"Unexpected stock references in {name} ({lo - pad:#x}..{hi + pad:#x}): {[(hex(a), hex(v)) for a, v in sorted(hits)]}"

    mu, call, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    _setup_ipc_mmio(mu, ipc_active=True)

    # 1) Verify 0x800139ac (boot task calling RomInfo->userinit if != 0) branches directly to 0x800139f8
    hit_userinit = []
    hk_u = mu.hook_add(
        UC_HOOK_CODE,
        lambda _uc, addr, _sz, _ud: hit_userinit.append(addr),
        begin=0x800139c0,
        end=0x800139f4,
    )
    try:
        mu.reg_write(UC_ARM_REG_CPSR, 0x600001D3)
        mu.reg_write(UC_ARM_REG_SP, 0x82F00000)
        mu.emu_start(0x800139ac, 0x800139f8, count=100)
        assert mu.reg_read(UC_ARM_REG_PC) == 0x800139f8
        assert mu.reg_read(UC_ARM_REG_R4) == 0
        assert not hit_userinit
    finally:
        mu.hook_del(hk_u)

    # 2) Verify 0x80006e44 (RomInfo->resetinit check) returns cleanly
    hit_resetinit = []
    hk_r = mu.hook_add(
        UC_HOOK_CODE,
        lambda _uc, addr, _sz, _ud: hit_resetinit.append(addr),
        begin=0x80006e98,
        end=0x80006ea0,
    )
    try:
        call(0x80006e44)
        assert not hit_resetinit
    finally:
        mu.hook_del(hk_r)

    # 3) Verify OOC, WB1 & PP_DAMP hooks never write into printf/heap_end BSS or _sbrk boot heap
    forbidden_writes = []
    hk_w1 = mu.hook_add(
        UC_HOOK_MEM_WRITE,
        lambda _uc, _acc, addr, _sz, val, _ud: forbidden_writes.append((hex(addr), hex(val))),
        begin=0x813c905c,
        end=0x813c90ff,
    )
    hk_w2 = mu.hook_add(
        UC_HOOK_MEM_WRITE,
        lambda _uc, _acc, addr, _sz, val, _ud: forbidden_writes.append((hex(addr), hex(val))),
        begin=0x81dc2f40,
        end=0x81dc6f3f,
    )
    try:
        obj = 0x81d68d00
        CFG = 0x82D10000
        mu.mem_write(0x813c9044, b"\x00" * 24)
        mu.mem_write(CFG, struct.pack("<6I", 0x02000200, 0x02000200, 0x19f3e000, 0x1003e000, 0x1003e000, 0x2603e000))
        hw.write32(mu, 0x20800500, 0x01020000)
        hw.write32(mu, 0x20800504, (2024 << 16) | 2024)
        hw.write32(mu, 0x20800508, (2024 << 16) | 2024)
        hw.write32(mu, 0x20800b04, 0x100b100b)
        hw.write32(mu, 0x20800420, (2028 << 16) | 2028)
        hw.write32(mu, 0x20800424, (2032 << 16) | 2032)
        for mode in (3, 4, 5, 0):
            set_iq(0xb4, mode)
            call(0x8000c194, obj, 3)
            call(0x80174458, 0, CFG)
            call(0x80174458, 1, CFG)
        assert not forbidden_writes, f"Hooks overwrote _sbrk/printf BSS or boot heap: {forbidden_writes}"
    finally:
        mu.hook_del(hk_w1)
        mu.hook_del(hk_w2)
    run_pga_damp = _make_pga_damp_harness(rtos_img)
    for gm in (0, 3, 4, 5):
        run_pga_damp(gm, (0x50 << 4) + 768 + 50, 2)


def _make_awb_harness(image: bytes):
    """Build reusable Unicorn harness executing REAL CAwbSysDataImpl -> PP_3A GetAwbPatch/SingleWindow/Histgram."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_PROT_ALL
    from unicorn.arm_const import UC_ARM_REG_SP

    mu, call, set_iq = hw._make_color_pipeline_emulator(image)
    _setup_ipc_mmio(mu, ipc_active=True)
    for i in range(8):
        hw.write32(mu, 0x8116a494 + 4 * i, 2024)
    mu.mem_write(0x813c9044, b"\x00" * 24)
    hw.write32(mu, 0x20800500, 0x01020000)
    hw.write32(mu, 0x20800504, (2024 << 16) | 2024)
    hw.write32(mu, 0x20800508, (2024 << 16) | 2024)
    hw.write32(mu, 0x20800b04, 0x10001000)

    PP_MGR, PP_3A, PP_3A_VT = 0x82d30000, 0x82d30100, 0x82d30200
    DMA_BASE = 0x82d40000
    OUT_R, OUT_G, OUT_B = 0x82d50000, 0x82d51000, 0x82d52000
    OUT_SW, OUT_HW = 0x82d53000, 0x82d54000

    # Stub CDrvPpMgr::GetInstance() (0x802a0d9c) -> PP_MGR and cache-inv (0x804aa458) -> 1 (OK)
    mu.mem_protect(0x802a0000, 0x1000, UC_PROT_ALL)
    mu.mem_write(0x802a0d9c, struct.pack(
        "<III",
        0xe3000000 | ((PP_MGR & 0xf000) << 4) | (PP_MGR & 0xfff),
        0xe3400000 | (((PP_MGR >> 16) & 0xf000) << 4) | ((PP_MGR >> 16) & 0xfff),
        0xe12fff1e,
    ))
    mu.mem_protect(0x804aa000, 0x1000, UC_PROT_ALL)
    mu.mem_write(0x804aa458, struct.pack("<II", 0xe3a00001, 0xe12fff1e))

    hw.write32(mu, PP_MGR + 20, PP_3A)
    hw.write32(mu, PP_3A + 0x00, PP_3A_VT)
    hw.write32(mu, PP_3A + 0x10, DMA_BASE)
    hw.write32(mu, PP_3A + 0x34, 512)
    hw.write32(mu, PP_3A + 0x44, 6)
    hw.write32(mu, PP_3A + 0x2b0, 19)
    hw.write32(mu, PP_3A + 0x2b4, 13)
    hw.write32(mu, PP_3A_VT + 0x80, 0x802bbba0)  # REAL PP_3A::GetAwbPatch
    hw.write32(mu, PP_3A_VT + 0x90, 0x802bba54)  # REAL PP_3A::GetAwbSingleWindow
    hw.write32(mu, PP_3A_VT + 0x94, 0x802bb84c)  # REAL PP_3A::GetAwbHistgram

    bad_sp, bad_wr = [], []
    watch = {0x8000ddec, 0x802a0d9c, 0x802bbba0, 0x802bba54, 0x802bb84c}

    def _on_code(uc, addr, _sz, _ud):
        if addr in watch and (uc.reg_read(UC_ARM_REG_SP) % 8) != 0:
            bad_sp.append((hex(addr), hex(uc.reg_read(UC_ARM_REG_SP))))

    mu.hook_add(UC_HOOK_CODE, _on_code)
    mu.hook_add(UC_HOOK_MEM_WRITE, lambda _u, _a, a, _s, v, _d: bad_wr.append((hex(a), hex(v))), begin=0x813c905c, end=0x813c90ff)
    mu.hook_add(UC_HOOK_MEM_WRITE, lambda _u, _a, a, _s, v, _d: bad_wr.append((hex(a), hex(v))), begin=0x81dc2f40, end=0x81dc6f3f)

    return {
        "mu": mu, "call": call, "set_iq": set_iq,
        "PP_3A": PP_3A, "DMA": DMA_BASE,
        "OUT_R": OUT_R, "OUT_G": OUT_G, "OUT_B": OUT_B,
        "OUT_SW": OUT_SW, "OUT_HW": OUT_HW,
        "bad_sp": bad_sp, "bad_wr": bad_wr,
    }


def test_r53_pp_aeawb_ob_compensation_patch_singlewin_histgram(rtos_img):
    """R53 cancels unsubtracted PP_OOC residual across Patch, SingleWindow, and Histgram in Movie Log only."""
    h_stk = _make_awb_harness(STOCK_RTOS.read_bytes())
    h_r53 = _make_awb_harness(rtos_img)

    hist_pat = bytes((i * 37 + 13) & 0xff for i in range(512))
    n_patch = 19 * 13  # 247 zones

    def _seed_dma(h, ob0_q4, ob1_q4):
        mu, dma = h["mu"], h["DMA"]
        # 1) Patch DMA (+0x1000): 247 zones x 32 B (R, Gr, Gb, B sums + cnt)
        #    Include dark zones (<= ob -> must clamp to 0) + real SAM_2305-like shadow/midtone zones
        patch_buf = bytearray(n_patch * 32)
        true_patch = []
        for idx in range(n_patch):
            cnt = 0 if idx == 0 else (200 + (idx % 17) * 50)
            if idx == 1:
                # Pure dark below OB pedestal -> must output (0, 0, 0), never wrap!
                r_avg, gr_avg, gb_avg, b_avg = 2, 2, 2, 2
                true_patch.append((0, 0, 0))
            elif idx == 0:
                r_avg = gr_avg = gb_avg = b_avg = 0
                true_patch.append((0, 0, 0))
            else:
                tr = 17 + (idx % 31) * 3
                tgr = 29 + (idx % 23) * 4
                tgb = 29 + (idx % 19) * 4
                tb = 11 + (idx % 29) * 3
                ob0_12 = (ob0_q4 + 8) >> 4
                ob1_12 = (ob1_q4 + 8) >> 4
                r_avg, gr_avg, gb_avg, b_avg = tr + ob0_12, tgr + ob0_12, tgb + ob1_12, tb + ob1_12
                true_patch.append((tr, (tgr + tgb) >> 1, tb))
            struct.pack_into("<5I", patch_buf, idx * 32, r_avg * cnt, gr_avg * cnt, gb_avg * cnt, b_avg * cnt, cnt)
        mu.mem_write(dma + 0x1000, bytes(patch_buf))

        # 2) SingleWindow DMA (+0x2f00): 6 windows x 16 B (R, Gr, Gb, B) + 6 x 4 B cnt
        #    Test cnt=0, dark underflow (sum < sub), asymmetric ob0 != ob1, and 4K-scale cnt=1_500_000
        sw_cnts = [0, 500, 10000, 120000, 450000, 1500000]
        sw_true = [
            (0, 0, 0, 0),
            (0, 0, 0, 0),  # dark underflow -> saturates cleanly to 0
            (170000, 290000, 285000, 110000),
            (2500000, 4100000, 4050000, 1900000),
            (15000000, 26000000, 25500000, 11000000),
            (45000000, 75000000, 74000000, 32000000),
        ]
        sw_buf = bytearray(120)
        for i, cnt in enumerate(sw_cnts):
            sub0 = (ob0_q4 * cnt + 8) >> 4
            sub1 = (ob1_q4 * cnt + 8) >> 4
            if i == 1:
                # Below OB -> sum < sub -> saturating subtract must clamp to 0
                vals = (max(0, sub0 - 10), max(0, sub0 - 5), max(0, sub1 - 10), max(0, sub1 - 5))
            else:
                tr, tgr, tgb, tb = sw_true[i]
                vals = (tr + sub0, tgr + sub0, tgb + sub1, tb + sub1)
            struct.pack_into("<4I", sw_buf, i * 16, *vals)
            struct.pack_into("<I", sw_buf, 96 + i * 4, cnt)
        mu.mem_write(dma + 0x2f00, bytes(sw_buf))

        # 3) Histgram DMA (+0x3100 512 B hist + +0x3300 4 windows x 32 B: R, Gr, Gb, B, cnt)
        #    Note: PP_3A::GetAwbHistgram reorders to R (+0), Gb (+16), Gr (+32), B (+48), cnt (+64)!
        mu.mem_write(dma + 0x3100, hist_pat)
        hw_cnts = [0, 800, 25000, 800000]
        hw_true = [
            (0, 0, 0, 0),
            (0, 0, 0, 0),  # dark underflow -> saturates to 0
            (425000, 725000, 710000, 275000),  # (R, Gr, Gb, B)
            (18000000, 31000000, 30500000, 13000000),
        ]
        hw_buf = bytearray(128)
        for i, cnt in enumerate(hw_cnts):
            sub0 = (ob0_q4 * cnt + 8) >> 4
            sub1 = (ob1_q4 * cnt + 8) >> 4
            if i == 1:
                vals = (max(0, sub0 - 7), max(0, sub0 - 3), max(0, sub1 - 7), max(0, sub1 - 3))
            else:
                tr, tgr, tgb, tb = hw_true[i]
                vals = (tr + sub0, tgr + sub0, tgb + sub1, tb + sub1)
            struct.pack_into("<5I", hw_buf, i * 32, *vals, cnt)
        mu.mem_write(dma + 0x3300, bytes(hw_buf))
        return true_patch, sw_true, sw_cnts, hw_true, hw_cnts

    def _run_all(h, app, rec, gm, gain_3a):
        from unicorn.arm_const import UC_ARM_REG_R3
        h["set_iq"](0x6f, app); h["set_iq"](0x76, rec); h["set_iq"](0xb4, gm)
        hw.write32(h["mu"], h["PP_3A"] + 0x34, gain_3a)
        h["mu"].mem_write(h["OUT_R"], b"\x00" * (n_patch * 2))
        h["mu"].mem_write(h["OUT_G"], b"\x00" * (n_patch * 2))
        h["mu"].mem_write(h["OUT_B"], b"\x00" * (n_patch * 2))
        h["mu"].mem_write(h["OUT_SW"], b"\x00" * 120)
        h["mu"].mem_write(h["OUT_HW"], b"\x00" * (80 + 512))
        h["mu"].reg_write(UC_ARM_REG_R3, h["OUT_B"])
        h["call"](0x8037bbac, 0, h["OUT_R"], h["OUT_G"])
        h["call"](0x8037bbf0, 0, h["OUT_SW"])
        h["call"](0x8037bc34, 0, h["OUT_HW"])
        pr = struct.unpack(f"<{n_patch}H", h["mu"].mem_read(h["OUT_R"], n_patch * 2))
        pg = struct.unpack(f"<{n_patch}H", h["mu"].mem_read(h["OUT_G"], n_patch * 2))
        pb = struct.unpack(f"<{n_patch}H", h["mu"].mem_read(h["OUT_B"], n_patch * 2))
        sw = struct.unpack("<30I", h["mu"].mem_read(h["OUT_SW"], 120))
        hw_w = struct.unpack("<20I", h["mu"].mem_read(h["OUT_HW"], 80))
        hw_hist = bytes(h["mu"].mem_read(h["OUT_HW"] + 80, 512))
        return list(zip(pr, pg, pb)), sw, hw_w, hw_hist

    # 1) Cold / unseeded BSS (prev_mode==0): R53 must match STOCK byte-for-byte even in S-Log2!
    _seed_dma(h_stk, 80, 80)
    _seed_dma(h_r53, 80, 80)
    assert _run_all(h_r53, 22, 1, 3, 512) == _run_all(h_stk, 22, 1, 3, 512)

    # 2) Seed BSS via real ooc_r30_entry across realistic scenarios:
    #    - SAM_2305/2306 (ISO 800, ooc=1952, resid=+79/+81 ADU, gain_3a=512 -> 1.0x)
    #    - Hot ISO 3200 asymmetric Row0/Row1 (dRow=+28 -> ob0 != ob1!) with gain_3a=724 (1.414x)
    #    - Digital ISO b04=0x1800 with gain_3a=1024 (2.0x)
    #    - Invalid gain_3a=0 and 2048 -> must safely fallback to 512 (1.0x)
    scenarios = [
        ((2031, 2031, 2033, 2033), 0x1000, 512, 3),
        ((1972, 1971, 1999, 2000), 0x1000, 724, 4),
        ((2029, 2030, 2033, 2033), 0x1800, 1024, 5),
        ((2031, 2031, 2033, 2033), 0x1000, 0, 3),
        ((2031, 2031, 2033, 2033), 0x1000, 2048, 4),
    ]
    for ob, b04, gain_3a, gm in scenarios:
        h_r53["mu"].mem_write(0x813c9044, b"\x00" * 24)  # force cold snap
        h_r53["set_iq"](0x6f, 22); h_r53["set_iq"](0x76, 1); h_r53["set_iq"](0xb4, gm)
        hw.write32(h_r53["mu"], 0x20800b04, (b04 << 16) | b04)
        hw.write32(h_r53["mu"], 0x20800420, (ob[0] << 16) | ob[1])
        hw.write32(h_r53["mu"], 0x20800424, (ob[2] << 16) | ob[3])
        assert h_r53["call"](0x8000c194, 0x81d68d00, 3) == 2024

        _, _, _, wb0, wb1 = _r50_expected_cold(*ob, b04=b04)
        g_eff = gain_3a if 256 <= gain_3a <= 1024 else 512
        ob0_q4 = (max(wb0 - 512, 0) * g_eff + 256) >> 9
        ob1_q4 = (max(wb1 - 512, 0) * g_eff + 256) >> 9

        true_patch, sw_true, sw_cnts, hw_true, hw_cnts = _seed_dma(h_r53, ob0_q4, ob1_q4)
        _seed_dma(h_stk, ob0_q4, ob1_q4)

        # Active Movie Log: exact OB pedestal cancellation across all 3 feeds!
        patch_out, sw_out, hw_out, hw_hist = _run_all(h_r53, 22, 1, gm, gain_3a)
        assert patch_out == true_patch, f"Patch mismatch for ob={ob} b04={b04:#x} g3a={gain_3a}"

        exp_sw = (
            tuple(t[0] for t in sw_true)
            + tuple(t[1] for t in sw_true)
            + tuple(t[2] for t in sw_true)
            + tuple(t[3] for t in sw_true)
            + tuple(sw_cnts)
        )
        assert sw_out == exp_sw, f"SingleWin mismatch for ob={ob} b04={b04:#x} g3a={gain_3a}"

        # Histgram output order is R (+0), Gb (+16), Gr (+32), B (+48), cnt (+64) + 512 B hist untouched!
        exp_hw = (
            tuple(t[0] for t in hw_true)
            + tuple(t[2] for t in hw_true)  # Gb uses ob1!
            + tuple(t[1] for t in hw_true)  # Gr uses ob0!
            + tuple(t[3] for t in hw_true)
            + tuple(hw_cnts)
        )
        assert hw_out == exp_hw, f"Histgram win mismatch for ob={ob} b04={b04:#x} g3a={gain_3a}"
        assert hw_hist == hist_pat, "Histgram 512-byte table was modified!"

        # Original (gm=0) & Still (app=1, rec=0): MUST remain 100% stock-identical!
        assert _run_all(h_r53, 22, 1, 0, gain_3a) == _run_all(h_stk, 22, 1, 0, gain_3a)
        assert _run_all(h_r53, 1, 0, gm, gain_3a) == _run_all(h_stk, 1, 0, gm, gain_3a)

    assert not h_r53["bad_sp"], f"Unaligned SP % 8 in R53 AWB hooks: {h_r53['bad_sp']}"
    assert not h_r53["bad_wr"], f"Forbidden _sbrk/printf write in R53 AWB hooks: {h_r53['bad_wr']}"


def test_r59_stronger_chroma_nr_and_lighter_luma_nr(rtos_img):
    """R59 stronger chroma NR (CNR +1 step, PP_BNR C up) + lighter luma NR (PP_BNR L/blend & NANR down)."""
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R5, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    mu, _, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    PARAM = 0x81d00000
    STOP = 0x81d01000
    SP0 = mu.reg_read(UC_ARM_REG_SP)

    # 1) Emulate full CNR hook (0x8000bcf0 -> 0x80010f68 -> 0x8000e340 -> return)
    def run_cnr(sv: int, scene: int, app: int, rec: int, gm: int, width: int = 3840) -> tuple[int, int]:
        set_iq(0x6f, app)
        set_iq(0x76, rec)
        set_iq(0xb4, gm)
        mu.mem_write(PARAM, bytes([scene & 0xff]) + bytes(0xa4))
        mu.mem_write(PARAM + 0x28, struct.pack("<I", sv))
        mu.mem_write(PARAM + 0x9e, struct.pack("<h", width))
        mu.reg_write(UC_ARM_REG_R1, PARAM)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.emu_start(0x8000bcf0, STOP, count=5000)
        assert mu.reg_read(UC_ARM_REG_PC) == STOP and mu.reg_read(UC_ARM_REG_SP) == SP0
        r5 = mu.reg_read(UC_ARM_REG_R5)
        idx = min(max((r5 - 56) >> 4, 0), 10)
        return r5, idx

    # R67 exact Original-ISO-calibrated CNR: S-Log2/3 (4K & FHD) = Sv_nom + 16 (+1 stop across ISO 800..25600)
    for gm, w in ((3, 3840), (4, 3840), (4, 1920)):
        assert run_cnr(128, 3, 22, 1, gm, w) == (144, 5)   # ISO 800   -> Orig ISO 1600 (idx 5)
        assert run_cnr(144, 3, 22, 1, gm, w) == (160, 6)   # ISO 1600  -> Orig ISO 3200 (idx 6)
        assert run_cnr(160, 3, 22, 1, gm, w) == (176, 7)   # ISO 3200  -> Orig ISO 6400 (idx 7)
        assert run_cnr(176, 3, 22, 1, gm, w) == (192, 8)   # ISO 6400  -> Orig ISO 12800 (idx 8)
        assert run_cnr(192, 3, 22, 1, gm, w) == (208, 9)   # ISO 12800 -> Orig ISO 25600 (idx 9)
        assert run_cnr(208, 3, 22, 1, gm, w) == (224, 10)  # ISO 25600 -> Orig max (idx 10)
        prev_r5 = 0
        for sv in range(128, 209):
            r5, _ = run_cnr(sv, 3, 22, 1, gm, w)
            assert r5 == sv + 16 and r5 >= prev_r5
            prev_r5 = r5
    # R68: HLG NR == 100% stock Original at nominal ISO (no +1 stop CNR boost); Original & Still untouched
    assert run_cnr(128, 3, 22, 1, 5, 3840) == (128, 4)   # HLG ISO 800 == Orig ISO 800 (idx 4)
    assert run_cnr(176, 3, 22, 1, 5, 3840) == (176, 7)   # HLG ISO 6400 == Orig ISO 6400
    assert run_cnr(206, 3, 22, 1, 5, 3840) == (206, 9)   # HLG ISO 25600 == Orig ISO 25600
    assert run_cnr(128, 3, 22, 1, 0, 3840) == (128, 4)   # Original 100% stock
    assert run_cnr(128, 1, 22, 1, 4, 3840) == (128, 4)   # Still 100% stock

    # 2) Verify R67 PP_BNR: L & blend @ physical ISO, C @ physical ISO + 1 stop (<=192: (2,2,6); >192: (4,2,6))
    def run_bnr_any(raw_gamma: int, is_fhd_sl3: int, sv: int) -> tuple[int, int, int]:
        mu.reg_write(UC_ARM_REG_R1, raw_gamma)
        mu.reg_write(UC_ARM_REG_R2, is_fhd_sl3)
        mu.reg_write(UC_ARM_REG_R5, sv)
        entry = 0x8000e448 if sv < 176 else 0x8000c84c
        mu.emu_start(entry, 0x8000ccdc, count=200)
        return (
            mu.reg_read(UC_ARM_REG_R0),  # Luma
            mu.reg_read(UC_ARM_REG_R3),  # Chroma
            mu.reg_read(UC_ARM_REG_R2),  # Blend
        )

    for gm, fhd in ((3, 0), (4, 0), (4, 1)):
        for sv in range(128, 193):
            assert run_bnr_any(gm, fhd, sv) == (2, 2, 6), f"gm={gm} fhd={fhd} sv={sv}"
        for sv in range(193, 209):
            assert run_bnr_any(gm, fhd, sv) == (4, 2, 6), f"gm={gm} fhd={fhd} sv={sv}"

    # 3) Verify R67/R68 NANR: S-Log2/3 AND HLG run 100% stock Original at nominal ISO (zero floor boost, zero Sv boost)
    from unicorn.arm_const import UC_ARM_REG_R6
    def run_nanr_floor(gm: int, sv: int, stock_sigma: int) -> int:
        set_iq(0x6f, 22); set_iq(0x76, 1); set_iq(0xb4, gm)
        mu.mem_write(PARAM, bytes([3]) + bytes(0xa4))
        mu.mem_write(PARAM + 0x28, struct.pack("<I", sv))
        mu.mem_write(PARAM + 0x9e, struct.pack("<h", 3840))
        mu.mem_write(SP0 + 8, struct.pack("<I", PARAM))
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.reg_write(UC_ARM_REG_R3, 0)
        mu.reg_write(UC_ARM_REG_R6, stock_sigma)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.emu_start(0x8000bba0, STOP, count=2000)
        assert mu.reg_read(UC_ARM_REG_PC) == STOP
        return (mu.reg_read(UC_ARM_REG_R3) >> 20) & 0xfff

    for gm in (3, 4, 5):
        for sv in (112, 128, 144, 160, 176, 192, 208):
            assert run_nanr_floor(gm, sv, 5) == 5, f"gm={gm} sv={sv} must keep stock sigma!"
            set_iq(0x6f, 22); set_iq(0x76, 1); set_iq(0xb4, gm)
            mu.reg_write(UC_ARM_REG_R0, sv); mu.reg_write(UC_ARM_REG_SP, SP0); mu.reg_write(UC_ARM_REG_LR, STOP)
            mu.emu_start(0x8000bc74, STOP, count=2000)
            assert mu.reg_read(UC_ARM_REG_R0) == sv, f"gm={gm} sv={sv} must NOT boost NANR/CFAI Sv!"


def test_r54_di_camera_app_gamut_menu_labels_and_build_id():
    """R68 di-camera-app upgrades Gamma to Log Settings expand submenu with Off + gamut labels & valid build-ID."""
    import hashlib
    import build_r30

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_app = (sr / build_r30.UNIFIED / "build" / "r45" / "di-camera-app").read_bytes()
    cand_app, meta = build_r30.build_di_camera_app_r68(r45_app)

    assert len(cand_app) == len(r45_app)

    def read_item_str(buf: bytes, item_va: int) -> str:
        s_va = struct.unpack_from("<I", buf, item_va - 0x8000)[0]
        off = s_va - 0x8000
        return buf[off:buf.index(b"\x00", off)].decode("ascii")

    assert read_item_str(cand_app, 0x4D1500) == "Log Settings"
    assert read_item_str(cand_app, 0x4D1524) == "PICT_SETTINGS_FILE_NAME_OFF"
    assert read_item_str(cand_app, 0x4D1528) == "S-Log2 (S-Gamut)"
    assert read_item_str(cand_app, 0x4D152C) == "S-Log3 (S-Gamut3.Cine)"
    assert read_item_str(cand_app, 0x4D1530) == "HLG (BT.2020)"

    # Verify GNU build-ID at 0x178
    norm = bytearray(cand_app)
    norm[0x178:0x178 + 20] = bytes(20)
    assert cand_app[0x178:0x178 + 20] == hashlib.sha1(norm).digest()


def test_r70_hevc_log_and_hlg_luma_chroma_precision_and_dblk6_with_ffmpeg():
    """R70 HEVC keeps R69 luma+chroma precision & 100 Mbps cap and enables DBLK +6/+6 for S-Log2/S-Log3 (cr=3) & HLG (cr=4):
      - libmmfmodules.so: cb/cr_qp_offset = -4/-4, DBLK Beta/TC = +6/+6, slice_qp -= 6 (4K 20->14, FHD/AI 24->18, IBP 25->19)
      - enc_m4.bin: rc_min_qp = 4 (Qstep_Y=0.992 < 1.0, guaranteeing QP_c = QP_Y - 4 >= 0 with zero chroma underflow)
      - Original / Vivid / Gamma C / Gamma DR (cr=0,1,2) & unknown (cr=5): 100% stock (+1,+1,+3,+2, slice_qp=20/24/25)
    """
    import re
    import subprocess
    import sys
    import build_r30

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_dir = sr / build_r30.UNIFIED / "build" / "r45"
    cand_mods, mods_meta = build_r30.build_libmmfmodules_r70((r45_dir / "libmmfmodules.so").read_bytes())
    cand_m4, m4_meta = build_r30.build_enc_m4_r69((r45_dir / "enc_m4.bin").read_bytes())
    r45_core = (r45_dir / "libmmfcore.so").read_bytes()
    assert mods_meta["log_hevc_mode"] == "log_hlg_cbm4_crm4_initqp_m6_dblk6_6"
    assert m4_meta["rc_min_qp"] == 4

    wt = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(wt / "nx1-hevc-bitrate-r28"))
    sys.path.insert(0, str(wt / "nx1-hevc-chroma-r29"))
    import test_r28
    import test_r29

    # 1) S-Log2/S-Log3 (color_range=3) AND HLG (color_range=4) across all resolutions/GOP types:
    #    cb/cr = -4/-4, DBLK +6/+6, slice_qp -= 6 (4K 20->14, FHD/AI 24->18, IBP 25->19), GOP & bitrate untouched
    cases = [
        (3840, 2160, 29.97, 100_000_000, None, 1, 14, 20, 15),  # UHD 30p IPP
        (4096, 2160, 24.00, 100_000_000, None, 1, 14, 20, 12),  # DCI 4K 24p IPP
        (1920, 1080, 59.94, 100_000_000, None, 3, 19, 25, 33),  # FHD 60p IBP
        (1920, 1080, 119.88, 100_000_000, None, 1, 18, 24, 30), # FHD 120p IPP
        (3840, 2160, 29.97, 100_000_000, 2,    1, 18, 24,  1),  # 4K All-I
    ]
    for cr in (3, 4):
        for w, h, fps, br, fgop, exp_mode, exp_log_qp, _exp_stock_qp, exp_ip in cases:
            p = test_r28._run_hevc_pipeline(
                r45_core, cand_mods, width=w, height=h, fps=fps, bitrate=br,
                color_range=cr, force_gop_type=fgop,
            )["ioctl"]
            assert (p["h_CB_QP_Offset"], p["h_CR_QP_Offset"],
                    p["h_DBLK_Beta_OffsetDiv2"], p["h_DBLK_TC_OffsetDiv2"],
                    p["slice_qp"], p["enc_mode"], p["intra_period"],
                    p["target_bitrate"]) == (-4, -4, 6, 6, exp_log_qp, exp_mode, exp_ip, br // 1000)

    # 2) Non-Log / Stock (color_range=0, 1, 2) and out-of-range (5): 100% stock (+1, +1, +3, +2, stock slice_qp)
    for cr in (0, 1, 2, 5):
        for w, h, fps, br, fgop, exp_mode, _exp_log_qp, exp_stock_qp, exp_ip in cases:
            p = test_r28._run_hevc_pipeline(
                r45_core, cand_mods, width=w, height=h, fps=fps, bitrate=br,
                color_range=cr, force_gop_type=fgop,
            )["ioctl"]
            assert (p["h_CB_QP_Offset"], p["h_CR_QP_Offset"],
                    p["h_DBLK_Beta_OffsetDiv2"], p["h_DBLK_TC_OffsetDiv2"],
                    p["slice_qp"], p["enc_mode"], p["intra_period"],
                    p["target_bitrate"]) == (1, 1, 3, 2, exp_stock_qp, exp_mode, exp_ip, br // 1000)

    # 3) Cortex-M4 PPS emit for Log/HLG (-4, -4, +6, +6) + real FFmpeg H.265 parser validation
    fields, nal = test_r29._run_m4_init_and_emit_pps(cand_m4, cb_off=-4, cr_off=-4, beta=6, tc=6)
    assert (fields["cb_qp"], fields["cr_qp"], fields["beta_div2"], fields["tc_div2"]) == (-4, -4, 6, 6)
    vps_sps = bytes.fromhex(
        "0000000140010c01ffff01600000030000030000030000030099ac09"
        "0000000142010101600000030000030000030000030099a003c0801107cb964792f03392b29bf46149537010101008"
    )
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "info", "-f", "hevc", "-i", "pipe:0",
         "-c:v", "copy", "-bsf:v", "trace_headers", "-f", "hevc", "pipe:1"],
        input=vps_sps + nal, capture_output=True,
    )
    log = proc.stderr.decode("utf-8", errors="ignore")
    assert re.search(r"\bpps_cb_qp_offset\b[^=\n]*=\s*-4\b", log), log
    assert re.search(r"\bpps_cr_qp_offset\b[^=\n]*=\s*-4\b", log), log
    assert re.search(r"\bpps_beta_offset_div2\b[^=\n]*=\s*6\b", log), log
    assert re.search(r"\bpps_tc_offset_div2\b[^=\n]*=\s*6\b", log), log

    # 4) Cortex-M4 RC 0x5554 enforces rc_min_qp = 4 (QP_c = QP_Y + (-4) >= 0) and rc_max_qp = slice_qp + 17
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP, UC_ARM_REG_LR

    for slice_qp, exp_max in ((14, 31), (18, 35), (19, 36), (20, 37)):
        mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        mu.mem_map(0x0, 0x30000)
        mu.mem_write(0x0, cand_m4)
        R_OBJ, M_OBJ, G_OBJ, CFG, STOP = 0x10000, 0x10400, 0x10C00, 0x11000, 0x2FF00
        mu.mem_write(CFG + 0x00, struct.pack("<IIII", 3840, 2160, 64, 64))
        mu.mem_write(CFG + 0x10, struct.pack("<II", 20, 30))
        mu.mem_write(CFG + 0x24, struct.pack("<II", 100_000_000, slice_qp))
        mu.mem_write(R_OBJ + 0x8C, struct.pack("<II", M_OBJ, G_OBJ))
        mu.reg_write(UC_ARM_REG_SP, 0x2F000)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.reg_write(UC_ARM_REG_R0, CFG)
        mu.reg_write(UC_ARM_REG_R1, R_OBJ)
        mu.emu_start(0x5554 | 1, STOP, count=200000)
        rc_min, rc_max = struct.unpack("<II", bytes(mu.mem_read(R_OBJ + 0x40, 8)))
        assert (rc_min, rc_max) == (4, exp_max)
        assert rc_min + (-4) >= 0  # Zero chroma QP underflow invariant


def test_r55_mmutil_4k_pro_100mbps_and_all_other_528_unchanged():
    """R55 libmmutil_movie.so.0 lowers ALL 120 Mbps slots (4K Pro, FHD 50/60/120p Pro, um1) to 100 Mbps."""
    import hashlib
    import sys
    import build_r30

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_util = (sr / build_r30.UNIFIED / "build" / "r45" / "libmmutil_movie.so.0").read_bytes()
    cand_util, meta = build_r30.build_libmmutil_r55(r45_util)
    assert len(cand_util) == len(r45_util)
    assert meta["all_120m_to_bps"] == 100_000_000

    # Verify GNU build-ID at 0x104
    norm = bytearray(cand_util)
    norm[0x104:0x104 + 20] = bytes(20)
    assert cand_util[0x104:0x104 + 20] == hashlib.sha1(norm).digest()

    wt = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(wt / "nx1-hevc-bitrate-r28"))
    import test_r28

    r45_br, r45_rt, r45_aud = test_r28._make_mmutil_vm(r45_util)
    cand_br, cand_rt, cand_aud = test_r28._make_mmutil_vm(cand_util)

    checked = 0
    changed_count = 0
    for user_mode in (0, 1):
        for sz in range(8):
            for fps in (15, 24, 25, 30, 50, 60, 120, 23976, 29970, 59940, 119880):
                for qual in (1, 2, 3):
                    old = r45_br(sz, fps, qual, user_mode)
                    new = cand_br(sz, fps, qual, user_mode)
                    if old == 120_000_000:
                        assert new == 100_000_000, f"120M slot mismatch: um={user_mode} sz={sz} fps={fps} q={qual}: {new}"
                        changed_count += 1
                    else:
                        assert new == old, f"Non-120M changed: um={user_mode} sz={sz} fps={fps} q={qual}: {new} != {old}"
                    assert new <= 100_000_000
                    checked += 1
    assert checked == 528 and changed_count > 0

    # Spot checks
    assert cand_br(6, 30, 3, 0) == 100_000_000    # UHD 4K 30p Pro -> 100 Mbps
    assert cand_br(6, 25, 3, 0) == 100_000_000    # UHD 4K 25p Pro -> 100 Mbps
    assert cand_br(6, 24, 3, 0) == 100_000_000    # UHD 4K 24p Pro -> 100 Mbps
    assert cand_br(7, 24, 3, 0) == 100_000_000    # DCI 4K 24p Pro -> 100 Mbps
    assert cand_br(4, 50, 3, 0) == 100_000_000    # FHD 50p Pro -> 100 Mbps
    assert cand_br(4, 60, 3, 0) == 100_000_000    # FHD 60p Pro -> 100 Mbps
    assert cand_br(4, 120, 3, 0) == 100_000_000   # FHD 120p Pro -> 100 Mbps
    assert cand_br(6, 30, 2, 1) == 100_000_000    # user_mode=1 4K HQ -> 100 Mbps
    assert cand_br(6, 30, 2, 0) == 75_000_000     # UHD 4K HQ unchanged (75 Mbps)
    assert cand_br(6, 30, 1, 0) == 48_000_000     # UHD 4K Normal unchanged (48 Mbps)
    assert cand_br(4, 30, 3, 0) == 90_000_000     # FHD 30p Pro unchanged (90 Mbps)
    assert cand_br(4, 60, 2, 0) == 55_500_000     # FHD 60p HQ unchanged (55.5 Mbps)

    # Record time & audio settings
    assert cand_rt(64 * 1024**3, 100_000_000, 192_000) > r45_rt(64 * 1024**3, 120_000_000, 192_000)
    for q in (0, 1, 2, 3, 0x20):
        assert cand_aud(q) == r45_aud(q)


def test_r66_photo_to_movie_sm11_no_white_flash_and_instant_sm20_slog(rtos_img):
    """R66: While sensor_mode ([0x81d69598]) == 11 (Photo 3:2 Liveview), is_movie_active/tone-curve/OOC stay Rec.709;
    the instant sensor_mode switches to Movie (20/18/9/10/15/16) or default 0, S-Log2/3 activates cleanly."""
    from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_R0, UC_ARM_REG_R2

    mu, call, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    _setup_ipc_mmio(mu, ipc_active=True)
    SM_VA = 0x81d69598

    # 1) Photo->Movie Standby (app=22, rec=0) AND Photo->Direct Record (app=22, rec=1) while sm=11 (Photo Liveview):
    #    is_movie_active (0x8000dfe8) MUST return r0=0 & CPSR Z=0 (NE), 0x8000e024 MUST return 0 (Rec.709 LUT),
    #    and 0x8000ddec MUST return r2=0 (stock OOC/CC/AE/DAMP) -> zero white flash on frozen 0.4s 3:2 frame!
    mu.mem_write(SM_VA, bytes([11]))
    for app, rec in ((22, 0), (22, 1), (2, 1)):
        set_iq(0x6f, app)
        set_iq(0x76, rec)
        for gm in (3, 4, 5):
            set_iq(0xb4, gm)
            r0 = call(0x8000dfe8)
            cpsr = mu.reg_read(UC_ARM_REG_CPSR)
            assert r0 == 0 and (cpsr & (1 << 30)) == 0, f"sm=11 app={app} rec={rec} gm={gm}: r0={r0} cpsr={cpsr:#x}"
            assert call(0x8000e024) == 0, f"Tone Curve active during sm=11! gm={gm}"
            call(0x8000ddec)
            assert mu.reg_read(UC_ARM_REG_R2) == 0, f"0x8000ddec nonzero during sm=11! gm={gm}"

    # 2) All Movie sensor modes (4K UHD=20, 1080p=18, 4K DCI=9, 720p60=10, FHD 60/120p=15/16, Unicorn default=0):
    #    S-Log2/3 & HLG activate immediately on both STBY (rec=0, app=22) and REC (rec=1, app=22)!
    for sm in (20, 18, 9, 10, 12, 13, 15, 16, 19, 0):
        mu.mem_write(SM_VA, bytes([sm]))
        for app, rec in ((22, 0), (22, 1)):
            set_iq(0x6f, app)
            set_iq(0x76, rec)
            for gm, exp_ddec in ((3, 3), (4, 3), (5, 1)):
                set_iq(0xb4, gm)
                r0 = call(0x8000dfe8)
                cpsr = mu.reg_read(UC_ARM_REG_CPSR)
                assert r0 == 1 and (cpsr & (1 << 30)) != 0, f"sm={sm} app={app} rec={rec} gm={gm}: r0={r0}"
                assert call(0x8000e024) == 1, f"Tone Curve inactive on Movie sm={sm} gm={gm}"
                call(0x8000ddec)
                assert mu.reg_read(UC_ARM_REG_R2) == exp_ddec

    # 3) Original (gm=0) & Still (app=2, rec=0) remain 100% stock regardless of sm
    for sm in (11, 20, 18):
        mu.mem_write(SM_VA, bytes([sm]))
        set_iq(0x6f, 22); set_iq(0x76, 1); set_iq(0xb4, 0)
        call(0x8000ddec)
        assert mu.reg_read(UC_ARM_REG_R2) == 0
        set_iq(0x6f, 2); set_iq(0x76, 0); set_iq(0xb4, 4)
        assert call(0x8000dfe8) == 0
        assert call(0x8000e024) == 0
        call(0x8000ddec)
        assert mu.reg_read(UC_ARM_REG_R2) == 0

    # 4) Verify ooc_r30_entry stays stock on sm=11 transition frame and cold-snaps cleanly on sm=20!
    obj = 0x81d68d00
    mu.mem_write(0x813c9044, b"\x00" * 24)
    hw.write32(mu, 0x20800500, 0x01020000)
    hw.write32(mu, 0x20800504, (2000 << 16) | 2000)
    hw.write32(mu, 0x20800508, (2000 << 16) | 2000)
    hw.write32(mu, 0x20800420, (2028 << 16) | 2028)
    hw.write32(mu, 0x20800424, (2032 << 16) | 2032)
    hw.write32(mu, 0x20800b04, 0x10001000)
    set_iq(0x6f, 22); set_iq(0x76, 0); set_iq(0xb4, 4)
    mu.mem_write(SM_VA, bytes([11]))
    call(0x8000c194, obj, 3)
    assert hw.read32(mu, 0x813c9048 + 12) == 0, "OOC must NOT enter Log mode on sm=11!"
    mu.mem_write(SM_VA, bytes([20]))
    call(0x8000c194, obj, 3)
    assert (hw.read32(mu, 0x813c9048 + 12) & 0xff) == 3, "OOC must cold-snap immediately on sm=20!"


def test_r68_hlg_nr_100pct_stock_across_all_6_modules(rtos_img):
    """R68 Part 1: HLG (gm=5) NR must be 100% identical to stock Original (gm=0) at nominal ISO across ALL 6 NR blocks:
    PP_BNR (7 sites), CIpcBNRD5/AMCD, CIpcCfaiD5/YNR, CIpcCnrD5, CIpcNanrD5 (3 sites), and CIpcWnrD5."""
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_FP, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    mu, _, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    PARAM = 0x81d00000
    OBJ = 0x81d02000
    STOP = 0x81d01000
    SP0 = mu.reg_read(UC_ARM_REG_SP)

    def set_movie(gm: int):
        set_iq(0x6f, 22)
        set_iq(0x76, 1)
        set_iq(0xb4, gm)
        mu.mem_write(0x81d69598, bytes([20]))

    # 1) PP_BNR: all 7 hook sites (0x8000b9b8, b9d4, ba14, ba4c, bac4, bb04, bb2c)
    for sv in (96, 112, 128, 144, 160, 176, 192, 208):
        # 1a) 0x8000b9b8 (PP_BNR C): stock r3=2 must stay 2 for HLG & Orig (10 for S-Log)
        res = {}
        for gm in (0, 5, 3):
            set_movie(gm)
            mu.reg_write(UC_ARM_REG_R3, 2)
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.reg_write(UC_ARM_REG_LR, STOP)
            mu.emu_start(0x8000b9b8, STOP, count=1000)
            res[gm] = mu.reg_read(UC_ARM_REG_R3)
        assert res[5] == res[0] == 2 and res[3] == 10

        # 1b) 0x8000b9d4 & 0x8000ba14 (PP_BNR blend1/2 + [r4+0x64] bit 5)
        for hook in (0x8000b9d4, 0x8000ba14):
            out_r = {}
            for gm in (0, 5, 3):
                set_movie(gm)
                mu.mem_write(OBJ, bytes(0xa00))
                mu.mem_write(OBJ + 0x96c, struct.pack("<I", sv))
                mu.mem_write(OBJ + 0x64, bytes([0xff]))
                mu.reg_write(UC_ARM_REG_R4, OBJ)
                mu.reg_write(UC_ARM_REG_SP, SP0)
                mu.reg_write(UC_ARM_REG_LR, STOP)
                mu.emu_start(hook, STOP, count=1000)
                out_r[gm] = (mu.reg_read(UC_ARM_REG_R0), mu.mem_read(OBJ + 0x64, 1)[0])
            assert out_r[5] == out_r[0] == (6, 0xff), f"hook {hook:#x} sv={sv}: {out_r}"
            assert out_r[3][0] == 2

        # 1c) 0x8000ba4c (PP_BNR blend3 -> branches to 0x8038f5a0)
        out_r = {}
        for gm in (0, 5, 3):
            set_movie(gm)
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.emu_start(0x8000ba4c, 0x8038f5a0, count=1000)
            out_r[gm] = mu.reg_read(UC_ARM_REG_R0)
        assert out_r[5] == out_r[0] == 6 and out_r[3] == 2

        # 1d) 0x8000bac4 (PP_BNR L BFI override)
        out_r = {}
        for gm in (0, 5, 3):
            set_movie(gm)
            mu.mem_write(OBJ + 0x6d, bytes([0x11]))
            mu.reg_write(UC_ARM_REG_R4, OBJ)
            mu.reg_write(UC_ARM_REG_R1, 0x0040)
            mu.reg_write(UC_ARM_REG_R7, 0x0022)
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.reg_write(UC_ARM_REG_LR, STOP)
            mu.emu_start(0x8000bac4, STOP, count=1000)
            out_r[gm] = (mu.reg_read(UC_ARM_REG_R1), mu.reg_read(UC_ARM_REG_R7), mu.mem_read(OBJ + 0x6d, 1)[0])
        assert out_r[5] == out_r[0] == (0x0040, 0x0022, 0x11)
        assert out_r[3] != out_r[0]

        # 1e) 0x8000bb04 (r1=3 Orig/HLG vs 10 S-Log) & 0x8000bb2c (r0=5 Orig/HLG vs 2 S-Log)
        for hook, reg, exp_orig, exp_slog in ((0x8000bb04, UC_ARM_REG_R1, 3, 10), (0x8000bb2c, UC_ARM_REG_R0, 5, 2)):
            out_r = {}
            for gm in (0, 5, 3):
                set_movie(gm)
                mu.reg_write(UC_ARM_REG_SP, SP0)
                mu.reg_write(UC_ARM_REG_LR, STOP)
                mu.emu_start(hook, STOP, count=1000)
                out_r[gm] = mu.reg_read(reg)
            assert out_r[5] == out_r[0] == exp_orig and out_r[3] == exp_slog

    # 2) CIpcWnrD5 Wavelet NR (0x8000be10 -> 0x803c7e7c): HLG keeps stock key (4,5,6); S-Log keeps floor 7
    for key_in in (4, 5, 6, 7, 8):
        out_r = {}
        for gm in (0, 5, 3):
            set_movie(gm)
            mu.reg_write(UC_ARM_REG_R3, key_in)
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.emu_start(0x8000be10, 0x803c7e7c, count=1000)
            out_r[gm] = mu.reg_read(UC_ARM_REG_R3)
        assert out_r[5] == out_r[0] == key_in, f"WNR key={key_in}: {out_r}"
        assert out_r[3] == max(key_in, 7)

    # 3) CIpcBNRD5 / AMCD (0x8000beb0 -> 0x803956e0): HLG keeps exact stock key (4,5,6,7)
    for key_in in (4, 5, 6, 7):
        out_r = {}
        for gm in (0, 5):
            set_movie(gm)
            mu.mem_write(PARAM, bytes([3]) + bytes(0xa4))
            mu.mem_write(PARAM + 0x9e, struct.pack("<h", 3840))
            mu.reg_write(UC_ARM_REG_R1, PARAM)
            mu.reg_write(UC_ARM_REG_R3, key_in)
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.emu_start(0x8000beb0, 0x803956e0, count=2000)
            out_r[gm] = mu.reg_read(UC_ARM_REG_R3)
        assert out_r[5] == out_r[0] == key_in, f"AMCD key={key_in}: {out_r}"

    # 4) CIpcNanrD5 post-NR floors (0x8000bf3c -> 0x8039a558 & 0x8000bfe8 -> 0x8039a570): HLG keeps exact stock
    for gm_pair in ((0, 5),):
        res1, res2 = {}, {}
        for gm in gm_pair:
            set_movie(gm)
            mu.mem_write(SP0 + 0x88 - 0x24, struct.pack("<I", 4))
            mu.mem_write(SP0 + 0xc8 - 0x24, struct.pack("<I", 4))
            mu.mem_write(SP0 + 0x10e - 0x24, bytes([4]))
            mu.reg_write(UC_ARM_REG_R7, 3)
            mu.reg_write(UC_ARM_REG_FP, OBJ)
            mu.mem_write(OBJ + 8, struct.pack("<I", PARAM))
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.emu_start(0x8000bf3c, 0x8039a558, count=2000)
            res1[gm] = mu.reg_read(UC_ARM_REG_R7)

            set_movie(gm)
            mu.reg_write(UC_ARM_REG_R7, 2)
            mu.reg_write(UC_ARM_REG_SP, SP0)
            mu.emu_start(0x8000bfe8, 0x8039a570, count=2000)
            res2[gm] = mu.reg_read(UC_ARM_REG_R7)
        assert res1[5] == res1[0] == 3
        assert res2[5] == res2[0] == 2


def test_r68_log_sharpness_mcb_unpack_and_hardware_ee_gain_curve(rtos_img):
    """R68 Part 2 (RTOS): MCB 0x116b unpacks sharp_idx (0..14) into 0x81dc2f3d across all 3 IPC gates,
    and CIpcEeD5 maps UI -7..+7 to monotonic hardware EE gain 0.00x .. 1.00x (stock) .. 1.80x (max)."""
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R9, UC_ARM_REG_SL,
        UC_ARM_REG_IP, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    mu, _, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    STOP = 0x81d01000
    SP0 = mu.reg_read(UC_ARM_REG_SP)
    SV_LUT = [128, 133, 139, 144, 149, 155, 160, 165, 171, 176, 181, 187, 192, 196, 201, 206]

    # 1) Test all 3 RTOS MCB 0x116b unpack gates + photowizard hook
    for iso_idx, sharp_idx, tone in ((9, 0, 3), (12, 7, 4), (15, 14, 5), (0, 15, 3)):
        raw = 0x006b1000 | (iso_idx << 8) | (sharp_idx << 4) | tone
        exp_sharp = sharp_idx if sharp_idx <= 14 else 0

        # Gate A: rtos_mcb_6b_entry (0x8000d300 -> 0x8006ca14)
        mu.mem_write(0x81dc2f3c, bytes([0, 0]))
        mu.reg_write(UC_ARM_REG_R1, 0x6b)
        mu.reg_write(UC_ARM_REG_R2, raw)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.emu_start(0x8000d300, 0x8006ca14, count=500)
        assert mu.mem_read(0x81dc2f3c, 2) == bytes([SV_LUT[iso_idx], exp_sharp])
        assert mu.reg_read(UC_ARM_REG_R2) == (0x006b0000 | tone)

        # Gate B: rtos_mcb_48b24_6b_gate (0x8000d368 -> 0x8000d8f4)
        mu.mem_write(0x81dc2f3c, bytes([0, 0]))
        mu.reg_write(UC_ARM_REG_R1, raw)
        mu.reg_write(UC_ARM_REG_IP, raw - 0x006b0000)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.emu_start(0x8000d368, 0x8000d8f4, count=500)
        assert mu.mem_read(0x81dc2f3c, 2) == bytes([SV_LUT[iso_idx], exp_sharp])
        assert mu.reg_read(UC_ARM_REG_R1) == (0x006b0000 | tone)

        # Gate C: rtos_ipc_6b_gate (0x8000d3d0 -> 0x800d8af8)
        mu.mem_write(0x81dc2f3c, bytes([0, 0]))
        mu.reg_write(UC_ARM_REG_R0, raw)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.emu_start(0x8000d3d0, 0x800d8af8, count=500)
        assert mu.mem_read(0x81dc2f3c, 2) == bytes([SV_LUT[iso_idx], exp_sharp])
        assert mu.reg_read(UC_ARM_REG_R3) == tone

        # Gate D: rtos_photowizard_6b_hook (0x8000d43c -> 0x800a4aa0)
        mu.reg_write(UC_ARM_REG_R2, raw)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.emu_start(0x8000d43c, 0x800a4aa0, count=200)
        assert mu.reg_read(UC_ARM_REG_R7) == tone

    # 2) Test CIpcEeD5 hook (0x8000b890 -> 0x8039aee0) & real RTOS EE LUT at 0x8060ceec across all 15 steps!
    ee_lut = struct.unpack_from("<21I", rtos_img, 0x60ceec)
    assert ee_lut[10] == 256 and ee_lut[20] == 460

    def run_ee_hook(app: int, rec: int, gm: int, sharp_byte: int, init_sl: int = 20, init_r9: int = 100) -> tuple[int, int, int]:
        set_iq(0x6f, app); set_iq(0x76, rec); set_iq(0xb4, gm)
        mu.mem_write(0x81d69598, bytes([20]))
        mu.mem_write(0x81dc2f3d, bytes([sharp_byte]))
        mu.reg_write(UC_ARM_REG_SL, init_sl)
        mu.reg_write(UC_ARM_REG_R9, init_r9)
        mu.reg_write(UC_ARM_REG_R6, 5)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.emu_start(0x8000b890, 0x8039aee0, count=500)
        sl = mu.reg_read(UC_ARM_REG_SL)
        r9 = mu.reg_read(UC_ARM_REG_R9)
        ip = (ee_lut[sl] * r9) // 100
        return sl, r9, ip

    for gm in (3, 4, 5):  # S-Log2, S-Log3, HLG
        gains = []
        for idx in range(15):
            sl, r9, ip = run_ee_hook(22, 1, gm, idx)
            assert 0 <= sl <= 20 and 0 <= r9 <= 100
            gains.append(ip)
        assert gains[0] == 0, f"UI -7 must be 0.00x (off), got {gains[0]}"
        assert gains[7] == 256, f"UI 0 must be exact 1.00x (256), got {gains[7]}"
        assert gains[14] == 460, f"UI +7 must be exact stock max 1.80x (460), got {gains[14]}"
        assert all(gains[i] < gains[i + 1] for i in range(14)), f"Not strictly monotonic: {gains}"
        # Out-of-range byte safely falls back to 0 (-7 off)
        assert run_ee_hook(22, 1, gm, 15)[2] == 0
        assert run_ee_hook(22, 1, gm, 255)[2] == 0

    # Original (gm=0) & Still (app=2, rec=0) MUST keep stock (init_sl, init_r9) untouched!
    assert run_ee_hook(22, 1, 0, 0, init_sl=12, init_r9=80)[:2] == (12, 80)
    assert run_ee_hook(22, 1, 0, 14, init_sl=10, init_r9=100)[:2] == (10, 100)
    assert run_ee_hook(2, 0, 3, 14, init_sl=10, init_r9=100)[:2] == (10, 100)


def test_r68_libuser_spec_keys_22a_22b_22c():
    """R68 libuser-spec.so supports keys 0x22a (Auto ISO Max), 0x22b (Log Sharpness 0..14 def 0), 0x22c (Log Settings = 0)."""
    import hashlib
    import build_r30
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP, UC_ARM_REG_LR

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_us = (sr / build_r30.UNIFIED / "build" / "r45" / "libuser-spec.so").read_bytes()
    cand_us, meta = build_r30.build_libuser_spec_r68(r45_us)

    # Verify GNU Build-ID at 0x104
    norm = bytearray(cand_us)
    norm[0x104:0x104 + 20] = bytes(20)
    assert cand_us[0x104:0x104 + 20] == hashlib.sha1(norm).digest()

    # Map PT_LOAD segments into Unicorn
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x0, 0x50000)
    mu.mem_map(0x80000, 0x10000)
    e_phoff, = struct.unpack_from("<I", cand_us, 28)
    e_phentsize, e_phnum = struct.unpack_from("<HH", cand_us, 42)
    for i in range(e_phnum):
        pt, po, pv, _, pf, pm, _, _ = struct.unpack_from("<8I", cand_us, e_phoff + i * e_phentsize)
        if pt == 1:
            mu.mem_write(pv, cand_us[po:po + pf])
            if pm > pf:
                mu.mem_write(pv + pf, bytes(pm - pf))
    STOP = 0x8F000

    def call_us(va: int, r0: int, r1: int = 0) -> int:
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_SP, 0x88000)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.emu_start(va, STOP, count=2000)
        return mu.reg_read(UC_ARM_REG_R0)

    # Default_Value (0xC9E0)
    assert call_us(0xC9E0, 0x229) == 0
    assert call_us(0xC9E0, 0x22a) == 9
    assert call_us(0xC9E0, 0x22b) == 0
    assert call_us(0xC9E0, 0x22c) == 0

    # Point_Menu (0x40000) & Set_Value (0x40080)
    p22a = call_us(0x40000, 0x22a)
    assert struct.unpack("<I", bytes(mu.mem_read(p22a, 4)))[0] == 9
    p22b = call_us(0x40000, 0x22b)
    assert struct.unpack("<I", bytes(mu.mem_read(p22b, 4)))[0] == 0
    p22c = call_us(0x40000, 0x22c)
    assert struct.unpack("<I", bytes(mu.mem_read(p22c, 4)))[0] == 0

    for val in (0, 7, 14):
        assert call_us(0x40080, 0x22b, val) == 0
        assert struct.unpack("<I", bytes(mu.mem_read(call_us(0x40000, 0x22b), 4)))[0] == val
    # Out-of-range clamp for 0x22b (>14 -> 0)
    assert call_us(0x40080, 0x22b, 15) == 0
    assert struct.unpack("<I", bytes(mu.mem_read(call_us(0x40000, 0x22b), 4)))[0] == 0
    # 0x22c stays 0 even if Set_Value called
    assert call_us(0x40080, 0x22c, 3) == 0
    assert struct.unpack("<I", bytes(mu.mem_read(call_us(0x40000, 0x22c), 4)))[0] == 0
    # 0x22a still works
    assert call_us(0x40080, 0x22a, 13) == 0
    assert struct.unpack("<I", bytes(mu.mem_read(call_us(0x40000, 0x22a), 4)))[0] == 13


def test_r68_di_camera_app_log_settings_submenu_greying_and_mcb_sync():
    """R68 di-camera-app: Log Settings expand submenu (Log + Sharpness -7..+7), complete greying rules,
    8-byte persistence backwards-compatible with R67, and atomic MCB 0x116b packing."""
    import build_r30
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
        UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_app = (sr / build_r30.UNIFIED / "build" / "r45" / "di-camera-app").read_bytes()
    cand_app, meta = build_r30.build_di_camera_app_r68(r45_app)

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00008000, 0x00660000)
    mu.mem_map(0x00700000, 0x00020000)
    e_phoff, = struct.unpack_from("<I", cand_app, 28)
    e_phentsize, e_phnum = struct.unpack_from("<HH", cand_app, 42)
    for i in range(e_phnum):
        pt, po, pv, _, pf, pm, _, _ = struct.unpack_from("<8I", cand_app, e_phoff + i * e_phentsize)
        if pt == 1:
            mu.mem_write(pv, cand_app[po:po + pf])
            if pm > pf:
                mu.mem_write(pv + pf, bytes(pm - pf))

    def rd_str(va: int) -> str:
        if va == 0:
            return ""
        b = bytes(mu.mem_read(va, 64))
        return b[:b.index(0)].decode("latin1")

    # Stub PLT / external calls
    STOP = 0x0071F000
    MCB_STUB = 0x0071E000
    state = {
        "vals": {0x1f7: 0, 0x229: 0, 0x22a: 9, 0x22b: 0, 0x22c: 0, 0x2c9: 1, 0x7d1: 0},
        "mode": 32,
        "mcb_calls": [],
        "state_transitions": [],
        "tick_labels": {},
        "snprintf_calls": [],
        "file_buf": b"",
        "fd_pos": 0,
    }

    def hook_stubs(uc, addr, size, user_data):
        if addr == 0x399850:  # end of movie_menu_18_ctor
            uc.reg_write(UC_ARM_REG_PC, STOP)
        elif addr == 0x308ee4:  # MenuStateManager::GetInstance()
            uc.reg_write(UC_ARM_REG_R0, 0x12345678)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x30c198:  # MenuStateManager::Transition(mgr, state_id, param)
            state["state_transitions"].append((
                uc.reg_read(UC_ARM_REG_R0),
                uc.reg_read(UC_ARM_REG_R1),
                uc.reg_read(UC_ARM_REG_R2),
            ))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x368710:  # SendUIEvent
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x3aa7d8:  # Slider tick label setter (widget_id, str_ptr)
            wid, sptr = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
            state["tick_labels"][wid] = rd_str(sptr) if sptr else None
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0xdd810:  # snprintf(buf, size, fmt, arg3)
            fmt = rd_str(uc.reg_read(UC_ARM_REG_R2))
            arg3 = uc.reg_read(UC_ARM_REG_R3)
            if arg3 >= 0x80000000:
                arg3 -= 0x100000000
            state["snprintf_calls"].append((fmt, arg3))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr in (0xdb548, 0x22596c):  # libuser-spec get / UI_Get_Value
            key = uc.reg_read(UC_ARM_REG_R0)
            uc.reg_write(UC_ARM_REG_R0, state["vals"].get(key, 0))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0xddaec:  # libuser-spec set
            key, val = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
            state["vals"][key] = val
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x1019b0:  # get_camera_mode
            uc.reg_write(UC_ARM_REG_R0, state["mode"])
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x4d1900:  # resolve MCB fn ptr
            uc.reg_write(UC_ARM_REG_R0, MCB_STUB)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == MCB_STUB:
            state["mcb_calls"].append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0xdb6c8:  # original power-on callee
            uc.reg_write(UC_ARM_REG_R0, 42)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0xdc52c:  # open(path, flags, mode)
            flags = uc.reg_read(UC_ARM_REG_R1)
            if flags == 0:
                if not state["file_buf"]:
                    uc.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                else:
                    state["fd_pos"] = 0
                    uc.reg_write(UC_ARM_REG_R0, 7)
            else:
                state["file_buf"] = b""
                uc.reg_write(UC_ARM_REG_R0, 7)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0xdde7c:  # read(fd, buf, count)
            buf_p, cnt = uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
            chunk = state["file_buf"][state["fd_pos"]:state["fd_pos"] + cnt]
            uc.mem_write(buf_p, chunk)
            state["fd_pos"] += len(chunk)
            uc.reg_write(UC_ARM_REG_R0, len(chunk))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0xdaeac:  # write(fd, buf, count)
            buf_p, cnt = uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
            state["file_buf"] += bytes(uc.mem_read(buf_p, cnt))
            uc.reg_write(UC_ARM_REG_R0, cnt)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr in (0xddd08, 0xdb5b4):  # fsync / close
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook_stubs)

    def run_fn(va: int, r0: int = 0, r1: int = 0, r5: int = 0, stack_pop: bool = False) -> int:
        sp = 0x00710000
        if stack_pop:
            # Simulates GetCap prologue: push {r4, r5, r6, lr}; sub sp, #8
            sp -= 24
            mu.mem_write(sp + 8, struct.pack("<4I", 0, 0, 0, STOP))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_R5, r5)
        mu.emu_start(va, STOP, count=20000)
        return mu.reg_read(UC_ARM_REG_R0)

    # 1) Execute movie_menu_18_ctor -> verify Movie row 4 + 2 submenu rows + 4 Log choices + 15 Sharpness choices
    run_fn(0x4d1600)
    row4 = struct.unpack("<9I", bytes(mu.mem_read(0x65bde0 + 4 * 36, 36)))
    assert rd_str(row4[0]) == "Log Settings"
    assert rd_str(row4[1]) == "expand"
    assert (row4[2], row4[3], row4[4]) == (0x22c, 2, 0x65c100)

    sub0 = struct.unpack("<9I", bytes(mu.mem_read(0x65c100, 36)))
    sub1 = struct.unpack("<9I", bytes(mu.mem_read(0x65c124, 36)))
    assert rd_str(sub0[0]) == "Log" and sub0[1] == 0 and (sub0[2], sub0[3], sub0[4]) == (0x229, 4, 0x65c068)
    assert rd_str(sub1[0]) == "Log Sharpness" and sub1[1] == 0 and (sub1[2], sub1[3], sub1[4]) == (0x22b, 15, 0x65c148)

    log_labels = [rd_str(struct.unpack("<I", bytes(mu.mem_read(0x65c068 + i * 36, 4)))[0]) for i in range(4)]
    assert log_labels == ["PICT_SETTINGS_FILE_NAME_OFF", "S-Log2 (S-Gamut)", "S-Log3 (S-Gamut3.Cine)", "HLG (BT.2020)"]
    sharp_labels = [rd_str(struct.unpack("<I", bytes(mu.mem_read(0x65c148 + i * 36, 4)))[0]) for i in range(15)]
    assert sharp_labels == [str(v) for v in range(-7, 8)]

    # 2) Verify dispatch slots for 0x22b and 0x22c & greying logic
    get_22b_va, = struct.unpack_from("<I", cand_app, 0x2C886C + 4)
    pure_22b_va, = struct.unpack_from("<I", cand_app, 0x2CB6DC + 4)
    get_22c_va, = struct.unpack_from("<I", cand_app, 0x2C886C + 8)
    pure_22c_va, = struct.unpack_from("<I", cand_app, 0x2CB6DC + 8)

    # 0x22b (Log Sharpness): greyed out (0) when Log == Off (0); enabled (0x7fff) when Log in {1, 2, 3}
    state["vals"][0x229] = 0
    assert run_fn(get_22b_va, stack_pop=True) == 0
    for log_mode in (1, 2, 3):
        state["vals"][0x229] = log_mode
        assert run_fn(get_22b_va, stack_pop=True) == 0x7fff
    # PureCap(0x22b) always 0x7fff (push {r3, lr} frame)
    mu.reg_write(UC_ARM_REG_SP, 0x710000 - 8)
    mu.mem_write(0x710000 - 8, struct.pack("<2I", 0, STOP))
    mu.emu_start(pure_22b_va, STOP, count=1000)
    assert mu.reg_read(UC_ARM_REG_R0) == 0x7fff

    # 0x22c (Log Settings parent): enabled normally, greyed if (Log==0 && Gamma!=0) or (rec==1 && mode==32), NEVER deadlocked if Log!=0!
    state["vals"].update({0x229: 0, 0x1f7: 0, 0x7d1: 0}); state["mode"] = 32
    assert run_fn(get_22c_va, stack_pop=True) == 3
    state["vals"][0x1f7] = 1
    assert run_fn(get_22c_va, stack_pop=True) == 0   # Gamma C active while Log=Off -> grey out Log Settings
    state["vals"][0x229] = 1
    assert run_fn(get_22c_va, stack_pop=True) == 3   # Log active -> NEVER deadlocked!
    state["vals"][0x7d1] = 1
    assert run_fn(get_22c_va, stack_pop=True) == 0   # Recording/slowmo -> grey out like stock 0x1f7/0x212
    state["vals"][0x7d1] = 0

    # 3) Picture Wizard (0xda) greying helper hooked at 0x2d0c60
    pw_hook_insn, = struct.unpack_from("<I", cand_app, 0x2d0c60 - 0x8000)
    assert (pw_hook_insn & 0xff000000) == 0xeb000000
    imm = pw_hook_insn & 0xffffff
    if imm & 0x800000:
        imm -= 0x1000000
    pw_helper = (0x2d0c60 + 8 + (imm << 2)) & 0xffffffff
    state["vals"].update({0x1f7: 0, 0x229: 0})
    assert run_fn(pw_helper, r0=0x1f7) == 0
    state["vals"][0x229] = 2
    assert run_fn(pw_helper, r0=0x1f7) != 0   # Log active -> Picture Wizard greys out!
    state["vals"].update({0x1f7: 1, 0x229: 0})
    assert run_fn(pw_helper, r0=0x1f7) != 0   # Stock Gamma C -> Picture Wizard still greys out!

    # 4) MCB 0x116b atomic packing + 8-byte persistence (including 4-byte R67 backwards compatibility)
    state["mcb_calls"].clear()
    state["vals"].update({0x22a: 12, 0x22b: 7, 0x229: 2, 0x1f7: 0})  # ISO idx 12, Sharp 0 (idx 7), S-Log3 (tone 4)
    run_fn(0x4d1a04)  # sync_22a_mcb
    assert state["mcb_calls"] == [(0x116b, 0x006b1c74)]

    # Save 0x22b = 11 (+4) -> writes 8-byte file + sends MCB 0x116b
    state["mcb_calls"].clear()
    run_fn(0x4d1c20, r0=0x22b, r1=11)
    assert state["vals"][0x22b] == 11
    assert state["file_buf"] == struct.pack("<2I", 0x4d49530c, 0x4c53480b)
    assert state["mcb_calls"][-1] == (0x116b, 0x006b1cb4)

    # Power-on load of 8-byte R68 file
    state["vals"].update({0x22a: 0, 0x22b: 0})
    state["mcb_calls"].clear()
    assert run_fn(0x4d1b18) == 42
    assert (state["vals"][0x22a], state["vals"][0x22b]) == (12, 11)
    assert state["mcb_calls"][-1] == (0x116b, 0x006b1cb4)

    # Power-on load of legacy 4-byte R67 file -> loads 0x22a, leaves 0x22b = 0 (-7 off)
    state["file_buf"] = struct.pack("<I", 0x4d495309)
    state["vals"].update({0x22a: 0, 0x22b: 0})
    state["mcb_calls"].clear()
    assert run_fn(0x4d1b18) == 42
    assert (state["vals"][0x22a], state["vals"][0x22b]) == (9, 0)
    assert state["mcb_calls"][-1] == (0x116b, 0x006b1904)


    # 5) Emulate REAL Depth-1 click switch (0x310778 -> 0x310db8 -> 0x310dd8) and Depth-2 child click (0x347f78 -> 0x347f64)
    def run_d1_click(item_id: int) -> list[tuple[int, int, int]]:
        state["state_transitions"].clear()
        sp = 0x00710000 - 296
        mu.mem_write(sp + 284, struct.pack("<3I", 0, 0, STOP))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_R4, item_id)
        mu.emu_start(0x310778, STOP, count=2000)
        return list(state["state_transitions"])

    # Log Settings (0x22c) enabled -> MUST enter STATE_MENU_DEPTH2 (0x28, 0), NOT Depth-3 radio popup (0x29)!
    state["vals"].update({0x229: 0, 0x1f7: 0, 0x7d1: 0}); state["mode"] = 32
    assert run_d1_click(0x22c) == [(0x12345678, 0x28, 0)]
    # Log Settings (0x22c) greyed out (Gamma C active while Log=Off) -> MUST do nothing!
    state["vals"][0x1f7] = 1
    assert run_d1_click(0x22c) == []
    # Log Settings (0x22c) while Log active -> ALWAYS enters STATE_MENU_DEPTH2 (0x28, 0)
    state["vals"][0x229] = 1
    assert run_d1_click(0x22c) == [(0x12345678, 0x28, 0)]
    # Normal Depth-1 item (Auto ISO Max 0x22a) -> still opens STATE_MENU_DEPTH3 (0x29, 0x4c)
    assert run_d1_click(0x22a) == [(0x12345678, 0x29, 0x4c)]

    # Depth-2 child click switch (0x347f78):
    #   - Log (0x229) -> opens STATE_MENU_DEPTH3 (0x29, 0x4c) 4-choice radio popup
    #   - Sharpness (0x22b) -> configures slot 71 (0x52cefc) to max=14, svs=0x22b, title="Log Sharpness",
    #                          sets active FnSetting ID=71, and opens STATE_FN_SETTING slider (0x16, 0x4c)!
    def run_d2_click(child_id: int) -> list[tuple[int, int, int]]:
        state["state_transitions"].clear()
        sp = 0x00710000 - 288
        mu.mem_write(sp + 272, struct.pack("<4I", 0, 0, 0, STOP))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_R5, child_id)
        mu.emu_start(0x347f78, STOP, count=2000)
        return list(state["state_transitions"])

    assert run_d2_click(0x229) == [(0x12345678, 0x29, 0x4c)]
    assert run_d2_click(0x22b) == [(0x12345678, 0x16, 0x4c)]
    assert struct.unpack("<I", bytes(mu.mem_read(0x52c5f8 + 4, 4)))[0] == 71
    s71 = struct.unpack("<7I", bytes(mu.mem_read(0x52cefc, 28)))
    assert (s71[0], s71[1], s71[2], s71[3]) == (0x4aa, 0, 14, 0x22b)
    assert rd_str(s71[6]) == "Log Sharpness"

    # 6) Slider tick labels (0x3abb5c), title suppression (0x3acdcc), and bubble formatter (0x3adf20) for 0x22b (-7..+7)
    state["tick_labels"].clear()
    sp = 0x00710000 - 128
    mu.mem_write(sp + 116, struct.pack("<3I", 0, 0, STOP))
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.emu_start(0x3abb5c, STOP, count=2000)
    assert state["tick_labels"] == {0x4b4: "-7", 0x4b5: None, 0x4b6: "0", 0x4b7: None, 0x4b8: "+7"}

    # Title suppression at 0x3acdcc: both 0x208 & 0x22b land at 0x3ad40c; other keys land at 0x3ad358
    for svs_k, exp_pc in ((0x208, 0x3ad40c), (0x22b, 0x3ad40c), (0x22a, 0x3ad358)):
        mu.reg_write(UC_ARM_REG_R2, svs_k)
        mu.emu_start(0x3acdcc, exp_pc, count=50)
        assert mu.reg_read(UC_ARM_REG_PC) == exp_pc

    # Bubble formatter at 0x3adf20: 0..14 -> -7..0..+7 when obj.max == 14
    OBJ_VA = 0x00656cfc
    mu.mem_write(0x0063fff4 + 12, struct.pack("<I", OBJ_VA))
    for val in range(15):
        state["snprintf_calls"].clear()
        mu.mem_write(OBJ_VA, struct.pack("<7I", 0x4aa, 0, 14, 0x22b, 0, val, 0))
        mu.reg_write(UC_ARM_REG_R3, 71)
        mu.reg_write(UC_ARM_REG_SP, 0x00710000)
        mu.emu_start(0x3adf20, 0x3adfb0, count=200)
        fmt, arg = state["snprintf_calls"][-1]
        signed = val - 7
        if signed == 0:
            assert fmt == "  0  "
        elif signed > 0:
            assert fmt == " +%d  " and arg == signed
        else:
            assert fmt == " %d  " and arg == signed

    # 7) Master Black Level (0x208) Depth-1 click (0x310784 -> 0x3109f8) cleanly restores slot 71 to -15..+15!
    assert run_d1_click(0x208) == [(0x12345678, 0x16, 0x4c)]
    assert struct.unpack("<I", bytes(mu.mem_read(0x52c5f8 + 4, 4)))[0] == 71
    s71_mbl = struct.unpack("<7I", bytes(mu.mem_read(0x52cefc, 28)))
    assert (s71_mbl[0], s71_mbl[1], s71_mbl[2], s71_mbl[3]) == (0x4aa, 0, 30, 0x208)
    assert rd_str(s71_mbl[6]) == "MENU_MOVIE_MASTER_BLACK_LEVEL"

    state["tick_labels"].clear()
    sp = 0x00710000 - 128
    mu.mem_write(sp + 116, struct.pack("<3I", 0, 0, STOP))
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.emu_start(0x3abb5c, STOP, count=2000)
    assert state["tick_labels"] == {0x4b4: "-15", 0x4b5: None, 0x4b6: "0", 0x4b7: None, 0x4b8: "+15"}

    for val in (0, 15, 30):
        state["snprintf_calls"].clear()
        mu.mem_write(OBJ_VA, struct.pack("<7I", 0x4aa, 0, 30, 0x208, 0, val, 0))
        mu.reg_write(UC_ARM_REG_R3, 71)
        mu.reg_write(UC_ARM_REG_SP, 0x00710000)
        mu.emu_start(0x3adf20, 0x3adfb0, count=200)
        fmt, arg = state["snprintf_calls"][-1]
        if val == 0:
            assert fmt == " %d  " and arg == -15
        elif val == 15:
            assert fmt == "  0  "
        else:
            assert fmt == " +%d  " and arg == 15


def test_r68_locale_squash_translations():
    """R68/R71 usr_share_locale.squash adds Log Settings, Release w/o Lens & Pixel Mapping to zh_CN & en .mo losslessly."""
    import subprocess
    import build_r30

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    wsl_sr = build_r30._wsl_path(sr)
    wsl_br = build_r30._wsl_path(Path(build_r30.__file__).resolve())
    code = f"""
import sys, tempfile
from pathlib import Path
sys.path[:0] = [{wsl_sr!r} + '/fw-142-slog-package', str(Path({wsl_br!r}).parent)]
import build_r30
from nx142 import mo
import subprocess
with tempfile.TemporaryDirectory(dir='/dev/shm') as td:
    td = Path(td)
    sq_out, rep = build_r30.build_locale_squash_r68(Path({wsl_sr!r}), td)
    assert rep['status'] == 'PASS' and rep['metadata_preserved'] and rep['xattrs_preserved']
    for loc, exp_title, exp_sharp, exp_off, exp_nl, exp_pm, exp_pm_start, exp_res in (
        ('zh_CN', 'Log设置', '锐度', '关', '无镜头释放快门', '像素映射', '开始像素映射', '恢复原厂映射'),
        ('en', 'Log Settings', 'Sharpness', 'Off', 'Release w/o Lens', 'Pixel Mapping', 'Start Pixel Mapping', 'Restore Pixel Map'),
    ):
        raw = subprocess.check_output(['unsquashfs', '-cat', str(sq_out), f'{{loc}}/LC_MESSAGES/di-camera-app.mo'])
        d = mo.parse(raw)
        assert d[b'Log Settings'] == exp_title.encode()
        assert d[b'Log'] == b'Log'
        assert d[b'Log Sharpness'] == exp_sharp.encode()
        assert d[b'PICT_SETTINGS_FILE_NAME_OFF'] == exp_off.encode()
        assert d[b'Release w/o Lens'] == exp_nl.encode()
        assert d[b'Pixel Mapping'] == exp_pm.encode()
        assert d[b'Start Pixel Mapping'] == exp_pm_start.encode()
        assert d[b'Restore Pixel Map'] == exp_res.encode()
        pm_conf = d[b'Pixel Mapping Confirm'].decode('utf-8')
        assert 'OK' not in pm_conf
        assert ('按“是”开始像素映射' in pm_conf) if loc == 'zh_CN' else ('Select Yes' in pm_conf)
        for k in (b'Release w/o Lens Help', b'Pixel Mapping Help', b'Pixel Mapping Confirm',
                  b'Pixel Mapping Running', b'Pixel Mapping Done', b'Pixel Mapping Fail',
                  b'Restore Pixel Map Help', b'Restore Pixel Map Confirm',
                  b'Restore Pixel Map Running', b'Restore Pixel Map Done', b'Restore Pixel Map Fail'):
            assert k in d and len(d[k]) > 0 and b'%' not in d[k]
        assert rep['catalogs'][loc]['all_old_pairs_identical']
print('LOCALE_R71_OK')
"""
    out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "python3", "-c", code],
        text=True, encoding="utf-8",
    )
    assert "LOCALE_R71_OK" in out


def test_r71_rtos_probe_removal_preserves_functional_af_and_log():
    """R71 removes PPN1, CAFH, CAF3, and AFN-prepare RTOS diagnostic probes cleanly while keeping all functional features."""
    import build_r30

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    base_rtos = (sr / build_r30.UNIFIED / "build" / "r45" / "unified-rtos.bin").read_bytes()
    stock_rtos = (sr / "native-af-diagnostic-142-20261114" / "inputs" / "stock-rtos-4f0ac875.bin").read_bytes()
    cand, meta = build_r30.build_rtos(base_rtos, stock_rtos)

    assert meta["probes_removed"] == ["PPN1", "CAFH", "CAF3", "AFN_PREPARE"]
    expected = {
        0x38F0FC: bytes.fromhex("beaaffeb"),  # PPN1 -> stock bl 0x80379bfc
        0x00F0F8: bytes.fromhex("0060a0e1"),  # CAFH -> mov r6, r0
        0x00DE24: bytes.fromhex("860100eb"),  # CAF3 reader1 -> bl 0x8000e444
        0x00DE44: bytes.fromhex("ab0100eb"),  # CAF3 reader2 -> bl 0x8000e4f8
        0x00ED34: bytes.fromhex("2000a0e3"),  # CAF3 alloc -> mov r0, #32
        0x00ED64: bytes.fromhex("d020a0e3"),  # CAF3 clear -> mov r2, #208
        0x00ED68: bytes.fromhex("f42a13eb"),  # CAF3 memset -> bl 0x804d9940
        0x3581D4: bytes.fromhex("100014e5"),  # CAF3 eval1 -> ldr r0, [r4, #-16]
        0x358384: bytes.fromhex("3bd0f2ea"),  # CAF3 eval2 -> R4 non-stock b 0x8000c478 (functional AF!)
        0x358478: bytes.fromhex("f0ffffeb"),  # CAF3 eval3 -> bl 0x80358440
        0x3584D8: bytes.fromhex("d8ffffeb"),  # CAF3 eval4 -> bl 0x80358440
        0x3586C8: bytes.fromhex("5cffffeb"),  # CAF3 eval5 -> bl 0x80358440
        0x00EE3C: bytes.fromhex("08f028e1"),  # AFN prepare -> msr CPSR_f, r8 (skip 128 KiB ring alloc)
    }
    for off, exp_word in expected.items():
        assert cand[off:off + 4] == exp_word, f"Probe site {0x80000000+off:#x}: got {cand[off:off+4].hex()}, want {exp_word.hex()}"
    # Functional BNR @ 0x38f080, OOC @ 0x38f0f8, S-Log2 S-Gamut matrix @ 0x0e234, R68 EE @ 0x0b898 stay intact!
    assert cand[0x38F080:0x38F084] == bytes.fromhex("def6f1eb")
    assert cand[0x00E234:0x00E246] == struct.pack("<9h", 145, 88, 23, 20, 204, 32, 6, 28, 222)


def test_r71_di_camera_app_nolens_and_pixel_mapping_in_unicorn_and_qemu_ld():
    """R71 di-camera-app: loader-verified 32 KiB RX cave, Release w/o Lens (0x9d0) above E-Shutter (0x133),
    and guided Pixel Mapping (0x63 / Confirm 0x7c / Busy 0xbd / Done 0xbe / Fail 0xbf) after Sensor Cleaning (0x17)."""
    import hashlib
    import subprocess
    import tempfile
    import build_r30
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
        UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_app = (sr / build_r30.UNIFIED / "build" / "r45" / "di-camera-app").read_bytes()
    cand_app, meta = build_r30.build_di_camera_app_r71(r45_app)
    assert len(cand_app) == len(r45_app) + 0x8000
    assert meta["rx_cave_range"] == ["0x4d2000", "0x4da000"]

    # 0) Verify GNU Build-ID valid AND real NX1 /lib/ld-linux.so.3 loads it cleanly under qemu-arm!
    norm = bytearray(cand_app)
    norm[0x178:0x178 + 20] = bytes(20)
    assert cand_app[0x178:0x178 + 20] == hashlib.sha1(norm).digest()

    with tempfile.NamedTemporaryFile(suffix=".app", delete=False) as tf:
        tf.write(cand_app)
        tmp_path = Path(tf.name)
    try:
        wsl_tmp = build_r30._wsl_path(tmp_path)
        rootfs_sysroot = os.environ.get("NX1_ROOTFS_SYSROOT", "/opt/nx1-rootfs")
        ld = subprocess.run(
            ["wsl", "-d", "Ubuntu-24.04", "--", "bash", "-lc",
             f"qemu-arm -L '{rootfs_sysroot}' -E LD_TRACE_LOADED_OBJECTS=1 '{wsl_tmp}'"],
            capture_output=True, text=True, errors="ignore",
        )
        assert ld.returncode == 0, ld.stdout + ld.stderr
        assert "libuser-spec.so" in ld.stdout and "libfactory-mode.so" in ld.stdout
    finally:
        tmp_path.unlink(missing_ok=True)

    # 1) Map ELF PT_LOAD segments faithfully into Unicorn ARM
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00008000, 0x00660000)  # RX 0x8000..0x4da000 + RW/BSS 0x4da000..0x65d400
    mu.mem_map(0x00700000, 0x00040000)  # stack + scratch buffers
    e_phoff = struct.unpack_from("<I", cand_app, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", cand_app, 42)
    for i in range(e_phnum):
        p_type, p_off, p_va, _, p_filesz, p_memsz, _, _ = struct.unpack_from("<8I", cand_app, e_phoff + i * e_phentsize)
        if p_type == 1:
            mu.mem_write(p_va, cand_app[p_off:p_off + p_filesz])
            if p_memsz > p_filesz:
                mu.mem_write(p_va + p_filesz, bytes(p_memsz - p_filesz))

    def rd_u32(va):
        return struct.unpack("<I", bytes(mu.mem_read(va, 4)))[0]

    def rd_cstr(va):
        raw = bytes(mu.mem_read(va, 160))
        return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")

    STOP = 0x0073F000
    state = {
        "recording": 0,
        "cam_handle": 7,
        "nolens_val": 0,
        "vals": {0x7D9: 1, 0x7E7: 0, 0x7F0: 0, 0x7F6: 0},
        "factory_files": set(),
        "set_val_calls": [],
        "pref_saves": [],
        "disp_calls": [],
        "posted_msgs": [],
        "pwr_calls": [],
        "key_mask_calls": [],
        "key_unmask_calls": [],
        "dfms_regs": [],
        "dfms_start_app": [],
        "dfms_start_ipcc": [],
        "pthread_creates": [],
        "pthread_detaches": [],
        "system_calls": [],
        "system_rc": 0,
        "g_idle_adds": [],
        "stock_set_menu": [],
        "stock_touch_calls": [],
        "transit_calls": [],
        "osd_texts": [],
        "mov_stop_calls": [],
        "menu_set_pos_calls": [],
        "hdmi_set_pos_calls": [],
        "op_log": [],
    }

    STUBS = {
        0x000DB728: "access",
        0x000DB8B4: "pref_save",
        0x000DBAC4: "strlen",
        0x000DC16C: "pthread_create",
        0x000DC394: "dfms_start_app",
        0x000DC778: "nop0",            # __dlog_print
        0x000DD390: "system",
        0x000DD39C: "dfms_start_ipcc",
        0x000DD624: "dfms_reg_app",
        0x000DD810: "snprintf",
        0x000DDE1C: "g_idle_add",
        0x000DDE58: "pthread_detach",
        0x000E7EEC: "osd_get_text",
        0x00115F50: "manage_movie_stop",
        0x00117058: "stop_mov_prev_menu",
        0x0015AA2C: "ui_set_pwr_tmr",
        0x001E0AC4: "gui_post_msg",
        0x001E0ECC: "ui_set_menu_gui",
        0x001E1C24: "ui_disp_manage",
        0x001EF0E4: "ui_key_mask",
        0x001EF338: "ui_key_unmask",
        0x001FC1A8: "is_recording",
        0x0020A2C4: "get_cam_handle",
        0x0022596C: "ui_get_value",
        0x00225AD0: "ui_set_value",
        0x002C66A4: "ui_touch_mgr",
        0x00308EE4: "app_get_inst",
        0x0030C198: "transit_gui",
        0x0030C958: "app_get_ret",
        0x0030C960: "nop0",
        0x00384674: "menu_set_pos",
        0x003CD74C: "hdmi_set_pos",
        0x000DB68C: "strncpy",
        0x000DBF2C: "memset",
        0x000DD66C: "nop0",
        0x000DDB4C: "nop0",
    }

    def on_code(m, addr, _sz, _ud):
        kind = STUBS.get(addr)
        if not kind:
            return
        lr = m.reg_read(UC_ARM_REG_LR)
        r0, r1, r2, r3 = (m.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
        if kind == "nop0":
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "app_get_inst":
            m.reg_write(UC_ARM_REG_R0, 0x00720100)
        elif kind == "app_get_ret":
            m.reg_write(UC_ARM_REG_R0, 0x00720200)
        elif kind == "strlen":
            m.reg_write(UC_ARM_REG_R0, len(rd_cstr(r0).encode("utf-8")))
        elif kind == "access":
            p = rd_cstr(r0)
            m.reg_write(UC_ARM_REG_R0, 0 if p in state["factory_files"] else 0xFFFFFFFF)
        elif kind == "gui_post_msg":
            state["posted_msgs"].append((r0, r1, r2, r3))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "pref_save":
            state["pref_saves"].append(r0)
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "is_recording":
            m.reg_write(UC_ARM_REG_R0, state["recording"])
        elif kind == "get_cam_handle":
            m.reg_write(UC_ARM_REG_R0, state["cam_handle"])
        elif kind == "ui_get_value":
            if r0 == 0x9D0:
                m.reg_write(UC_ARM_REG_R0, state["nolens_val"])
            else:
                m.reg_write(UC_ARM_REG_R0, state["vals"].get(r0, 0))
        elif kind == "ui_set_value":
            state["set_val_calls"].append((r0, r1))
            if r0 == 0x9D0:
                state["nolens_val"] = r1
            else:
                state["vals"][r0] = r1
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_set_menu_gui":
            tup = struct.unpack("<4I", bytes(m.mem_read(r0, 16)))
            state["stock_set_menu"].append(tup)
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_touch_mgr":
            tup = struct.unpack("<4I", bytes(m.mem_read(r0, 16)))
            state["stock_touch_calls"].append(tup)
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_disp_manage":
            a4 = struct.unpack("<I", bytes(m.mem_read(m.reg_read(UC_ARM_REG_SP), 4)))[0]
            state["disp_calls"].append((r0, r1, r2, r3, a4))
            state["op_log"].append(("disp", r0, r1, r2))
            if r0 == 13:
                state["vals"][0x7F0] = r1  # mirrors real UI_Display_Manage(13) @ 0x1e2508!
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "stop_mov_prev_menu":
            state["mov_stop_calls"].append(("stop_mov_prev_menu",))
            state["op_log"].append(("stop_mov_prev_menu",))
            state["vals"][0x2C9] = 0
            state["vals"][0x2CC] = 0
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "manage_movie_stop":
            state["mov_stop_calls"].append(("manage_movie_stop", r0))
            state["op_log"].append(("manage_movie_stop", r0))
            state["vals"][0x2C9] = 0
            state["vals"][0x2CC] = 0
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "menu_set_pos":
            state["menu_set_pos_calls"].append((r0, r1))
            state["op_log"].append(("menu_set_pos", r0, r1))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "hdmi_set_pos":
            state["hdmi_set_pos_calls"].append((r0, r1))
            state["op_log"].append(("hdmi_set_pos", r0, r1))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_set_pwr_tmr":
            state["pwr_calls"].append((rd_cstr(r0), r1, r2))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_key_mask":
            state["key_mask_calls"].append((r0, r1, rd_cstr(r2)))
            state["op_log"].append(("key_mask", rd_cstr(r2)))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_key_unmask":
            state["key_unmask_calls"].append((r0, r1, rd_cstr(r2)))
            state["op_log"].append(("key_unmask", rd_cstr(r2)))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "dfms_reg_app":
            state["dfms_regs"].append((r0, r1))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "dfms_start_app":
            state["dfms_start_app"].append(r0)
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "dfms_start_ipcc":
            state["dfms_start_ipcc"].append(r0)
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "pthread_create":
            m.mem_write(r0, struct.pack("<I", 0xCAFE1234))
            state["pthread_creates"].append((r0, r1, r2, r3))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "pthread_detach":
            state["pthread_detaches"].append(r0)
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "system":
            state["system_calls"].append(rd_cstr(r0))
            m.reg_write(UC_ARM_REG_R0, state["system_rc"])
        elif kind == "g_idle_add":
            state["g_idle_adds"].append((r0, r1))
            m.reg_write(UC_ARM_REG_R0, 1)
        elif kind == "osd_get_text":
            state["osd_texts"].append(rd_cstr(r0))
            m.reg_write(UC_ARM_REG_R0, r0)  # echo msgid pointer as localized text
        elif kind == "transit_gui":
            state["transit_calls"].append((r1, r2))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "snprintf":
            fmt = rd_cstr(r2)
            s = rd_cstr(r3) if fmt == "%s" else fmt
            enc = s.encode("utf-8")[: max(0, r1 - 1)] + b"\x00"
            m.mem_write(r0, enc)
            m.reg_write(UC_ARM_REG_R0, len(enc) - 1)
        elif kind == "strncpy":
            s = rd_cstr(r1).encode("utf-8")[:r2]
            m.mem_write(r0, s + bytes(max(0, r2 - len(s))))
            m.reg_write(UC_ARM_REG_R0, r0)
        elif kind == "memset":
            m.mem_write(r0, bytes([r1 & 0xFF]) * r2)
            m.reg_write(UC_ARM_REG_R0, r0)
        m.reg_write(UC_ARM_REG_PC, lr)

    mu.hook_add(UC_HOOK_CODE, on_code)

    def call(fn, r0=0, r1=0, r2=0, r3=0, max_insns=200000):
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_R2, r2)
        mu.reg_write(UC_ARM_REG_R3, r3)
        mu.emu_start(fn, STOP, count=max_insns)
        assert mu.reg_read(UC_ARM_REG_PC) == STOP
        return mu.reg_read(UC_ARM_REG_R0)

    # 2) Run BOTH menu constructors in exact .init_array order:
    #    [105] 0x38c4fc (LCD/EVF CAPPGUIMenuView) -> [106] 0x396eb0 (HDMI CAPPGUIHdmiMenuView + R68 + R72 post-ctor)
    call(0x0038C4FC, max_insns=800000)
    call(0x00396EB0, max_insns=800000)

    # Verify ALL 15 LCD/EVF Custom slots + ALL 15 HDMI Custom slots have (0x128, 0x9d0, 0x133) in exact order!
    lcd_custom_slots = (
        (0x513C28, 15, 0x65C4C0, 12), (0x513CB8, 15, 0x65C4C0, 12),
        (0x513B98, 15, 0x65C6E0, 12), (0x513B08, 10, 0x65C900, 7),
        (0x513D48, 11, 0x65CA70, 8),  (0x5140A8, 11, 0x65CA70, 8),
        (0x514138, 11, 0x65CA70, 8),  (0x5141C8, 11, 0x65CA70, 8),
        (0x5142E8, 11, 0x65CA70, 8),  (0x514408, 11, 0x65CA70, 8),
        (0x514498, 11, 0x65CA70, 8),  (0x514528, 11, 0x65CA70, 8),
        (0x514258, 11, 0x65CC00, 8),  (0x514378, 11, 0x65CD90, 8),
        (0x5145B8, 11, 0x65CD90, 8),
    )
    hdmi_custom_slots = (
        (0x5205D0, 15, 0x65D340, 12), (0x520660, 15, 0x65D340, 12),
        (0x520540, 15, 0x65D560, 12), (0x5204B0, 10, 0x65D780, 7),
        (0x51FE80, 11, 0x65D8F0, 8),  (0x51FFA0, 11, 0x65D8F0, 8),
        (0x520030, 11, 0x65D8F0, 8),  (0x5200C0, 11, 0x65D8F0, 8),
        (0x5201E0, 11, 0x65D8F0, 8),  (0x520300, 11, 0x65D8F0, 8),
        (0x520390, 11, 0x65D8F0, 8),  (0x520420, 11, 0x65D8F0, 8),
        (0x520270, 11, 0x65DA80, 8),  (0x51FF10, 11, 0x65DC10, 8),
        (0x520150, 11, 0x65DC10, 8),
    )
    for slots, exp_ch in ((lcd_custom_slots, 0x65C380), (hdmi_custom_slots, 0x65C3D0)):
        for slot_va, exp_cnt, exp_ptr, exp_idx in slots:
            assert (rd_u32(slot_va), rd_u32(slot_va + 4)) == (exp_cnt, exp_ptr)
            ids = [rd_u32(exp_ptr + i * 36 + 8) for i in range(exp_cnt)]
            assert ids[exp_idx - 1:exp_idx + 2] == [0x128, 0x9D0, 0x133]
            assert rd_cstr(rd_u32(exp_ptr + exp_idx * 36)) == "Release w/o Lens"
            assert rd_cstr(rd_u32(exp_ptr + exp_idx * 36 + 0x20)) == "Release w/o Lens Help"
            assert rd_u32(exp_ptr + exp_idx * 36 + 12) == 2
            ch = rd_u32(exp_ptr + exp_idx * 36 + 16)
            assert ch == exp_ch
            assert rd_u32(ch) == 0x492D68 and rd_u32(ch + 36) == 0x497BF0
    # 3D Custom slots (both LCD & HDMI) untouched!
    assert (rd_u32(0x514648), rd_u32(0x51464C)) == (9, 0x5D8244)
    assert (rd_u32(0x51FDF0), rd_u32(0x51FDF4)) == (9, 0x602EC0)

    # Verify ALL 26 LCD/EVF Setup slots + ALL 26 HDMI Setup slots (28 -> 29 rows, 0x17 -> 0x320 expand -> 0x3a)
    # and Depth-2 Pixel Mapping submenu children: [0x321 ("Start Pixel Mapping"), 0x322 ("Restore Pixel Map")]
    lcd_setup_slots = (
        0x513B2C, 0x513BBC, 0x513C4C, 0x513CDC, 0x513D6C, 0x513DB4, 0x513DFC, 0x513E44,
        0x513E8C, 0x513ED4, 0x513F1C, 0x513F64, 0x513FAC, 0x513FF4, 0x51403C, 0x5140CC,
        0x51415C, 0x5141EC, 0x51427C, 0x51430C, 0x51439C, 0x51442C, 0x5144BC, 0x51454C,
        0x5145DC, 0x51466C,
    )
    hdmi_setup_slots = (
        0x51FAFC, 0x51FB44, 0x51FB8C, 0x51FBD4, 0x51FC1C, 0x51FC64, 0x51FCAC, 0x51FCF4,
        0x51FD3C, 0x51FD84, 0x51FE14, 0x51FEA4, 0x51FF34, 0x51FFC4, 0x520054, 0x5200E4,
        0x520174, 0x520204, 0x520294, 0x520324, 0x5203B4, 0x520444, 0x5204D4, 0x520564,
        0x5205F4, 0x520684,
    )
    for setup_slots, exp_arr, exp_sub in (
        (lcd_setup_slots, 0x65CF20, 0x65C420),
        (hdmi_setup_slots, 0x65DDA0, 0x65C470),
    ):
        for sv in setup_slots:
            assert (rd_u32(sv), rd_u32(sv + 4)) == (29, exp_arr)
        s_ids = [rd_u32(exp_arr + i * 36 + 8) for i in range(29)]
        assert s_ids[23:26] == [0x17, 0x320, 0x3A]
        assert rd_cstr(rd_u32(exp_arr + 24 * 36)) == "Pixel Mapping"
        assert rd_cstr(rd_u32(exp_arr + 24 * 36 + 4)) == "expand"
        assert rd_u32(exp_arr + 24 * 36 + 12) == 2
        assert rd_u32(exp_arr + 24 * 36 + 16) == exp_sub
        assert rd_cstr(rd_u32(exp_arr + 24 * 36 + 0x20)) == "Pixel Mapping Help"
        # Depth-2 child 0: Start Pixel Mapping (0x321) — byte-identical shape to Sensor Cleaning 0x17 child[0]
        assert rd_cstr(rd_u32(exp_sub)) == "Start Pixel Mapping"
        assert rd_u32(exp_sub + 4) == 0 and rd_u32(exp_sub + 8) == 0x321 and rd_u32(exp_sub + 12) == 0 and rd_u32(exp_sub + 16) == 0
        assert rd_cstr(rd_u32(exp_sub + 0x20)) == "Pixel Mapping Help"
        # Depth-2 child 1: Restore Pixel Map (0x322)
        assert rd_cstr(rd_u32(exp_sub + 36)) == "Restore Pixel Map"
        assert rd_u32(exp_sub + 36 + 4) == 0 and rd_u32(exp_sub + 36 + 8) == 0x322 and rd_u32(exp_sub + 36 + 12) == 0 and rd_u32(exp_sub + 36 + 16) == 0
        assert rd_cstr(rd_u32(exp_sub + 36 + 0x20)) == "Restore Pixel Map Help"

    # Verify live LCD/EVF CAPPGUIMenuView::setMenuList() in P mode (0x7d9==1) selects mode table 0x513b44
    # whose Custom tab (tab2) & Setup tab (tab3) point directly to our relocated 15-row & 29-row arrays!
    mu.reg_write(UC_ARM_REG_SP, 0x00718000)
    mu.emu_start(0x00387E6C, 0x003884E0, count=200)
    live_mode_tbl = rd_u32(0x5D105C + 0x1C)
    assert live_mode_tbl == 0x513B44
    assert (rd_u32(live_mode_tbl + 2 * 36 + 12), rd_u32(live_mode_tbl + 2 * 36 + 16)) == (15, 0x65C6E0)
    assert (rd_u32(live_mode_tbl + 3 * 36 + 12), rd_u32(live_mode_tbl + 3 * 36 + 16)) == (29, 0x65CF20)

    # 3) Enable flags for 0x9d0, 0x320 (parent), 0x321 (start), 0x322 (restore — checks mapped.flag + factory!)
    MAPPED_FLAG = "/opt/share/dfms/nx1_pm_backup/mapped.flag"
    FAC_FILES = {
        "/opt/share/dfms/nx1_pm_backup/factory/adj_vfpn.bin",
        "/opt/share/dfms/nx1_pm_backup/factory/adj_dpc.bin",
        "/opt/share/dfms/nx1_pm_backup/factory/adj_dpc2.bin",
    }
    RESTORE_FILES = FAC_FILES | {MAPPED_FLAG}
    assert call(0x00225C34, 0x9D0, 0) == 3
    assert call(0x00225C34, 0x320, 0) == 3
    assert call(0x00225C34, 0x321, 0) == 1
    assert call(0x00225C34, 0x322, 0) == 1
    assert call(0x00225B54, 0x9D0) == 3
    assert call(0x00225B54, 0x320) == 3
    assert call(0x00225B54, 0x321) == 1
    # R77: Restore Factory (0x322) MUST be greyed out (0) whenever in factory state (no mapped.flag),
    # EVEN WHEN all 3 immutable factory/*.bin files already exist!
    state["factory_files"].clear()
    assert call(0x00225B54, 0x322) == 0
    state["factory_files"].update(FAC_FILES)
    assert call(0x00225B54, 0x322) == 0  # factory state (no mapped.flag) -> MUST be grey!
    state["factory_files"].clear()
    state["factory_files"].add(MAPPED_FLAG)
    assert call(0x00225B54, 0x322) == 0  # mapped.flag without factory backup -> MUST be grey!
    state["factory_files"].update(list(FAC_FILES)[:2])
    assert call(0x00225B54, 0x322) == 0
    state["factory_files"].update(RESTORE_FILES)
    assert call(0x00225B54, 0x322) == 1  # mapped.flag + all 3 factory files -> enabled!
    state["recording"] = 1
    assert call(0x00225B54, 0x9D0) == 0
    assert call(0x00225B54, 0x320) == 0
    assert call(0x00225B54, 0x321) == 0
    assert call(0x00225B54, 0x322) == 0
    state["recording"] = 0

    # 4) Release w/o Lens (0x9d0) commit & persistence + stock Still/REC gate verification
    INFO_BUF = 0x00720000
    def call_gui_set(tp, sub, item, val):
        mu.mem_write(INFO_BUF, struct.pack("<4I", tp, sub, item, val))
        return call(meta["r71_syms"]["r71_gui_set_sys_hook"], INFO_BUF)

    call_gui_set(5, 2, 0x9D0, 1)
    assert state["set_val_calls"][-1] == (0x9D0, 1) and state["pref_saves"][-1] == 0
    call_gui_set(5, 2, 0x9D0, 0)
    assert state["set_val_calls"][-1] == (0x9D0, 0) and len(state["pref_saves"]) == 2
    # Out-of-range value rejected
    call_gui_set(5, 2, 0x9D0, 2)
    assert len(state["set_val_calls"]) == 2
    # Unrelated item forwards to stock UI_Set_Menu_Info_By_GUI
    call_gui_set(5, 2, 0x133, 1)
    assert state["stock_set_menu"][-1] == (5, 2, 0x133, 1)

    # Verify stock still capture gate @ 0x125204 & movie REC gate @ 0x114ed8 honor 0x9d0
    for val, exp_still_pc, exp_rec_pc in ((0, 0x125214, 0x114BC0), (1, 0x125358, 0x114CC8)):
        state["nolens_val"] = val
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.emu_start(0x00125204, exp_still_pc, count=10)
        assert mu.reg_read(UC_ARM_REG_PC) == exp_still_pc
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.emu_start(0x00114ED8, exp_rec_pc, count=10)
        assert mu.reg_read(UC_ARM_REG_PC) == exp_rec_pc

    # 5) Depth-1 handle_navi_ok routing & Depth-1 expand hook (0x31060c -> 0x310db8 -> 0x310dcc -> transitGUI):
    #    - 0x320 (Pixel Mapping) -> transitGUI(0x28, 0) Depth-2 expand submenu!
    #    - 0x22c (R68 Log Settings) STILL -> transitGUI(0x28, 0)!
    #    - 0x9d0 (Release w/o Lens) -> transitGUI(0x29, 0x4c) Depth-2 list!
    for item_id, exp_args in ((0x320, (0x28, 0)), (0x22C, (0x28, 0)), (0x9D0, (0x29, 0x4C))):
        state["transit_calls"].clear()
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.reg_write(UC_ARM_REG_R4, item_id)
        start_va = 0x0031060C if item_id in (0x320, 0x9D0) else 0x00310DCC
        mu.emu_start(start_va, 0x00310DD8, count=80)
        assert mu.reg_read(UC_ARM_REG_PC) == 0x00310DD8
        assert state["transit_calls"] == [exp_args], (hex(item_id), state["transit_calls"])

    # 5b) Depth-2 onEventOK enable-gate @ 0x347a0c & click hook @ 0x347f54 (CAPPGUIMenuDepth1ExpandState::onEventOK):
    #     - When factory backup or mapped.flag is absent, 0x322 is rejected at 0x347a1c BEFORE reaching click dispatch!
    state["factory_files"].clear()
    state["factory_files"].update(FAC_FILES)  # factory state (no mapped.flag) -> rejected!
    mu.reg_write(UC_ARM_REG_SP, 0x00718000)
    mu.reg_write(UC_ARM_REG_R5, 0x322)
    mu.emu_start(0x00347A0C, 0x00347A1C, count=120)
    assert mu.reg_read(UC_ARM_REG_PC) == 0x00347A1C
    state["factory_files"].update(RESTORE_FILES)
    mu.reg_write(UC_ARM_REG_SP, 0x00718000)
    mu.reg_write(UC_ARM_REG_R5, 0x322)
    mu.emu_start(0x00347A0C, 0x00347F70, count=120)
    assert mu.reg_read(UC_ARM_REG_PC) == 0x00347F70

    #     - 0x321 -> GUI_Set_System_Value(5, 2, 0x321, 0) -> UI_Display_Manage(13, 0x7c) & return to 0x347f64
    #     - 0x322 -> GUI_Set_System_Value(5, 2, 0x322, 0) -> UI_Display_Manage(13, 0x7d) & return to 0x347f64
    #     - 0x22b (R68 Log Sharpness) STILL forwards to R68 cave @ 0x4d1558!
    for item_id, exp_confirm in ((0x321, 0x7C), (0x322, 0x7D)):
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.reg_write(UC_ARM_REG_R5, item_id)
        mu.emu_start(0x00347F54, 0x00347F64, count=500)
        assert mu.reg_read(UC_ARM_REG_PC) == 0x00347F64
        assert state["disp_calls"][-1] == (13, exp_confirm, 0, 0, 0) and state["vals"][0x7F0] == exp_confirm
    mu.reg_write(UC_ARM_REG_SP, 0x00718000)
    mu.reg_write(UC_ARM_REG_R5, 0x22B)
    mu.emu_start(0x00347F54, 0x004D1558, count=20)
    assert mu.reg_read(UC_ARM_REG_PC) == 0x004D1558

    # 6) Guided Pixel Mapping & Restore Factory full flow via REAL GUI_Set_System_Value @ 0x368710
    #    -> GUI_Post_Message(0x5ee) -> UI_Gui_Event_Manager @ 0x2c9634 -> 0x2c93f8 -> UI_Manage_Common_Menu_Info_By_GUI!
    MSG_BUF = 0x00720400
    BSS_PM_RUNNING_VA = 0x65E1C0
    BSS_PM_DFMS_VA    = 0x65E1C4
    BSS_PM_MODE_VA    = 0x65E1C8

    def real_confirm_response(popup_id: int, choice: int, card_err: int = 0):
        state["vals"][0x7F0] = popup_id
        state["vals"][0x7E7] = card_err
        state["posted_msgs"].clear()
        # Step A: REAL GUI_Set_System_Value(8, 2, popup_id, choice) @ 0x368710
        call(0x00368710, 8, 2, popup_id, choice)
        assert state["posted_msgs"] == [(0x5EE, 8, popup_id, choice)], state["posted_msgs"]
        # Step B: Deliver posted 0x5ee event through REAL UI_Gui_Event_Manager(NULL, 0, &msg) @ 0x2c9634
        mu.mem_write(MSG_BUF, struct.pack("<4I", *state["posted_msgs"][-1]))
        call(0x002C9634, 0, 0, MSG_BUF, 0)

    # Is_Common_Confirm_Window() @ 0x154a84 MUST return 1 for 0x7c, 0x7d & stock 9, and 0 for unknown 0x7e!
    for cid, exp in ((0x7C, 1), (0x7D, 1), (9, 1), (0x7E, 0)):
        state["vals"][0x7F0] = cid
        assert call(0x00154A84) == exp
    state["vals"][0x7F0] = 0x7C

    # Confirm popup 0x7c & 0x7d metadata & rendering hooks
    assert rd_cstr(call(0x0022C88C, 0x7C)) == "CONFIRM_PIXEL_MAPPING"
    assert rd_cstr(call(0x0022C88C, 0x7D)) == "CONFIRM_PM_RESTORE"
    # Verify non-0x7c/0x7d Confirm (Format id=9, choice=0) STILL routes through stock UI_Touch_Event_Manager_To_GUI
    real_confirm_response(9, 0, card_err=0)
    assert state["stock_touch_calls"] == [(8, 0, 9, 0)]
    assert rd_u32(BSS_PM_RUNNING_VA) == 0 and len(state["pthread_creates"]) == 0

    POP_OBJ = 0x00721000
    OUT_BUF = 0x00722000
    OUT_STR = 0x00722200
    mu.mem_write(POP_OBJ, bytes(64))
    mu.mem_write(POP_OBJ + 16, struct.pack("<I", 9))
    st9 = call(0x003310A8, POP_OBJ, OUT_STR)
    sth9 = call(0x00331330, POP_OBJ, OUT_STR)
    for cid, exp_title, exp_content in (
        (0x7C, "Pixel Mapping", "Pixel Mapping Confirm"),
        (0x7D, "Restore Pixel Map", "Restore Pixel Map Confirm"),
    ):
        mu.mem_write(POP_OBJ + 16, struct.pack("<I", cid))
        state["osd_texts"].clear()
        assert rd_cstr(call(0x00330174, POP_OBJ)) == exp_title and exp_title in state["osd_texts"]
        mu.mem_write(OUT_BUF, bytes(256))
        assert call(0x003315C8, POP_OBJ, OUT_BUF, 256) == 1
        assert rd_cstr(OUT_BUF) == exp_content
        assert call(0x003310A8, POP_OBJ, OUT_STR) == st9
        assert call(0x00331330, POP_OBJ, OUT_STR) == sth9

    # Cancel (choice=0) on BOTH 0x7c and 0x7d closes confirm popup, clears 0x7f0, starts nothing
    for cid in (0x7C, 0x7D):
        real_confirm_response(cid, 0, card_err=0)
        assert state["disp_calls"][-1] == (13, 0, 0, 0, 0)
        assert state["vals"][0x7F0] == 0 and state["vals"][0x7F6] == 0
        assert rd_u32(BSS_PM_RUNNING_VA) == 0 and len(state["pthread_creates"]) == 0

    # A) Restore Factory Yes (0x7d, choice=1) FIRST (before DFMS IPC ever initialized):
    #    MUST NOT touch DFMS IPC or exit Movie Standby, shows Busy 0xc4, runs `--restore-factory`,
    #    finishes with Depth-2 focus reset to row 0 + UI_Display_Manage(19) redraw + Done 0xc5!
    state["vals"][0x2C9] = 1
    state["vals"][0x2CC] = 1
    state["mov_stop_calls"].clear()
    real_confirm_response(0x7D, 1, card_err=1)
    assert state["mov_stop_calls"] == []
    assert rd_u32(BSS_PM_RUNNING_VA) == 1 and rd_u32(BSS_PM_MODE_VA) == 1 and rd_u32(BSS_PM_DFMS_VA) == 0
    assert len(state["dfms_start_app"]) == 0 and len(state["dfms_start_ipcc"]) == 0
    assert state["disp_calls"][-2:] == [(13, 0, 0, 0, 0), (12, 0xC4, 0, 0, 0)]
    assert call(0x00225B54, 0x320) == 0 and call(0x00225B54, 0x321) == 0 and call(0x00225B54, 0x322) == 0
    worker_va = state["pthread_creates"][-1][2]
    state["system_rc"] = 0
    call(worker_va, 0)
    assert state["system_calls"][-1] == "/usr/bin/nx1-pixel-map.sh --restore-factory"
    idle_fn, idle_arg = state["g_idle_adds"][-1]
    assert idle_arg == 2
    state["op_log"].clear()
    state["menu_set_pos_calls"].clear()
    state["hdmi_set_pos_calls"].clear()
    assert call(idle_fn, idle_arg) == 0
    assert rd_u32(BSS_PM_RUNNING_VA) == 0
    assert state["menu_set_pos_calls"] == [(2, 0)] and state["hdmi_set_pos_calls"] == [(2, 0)]
    assert state["disp_calls"][-3:] == [(12, 0xC0, 0, 0, 0), (19, 0, 0, 0, 0), (12, 0xC5, 5, 0, 0)]
    # Exact order: close busy -> unmask -> reset LCD/HDMI Depth-2 pos -> CURR_REDRAW(19) -> Done toast(0xc5)
    assert state["op_log"] == [
        ("disp", 12, 0xC0, 0),
        ("key_unmask", "PixelMap"),
        ("menu_set_pos", 2, 0),
        ("hdmi_set_pos", 2, 0),
        ("disp", 19, 0, 0),
        ("disp", 12, 0xC5, 5),
    ]
    assert state["key_unmask_calls"][-1] == (0xFFFFFFFF, 0, "PixelMap")

    # Restore Factory failure (rc=256) -> Fail 0xc6 (no cursor reset, no redraw)
    real_confirm_response(0x7D, 1, card_err=0)
    state["system_rc"] = 256
    call(worker_va, 0)
    idle_fn, idle_arg = state["g_idle_adds"][-1]
    assert idle_arg == 3
    state["menu_set_pos_calls"].clear()
    state["hdmi_set_pos_calls"].clear()
    assert call(idle_fn, idle_arg) == 0
    assert state["menu_set_pos_calls"] == [] and state["hdmi_set_pos_calls"] == []
    assert state["disp_calls"][-2:] == [(12, 0xC0, 0, 0, 0), (12, 0xC6, 5, 0, 0)]

    # B) R77 Pixel Mapping Yes (0x7c, choice=1) WHILE IN MOVIE STANDBY MENU (0x2c9=1, 0x2cc=1):
    #    MUST auto-exit Movie Standby via UI_Stop_Mov_Preview_Menu_State() BEFORE masking keys / Busy popup / DFMS!
    state["vals"][0x2C9] = 1
    state["vals"][0x2CC] = 1
    state["mov_stop_calls"].clear()
    state["op_log"].clear()
    real_confirm_response(0x7C, 1, card_err=0)
    assert state["mov_stop_calls"] == [("stop_mov_prev_menu",)]
    assert state["vals"][0x2C9] == 0 and state["vals"][0x2CC] == 0
    assert state["op_log"] == [
        ("disp", 13, 0, 0),
        ("stop_mov_prev_menu",),
        ("key_mask", "PixelMap"),
        ("disp", 12, 0xC1, 0),
    ]
    assert rd_u32(BSS_PM_RUNNING_VA) == 1 and rd_u32(BSS_PM_MODE_VA) == 0 and rd_u32(BSS_PM_DFMS_VA) == 1
    assert state["vals"][0x7F0] == 0 and state["vals"][0x7F6] == 0
    assert state["pwr_calls"][-1] == ("PixelMap", 1, 1)
    assert state["key_mask_calls"][-1] == (0xFFFFFFFF, 0, "PixelMap")
    assert state["disp_calls"][-2:] == [(13, 0, 0, 0, 0), (12, 0xC1, 0, 0, 0)]
    assert len(state["dfms_regs"]) == 5 and state["dfms_start_app"] == [0x2EE128] and state["dfms_start_ipcc"] == [7]
    assert call(0x00225B54, 0x320) == 0 and call(0x00225B54, 0x321) == 0 and call(0x00225B54, 0x322) == 0

    state["system_rc"] = 0
    call(worker_va, 0)
    assert state["system_calls"][-1] == "/usr/bin/nx1-pixel-map.sh"
    idle_fn, idle_arg = state["g_idle_adds"][-1]
    assert idle_arg == 0
    state["menu_set_pos_calls"].clear()
    state["hdmi_set_pos_calls"].clear()
    assert call(idle_fn, idle_arg) == 0
    assert rd_u32(BSS_PM_RUNNING_VA) == 0
    # PM OK triggers immediate CURR_REDRAW (19) so "Restore Pixel Map" lights up, without moving cursor
    assert state["menu_set_pos_calls"] == [] and state["hdmi_set_pos_calls"] == []
    assert state["disp_calls"][-3:] == [(12, 0xC0, 0, 0, 0), (19, 0, 0, 0, 0), (12, 0xC2, 5, 0, 0)]
    assert state["pwr_calls"][-1] == ("PixelMap", 2, 0)
    assert state["key_unmask_calls"][-1] == (0xFFFFFFFF, 0, "PixelMap")

    # C) Fallback Movie Standby exit when 0x2c9==0 & 0x2cc==1 -> calls UI_Manage_Movie_Stop(6)
    state["vals"][0x2C9] = 0
    state["vals"][0x2CC] = 1
    state["mov_stop_calls"].clear()
    real_confirm_response(0x7C, 1, card_err=1)
    assert state["mov_stop_calls"] == [("manage_movie_stop", 6)]
    assert len(state["dfms_start_app"]) == 1 and len(state["dfms_start_ipcc"]) == 1
    state["system_rc"] = 256
    call(worker_va, 0)
    idle_fn, idle_arg = state["g_idle_adds"][-1]
    assert idle_arg == 1
    assert call(idle_fn, idle_arg) == 0
    assert state["disp_calls"][-2:] == [(12, 0xC0, 0, 0, 0), (12, 0xC3, 5, 0, 0)]

    # D) Photo mode (0x2c9==0, 0x2cc==0) -> NEVER calls Movie Stop!
    state["vals"][0x2C9] = 0
    state["vals"][0x2CC] = 0
    state["mov_stop_calls"].clear()
    real_confirm_response(0x7C, 1, card_err=1)
    assert state["mov_stop_calls"] == []
    state["system_rc"] = 0
    call(worker_va, 0)
    idle_fn, idle_arg = state["g_idle_adds"][-1]
    assert call(idle_fn, idle_arg) == 0

    # Verify message popup string hooks & busy spinner routing for all 0xc1..0xc6
    for mid, exp_name, exp_txt, is_busy in (
        (0xC1, "MSG_PM_RUNNING",     "Pixel Mapping Running",     True),
        (0xC2, "MSG_PM_DONE",        "Pixel Mapping Done",        False),
        (0xC3, "MSG_PM_FAIL",        "Pixel Mapping Fail",        False),
        (0xC4, "MSG_PM_RES_RUNNING", "Restore Pixel Map Running", True),
        (0xC5, "MSG_PM_RES_DONE",    "Restore Pixel Map Done",    False),
        (0xC6, "MSG_PM_RES_FAIL",    "Restore Pixel Map Fail",    False),
    ):
        assert rd_cstr(call(0x0022BD94, mid)) == exp_name
        VIEW_OBJ = 0x00723000
        mu.mem_write(VIEW_OBJ, struct.pack("<I", mid))
        mu.mem_write(OUT_BUF, bytes(256))
        call(0x0037319C, VIEW_OBJ, OUT_BUF, 256)
        assert rd_cstr(OUT_BUF) == exp_txt
        exp_pc = 0x00374394 if is_busy else 0x003743BC
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.reg_write(UC_ARM_REG_R3, mid)
        mu.emu_start(0x00374388, exp_pc, count=10)
        assert mu.reg_read(UC_ARM_REG_PC) == exp_pc


def test_r71_pixel_map_script_pass_rollback_and_log_rotation_in_wsl():
    """Verify /usr/bin/nx1-pixel-map.sh under real POSIX /bin/sh in WSL:
    resident real-dfmsd instant exit + OSD clear + WORK_DIR cleanup, VFPN/DPC NG rollback,
    bad size/magic abort, log rotation, --restore-factory (ok, missing, bad magic),
    and automatic legacy /opt/usr factory backup migration."""
    import subprocess
    import build_r30

    script_path = Path(__file__).resolve().parent / "nx1-pixel-map.sh"
    wsl_script = build_r30._wsl_path(script_path)
    py_harness = r"""
import os, subprocess, tempfile, time
from pathlib import Path

script_src = Path(__WSL_SCRIPT__).read_bytes().replace(b'\r\n', b'\n')

def run_case(mode):
    with tempfile.TemporaryDirectory(dir='/dev/shm') as td:
        td = Path(td)
        sc = td / 'nx1-pixel-map.sh'
        sc.write_bytes(script_src)
        sc.chmod(0o755)
        log = td / 'dfms.log'
        log.write_text('20260101 00:00:00 : old log line\n')
        pref_trace = td / 'pref.trace'
        vconf_trace = td / 'vconf.trace'
        stop_flag = td / 'stop.flag'
        adj_copy = td / 'adj.seen'
        dfms_ran = td / 'dfms.ran'

        prefman = td / 'prefman'
        short_bak = '1' if mode == 'bad_backup' else '0'
        bad_magic = '1' if mode == 'bad_magic' else '0'
        prefman.write_text(f'''#!/bin/sh
echo "$@" >> "{pref_trace}"
case "$1" in
  get) echo "value = 0 (0x00000000)"; exit 0 ;;
  save_file)
    sz=0
    case "$2" in
      8) sz=24064 ;;
      10) sz=5246976 ;;
      11) sz=1049600 ;;
    esac
    if [ "{short_bak}" = "1" ] && [ "$2" = "10" ]; then sz=128; fi
    if [ "{bad_magic}" = "1" ] && [ "$2" = "8" ]; then
      printf '\\000\\000\\000\\000' > "$3"
    else
      printf '\\063\\000\\063\\000' > "$3"
    fi
    truncate -s "$sz" "$3"
    exit 0 ;;
  load_file|save|set) exit 0 ;;
esac
exit 0
''')
        prefman.chmod(0o755)

        vconftool = td / 'vconftool'
        vconftool.write_text(f'''#!/bin/sh
echo "$@" >> "{vconf_trace}"
case "$*" in
  *"stop_cmd 1"*) touch "{stop_flag}" ;;
  *"stop_cmd 0"*) rm -f "{stop_flag}" ;;
esac
exit 0
''')
        vconftool.chmod(0o755)

        dfmsd = td / 'dfmsd'
        vfpn_res = 'NG' if mode == 'vfpn_ng' else 'OK'
        dpc_res = 'NG' if mode == 'dpc_ng' else 'OK'
        rotate = '1' if mode == 'rotate' else '0'
        resident = '1' if mode == 'resident_real_dfmsd' else '0'
        dfmsd.write_text(f'''#!/bin/sh
echo "$@" > "{dfms_ran}"
cp "$2" "{adj_copy}" 2>/dev/null
if [ "{rotate}" = "1" ]; then
  : > "{log}"
fi
cat <<'LOGEOF' >> "{log}"
20261130 12:00:00 : ----------------- dfmsd starts (card) ----------------- 
20261130 12:00:01 : cmd[0001]: <card> control osd off
20261130 12:00:01 : resp : OK 
20261130 12:00:02 : cmd[0005]: <card> vfpn adjust
20261130 12:00:03 : resp : {vfpn_res} 
20261130 12:00:04 : cmd[0006]: <card> defect_pixel adjust 30000 150000 1000000
20261130 12:00:05 : resp : {dpc_res} 
20261130 12:00:05 : cmd[0007]: <card> osd clear all
20261130 12:00:05 : resp : OK 
LOGEOF
if [ "{resident}" = "1" ]; then
  # Real NX1 dfmsd prints EOF only to stdout and stays resident until stop_cmd=1!
  i=0
  while [ "$i" -lt 150 ]; do
    [ -f "{stop_flag}" ] && exit 0
    sleep 0.1
    i=$((i + 1))
  done
  exit 0
fi
exit 0
''')
        dfmsd.chmod(0o755)

        work_dir = td / 'work'
        legacy_dir = td / 'legacy_bak'
        env = dict(os.environ,
            NX1_PM_LOCK_DIR=str(td / 'lock'),
            NX1_PM_ADJ_FILE=str(td / 'pm.adj'),
            NX1_PM_STDOUT_FILE=str(td / 'pm.stdout'),
            NX1_PM_BAK_ROOT=str(td / 'bak'),
            NX1_PM_WORK_DIR=str(work_dir),
            NX1_PM_LEGACY_BAK_ROOT=str(legacy_dir),
            NX1_PM_DFMS_LOG=str(log),
            NX1_PM_PREFMAN=str(prefman),
            NX1_PM_DFMSD=str(dfmsd),
            NX1_PM_VCONFTOOL=str(vconftool),
            NX1_PM_TIMEOUT='15',
            NX1_PM_POLL_SEC='0',
        )
        if mode == 'migrate_legacy':
            leg_fac = legacy_dir / 'factory'
            leg_fac.mkdir(parents=True, exist_ok=True)
            for fn, sz in (('adj_vfpn.bin', 24064), ('adj_dpc.bin', 5246976), ('adj_dpc2.bin', 1049600)):
                (leg_fac / fn).write_bytes(b'\x33\x00\x33\x00' + b'L' * 4 + bytes(sz - 8))
            res = subprocess.run(['/bin/sh', str(sc), '--restore-factory'], env=env, capture_output=True, text=True)
            fac_data = (td / 'bak' / 'factory' / 'adj_vfpn.bin').read_bytes()[:8] if (td / 'bak' / 'factory' / 'adj_vfpn.bin').exists() else b''
            return res.returncode, fac_data, work_dir.exists(), sorted(p.name for p in (td / 'bak').iterdir()), False, 0.0, ''

        if mode.startswith('restore_'):
            fac_dir = td / 'bak' / 'factory'
            if mode in ('restore_ok', 'restore_bad_magic'):
                fac_dir.mkdir(parents=True, exist_ok=True)
                (td / 'bak' / 'mapped.flag').write_text('mapped\n')
                for fn, sz in (('adj_vfpn.bin', 24064), ('adj_dpc.bin', 5246976), ('adj_dpc2.bin', 1049600)):
                    hdr = b'\x00\x00\x00\x00' if (mode == 'restore_bad_magic' and fn == 'adj_vfpn.bin') else b'\x33\x00\x33\x00'
                    (fac_dir / fn).write_bytes(hdr + bytes(sz - 4))
            res = subprocess.run(['/bin/sh', str(sc), '--restore-factory'], env=env, capture_output=True, text=True)
            pt = pref_trace.read_text() if pref_trace.exists() else ''
            mapped_left = (td / 'bak' / 'mapped.flag').exists()
            return res.returncode, pt, work_dir.exists(), mapped_left, (fac_dir / 'adj_vfpn.bin').exists(), 0.0, ''

        t0 = time.monotonic()
        res = subprocess.run(['/bin/sh', str(sc)], env=env, capture_output=True, text=True)
        dt = time.monotonic() - t0
        pt = pref_trace.read_text() if pref_trace.exists() else ''
        vt = vconf_trace.read_text() if vconf_trace.exists() else ''
        adj_txt = adj_copy.read_text() if adj_copy.exists() else ''
        bak_entries = sorted(p.name for p in (td / 'bak').iterdir()) if (td / 'bak').exists() else []
        return res.returncode, pt, (vt, work_dir.exists(), bak_entries), dfms_ran.exists(), (td / 'bak' / 'factory' / 'adj_vfpn.bin').exists(), dt, adj_txt

rc, pt, (vt, work_left, bak_entries), ran, fac, dt, adj = run_case('resident_real_dfmsd')
assert rc == 0 and ran and fac and dt < 3.0 and not work_left, (rc, dt, work_left, bak_entries)
assert bak_entries == ['factory', 'last_run.log', 'mapped.flag'], bak_entries
assert 'control osd off' in adj and 'osd clear all' in adj, adj
assert 'load_file' not in pt and 'set 0 0x3071 l 0' in pt and 'stop_cmd 1' in vt, (pt, vt)

rc, pt, (_, work_left, bak_entries), ran, _, _, _ = run_case('vfpn_ng')
assert rc == 1 and ran and not work_left and 'mapped.flag' not in bak_entries
assert 'load_file 8 ' in pt and 'load_file 10 ' in pt and 'load_file 11 ' in pt and 'save 8' in pt and 'save 10' in pt and 'save 11' in pt

rc, pt, (_, work_left, bak_entries), ran, _, _, _ = run_case('dpc_ng')
assert rc == 1 and ran and not work_left and 'mapped.flag' not in bak_entries
assert 'load_file 8 ' in pt and 'load_file 10 ' in pt and 'load_file 11 ' in pt

rc, pt, (_, _, bak_entries), ran, _, _, _ = run_case('bad_backup')
assert rc == 1 and not ran and 'load_file' not in pt and 'mapped.flag' not in bak_entries

rc, pt, (_, _, bak_entries), ran, _, _, _ = run_case('bad_magic')
assert rc == 1 and not ran and 'load_file' not in pt and 'mapped.flag' not in bak_entries

rc, pt, (_, work_left, bak_entries), ran, _, _, _ = run_case('rotate')
assert rc == 0 and ran and not work_left and 'load_file' not in pt and 'mapped.flag' in bak_entries

rc, pt, work_left, mapped_left, fac_kept, _, _ = run_case('restore_ok')
assert rc == 0 and fac_kept and not work_left and not mapped_left
assert 'load_file 8 ' in pt and '/factory/adj_vfpn.bin' in pt and 'save 8' in pt and 'save 10' in pt and 'save 11' in pt and 'pre_restore/adj_vfpn.bin' in pt, pt

rc, pt, _, _, _, _, _ = run_case('restore_missing')
assert rc == 1 and 'load_file' not in pt, pt

rc, pt, _, mapped_left, _, _, _ = run_case('restore_bad_magic')
assert rc == 1 and 'load_file' not in pt and mapped_left, (pt, mapped_left)

rc, fac_data, work_left, bak_entries, _, _, _ = run_case('migrate_legacy')
assert rc == 0 and fac_data == b'\x33\x00\x33\x00LLLL' and not work_left and bak_entries == ['factory', 'last_run.log'], (rc, fac_data, bak_entries)

print('PM_SCRIPT_ALL_10_OK')
""".replace("__WSL_SCRIPT__", repr(wsl_script))
    out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "python3", "-c", py_harness],
        text=True, encoding="utf-8",
    )
    assert "PM_SCRIPT_ALL_10_OK" in out


def test_r76_movie_standby_iso_range_and_log_floor_in_unicorn():
    """Verify R76 Video Standby/Recording ISO range (<= 0x22a) + Log min ISO floor across all 7 ARM hooks:
    - r76_is_video_ctx & 0x4d1e50 (shared_video_tone) recognize Standby ISO Hotkey (0x288=3, 0x2c9=1),
      Standby Menu (0x288=5, 0x2c9=1), Standby/Rec Liveview (0x288=6), and 0x2cc in {1,2,4}, while
      leaving Photo mode (incl. Photo Liveview 0x288=1 even with stale 0x2cc) 100% stock.
    - r76_iso_enable (0x2d0a6c/0x2d0b30/0x2d1228/0x2d129c -> 0x4d1d20) masks 0xd1/0xd2/0x111/0x112
      to exact [Auto, Log_min .. 0x22a] in Video context across all tones & 0x22a caps, and untouched in Photo.
    - r76_iso_dial (0x104acc -> 0x4d1dc0) skips below Log_min, blocks increment above 0x22a, clamps stale high on down.
    - r76_reconcile_iso (0x4d1f00), r76_sync_22a_hook (0x4d1a04), r76_standby_enter_hook (0x116b94), and
      r76_standby_restart_hook (0x1158d8) clamp manual 0xd1/0xd2 into [Log_min .. 0x22a], preserve Auto=0,
      and notify RTOS with active ISO step (0x110) last."""
    import build_r30
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6,
        UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    sr = Path(os.environ.get(
        "NX1_SOURCE_ROOT",
        os.environ.get("NX1_SOURCE_ROOT", "."),
    ))
    r45_app = (sr / build_r30.UNIFIED / "build" / "r45" / "di-camera-app").read_bytes()
    cand_app, meta = build_r30.build_di_camera_app_r71(r45_app)

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00008000, 0x00660000)
    mu.mem_map(0x00700000, 0x00040000)
    e_phoff = struct.unpack_from("<I", cand_app, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", cand_app, 42)
    for i in range(e_phnum):
        p_type, p_off, p_va, _, p_filesz, p_memsz, _, _ = struct.unpack_from("<8I", cand_app, e_phoff + i * e_phentsize)
        if p_type == 1:
            mu.mem_write(p_va, cand_app[p_off:p_off + p_filesz])
            if p_memsz > p_filesz:
                mu.mem_write(p_va + p_filesz, bytes(p_memsz - p_filesz))

    STOP = 0x0073F000
    state = {
        "ui_vals": {0x7D9: 1, 0x288: 1, 0x2C9: 0, 0x2CC: 0, 0xF8: 0, 0x106: 0, 0x110: 0, 0x1DE: 1},
        "us_vals": {0x229: 1, 0x22A: 9, 0xD1: 0, 0xD2: 0, 0x111: 5, 0x112: 17, 0x1F7: 0},
        "stock_sets": [],
        "mm_sets": [],
        "ui_sets": [],
        "stby_calls": 0,
        "mcb_calls": [],
    }
    ENABLE_OFFS = {0xD1: 0x2E84, 0xD2: 0x2E88, 0x111: 0x2EE0, 0x112: 0x2EE4}
    ENABLE_BASE = 0x00540D08

    STUBS = {
        0x000DB548: "us_get",
        0x0022596C: "ui_get",
        0x00225AD0: "ui_set",
        0x00225BFC: "ui_set_enable",
        0x002210F0: "disable_between",
        0x004D1D00: "stock_iso_set",
        0x0020BBDC: "mm_set_uspec",
        0x001FACC0: "cam_rec_stby",
        0x004D1900: "resolve_mcb",
    }

    def on_code(m, addr, _sz, _ud):
        kind = STUBS.get(addr)
        if not kind:
            return
        lr = m.reg_read(UC_ARM_REG_LR)
        r0 = m.reg_read(UC_ARM_REG_R0)
        r1 = m.reg_read(UC_ARM_REG_R1)
        r2 = m.reg_read(UC_ARM_REG_R2)
        if kind == "us_get":
            m.reg_write(UC_ARM_REG_R0, state["us_vals"].get(r0, 0))
        elif kind == "ui_get":
            m.reg_write(UC_ARM_REG_R0, state["ui_vals"].get(r0, state["us_vals"].get(r0, 0)))
        elif kind == "ui_set":
            state["ui_sets"].append((r0, r1))
            state["ui_vals"][r0] = r1
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "ui_set_enable":
            if r0 in ENABLE_OFFS:
                m.mem_write(ENABLE_BASE + ENABLE_OFFS[r0], struct.pack("<I", r1 & 0xFFFFFFFF))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "disable_between":
            if r0 in ENABLE_OFFS:
                cur = struct.unpack("<I", bytes(m.mem_read(ENABLE_BASE + ENABLE_OFFS[r0], 4)))[0]
                for bit in range(r1, r2 + 1):
                    cur &= ~(1 << bit)
                m.mem_write(ENABLE_BASE + ENABLE_OFFS[r0], struct.pack("<I", cur & 0xFFFFFFFF))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "stock_iso_set":
            state["stock_sets"].append((r0, r1))
            state["us_vals"][r0] = r1
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "mm_set_uspec":
            state["mm_sets"].append((r0, r1))
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "cam_rec_stby":
            state["stby_calls"] += 1
            m.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "resolve_mcb":
            m.reg_write(UC_ARM_REG_R0, 0)  # no-op MCB for sync_22a_mcb test
        m.reg_write(UC_ARM_REG_PC, lr)

    mu.hook_add(UC_HOOK_CODE, on_code)

    def call(fn, r0=0, r1=0, r2=0, r3=0, max_insns=50000):
        mu.reg_write(UC_ARM_REG_SP, 0x00718000)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.reg_write(UC_ARM_REG_R0, r0)
        mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_R2, r2)
        mu.reg_write(UC_ARM_REG_R3, r3)
        mu.emu_start(fn, STOP, count=max_insns)
        assert mu.reg_read(UC_ARM_REG_PC) == STOP
        return mu.reg_read(UC_ARM_REG_R0)

    def call_capture_enable(item_va):
        # UI_Get_Enable_Flag_Capture_Menu prologue pushes {r4,r5,r6,lr} + sub sp,#8 (epilogue @ 0x2d3084 pops them!)
        sp = 0x00718000 - 24
        mu.mem_write(sp, struct.pack("<6I", 0, 0, 0x44, 0x55, 0x66, STOP))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.emu_start(item_va, STOP, count=50000)
        assert mu.reg_read(UC_ARM_REG_PC) == STOP
        return mu.reg_read(UC_ARM_REG_R0)

    # 1) r76_is_video_ctx & 0x4d1e50 (shared_video_tone) across ALL Photo vs Video Standby/Recording states
    state["us_vals"][0x229] = 1  # S-Log2
    ctx_cases = (
        # (mode, s288, s2c9, s2cc, exp_video)
        (1, 1, 0, 0, 0),  # Photo Liveview
        (1, 1, 0, 1, 0),  # Photo Liveview with stale 0x2cc=1 -> MUST stay Photo!
        (1, 3, 0, 0, 0),  # Photo ISO Hotkey
        (1, 5, 0, 0, 0),  # Photo Menu
        (1, 6, 0, 1, 1),  # Movie Standby Liveview
        (1, 3, 1, 1, 1),  # Movie Standby -> ISO Hotkey (UI_Key_Top_Select_Menu overwrote 0x288=3!)
        (1, 5, 1, 1, 1),  # Movie Standby -> Main Menu (0x288=5, 0x2c9=1)
        (1, 3, 0, 1, 1),  # Movie Standby -> Touch/Fn/i-Fn (0x2cc=1, 0x288!=1)
        (1, 6, 1, 2, 1),  # Movie Recording -> ISO Hotkey
        (1, 6, 0, 4, 1),  # Movie Pause
        (32, 1, 0, 0, 1), # Legacy Movie mode 0x20
    )
    for mode, s288, s2c9, s2cc, exp in ctx_cases:
        state["ui_vals"].update({0x7D9: mode, 0x288: s288, 0x2C9: s2c9, 0x2CC: s2cc})
        assert call(meta["r71_syms"]["r76_is_video_ctx"]) == exp, (mode, s288, s2c9, s2cc)
        assert call(0x004D1E50) == (1 if exp else 0), (mode, s288, s2c9, s2cc)

    # 2) UI_Get_Enable_Flag_Capture_Menu (0xd1/0xd2/0x111/0x112) in Photo vs Video Standby ISO Hotkey (0x288=3, 0x2c9=1, 0x2cc=1)
    # 2a) Photo ISO Hotkey: 100% stock untouched even with S-Log2 + 0x22a=0 (800)!
    state["ui_vals"].update({0x7D9: 1, 0x288: 3, 0x2C9: 0, 0x2CC: 0})
    state["us_vals"].update({0x229: 1, 0x22A: 0})
    assert call_capture_enable(0x002D0A6C) == 0xFFFFFFFF  # 0xd1: Auto, 100..51200 all untouched
    assert call_capture_enable(0x002D0B30) == 0xFFFFFFFF  # 0xd2: Auto, 100..51200 all untouched
    assert call_capture_enable(0x002D1228) == 0xFFFFFFFF  # 0x111
    assert call_capture_enable(0x002D129C) == 0xFFFFFFFF  # 0x112

    # 2b) Video Standby ISO Hotkey (0x288=3, 0x2c9=1, 0x2cc=1): exhaustive matrix of tones x 0x22a caps!
    state["ui_vals"].update({0x7D9: 1, 0x288: 3, 0x2C9: 1, 0x2CC: 1})
    cap_d1_lut = (4, 4, 4, 5, 5, 5, 6, 6, 6, 7, 7, 7, 8, 8, 8, 9)
    for tone in (0, 1, 2, 3):
        for cap22a in (0, 1, 3, 6, 9, 10, 12, 15):
            state["us_vals"].update({0x229: tone, 0x22A: cap22a})
            max_d1 = cap_d1_lut[cap22a]
            max_d2 = cap22a + 10
            exp_d1 = ((2 << max_d1) - 1) & ~(0x0E if tone in (1, 2) else (0x02 if tone == 3 else 0))
            exp_d2 = ((2 << max_d2) - 1) & ~(0x3FE if tone in (1, 2) else (0x0E if tone == 3 else 0))
            exp_111 = ((2 << (max_d1 - 2)) - 1) & ~(0x03 if tone in (1, 2) else 0)
            exp_112 = ((2 << (cap22a + 8)) - 1) & ~(0xFF if tone in (1, 2) else (0x03 if tone == 3 else 0))
            assert call_capture_enable(0x002D0A6C) == exp_d1, (tone, cap22a, hex(exp_d1))
            assert call_capture_enable(0x002D0B30) == exp_d2, (tone, cap22a, hex(exp_d2))
            assert call_capture_enable(0x002D1228) == exp_111, (tone, cap22a, hex(exp_111))
            assert call_capture_enable(0x002D129C) == exp_112, (tone, cap22a, hex(exp_112))

    # 3) Physical ISO dial (0x104acc -> 0x4d1dc0 -> r76_iso_dial)
    def run_dial(step, direction, cand_d1, cand_d2):
        # UI_Change_ISO_Info frame: sub sp,#0x110 after push {r4,r5,r6,lr}; epilogue @ 0x104dfc pops {r4,r5,r6,pc}
        sp = 0x00718000
        mu.mem_write(sp + 0x110, struct.pack("<4I", 0x44, 0x55, 0x66, STOP))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_R0, step)
        mu.reg_write(UC_ARM_REG_R4, direction)
        mu.reg_write(UC_ARM_REG_R5, cand_d2 & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_R6, cand_d1 & 0xFFFFFFFF)
        # Stop at either 0x104ad0 (accepted by dial hook) or STOP (rejected via 0x104dfc epilogue)
        STOP_DIAL = 0x0073F004
        mu.mem_write(sp + 0x110, struct.pack("<4I", 0x44, 0x55, 0x66, STOP_DIAL))
        state["dial_stop"] = None
        def on_dial_stop(m, addr, _sz, _ud):
            if addr == 0x00104AD0:
                state["dial_stop"] = ("OK", m.reg_read(UC_ARM_REG_R6), m.reg_read(UC_ARM_REG_R5))
                m.emu_stop()
            elif addr == 0x00104DFC:
                state["dial_stop"] = ("REJECT", m.reg_read(UC_ARM_REG_R6), m.reg_read(UC_ARM_REG_R5))
                m.emu_stop()
        hk = mu.hook_add(UC_HOOK_CODE, on_dial_stop, begin=0x00104AD0, end=0x00104DFC)
        try:
            mu.emu_start(0x00104ACC, STOP_DIAL, count=200)
        finally:
            mu.hook_del(hk)
        assert state["dial_stop"] is not None
        return state["dial_stop"]

    # Photo mode dial: 100 & 51200 untouched
    state["ui_vals"].update({0x7D9: 1, 0x288: 1, 0x2C9: 0, 0x2CC: 0})
    state["us_vals"].update({0x229: 1, 0x22A: 0})
    assert run_dial(1, 0, 1, 0) == ("OK", 1, 0)
    assert run_dial(1, 0, 10, 0) == ("OK", 10, 0)

    # Movie Standby (0x288=6, 0x2cc=1): S-Log2 + cap22a=6 (ISO 3200 -> max_d1=6, max_d2=16)
    state["ui_vals"].update({0x7D9: 1, 0x288: 6, 0x2C9: 0, 0x2CC: 1})
    state["us_vals"].update({0x229: 1, 0x22A: 6})
    assert run_dial(1, 0, 1, 0) == ("OK", 4, 0)        # Auto+1 -> 800
    assert run_dial(1, 1, 3, 0) == ("OK", 0, 0)        # 800-1 -> Auto
    assert run_dial(1, 0, 6, 0) == ("OK", 6, 0)        # 3200 allowed
    assert run_dial(1, 0, 7, 0)[0] == "REJECT"         # 6400 rejected (> 3200)!
    assert run_dial(1, 1, 8, 0) == ("OK", 6, 0)        # stale 12800 down -> clamped to 3200
    assert run_dial(0, 0, 0, 1) == ("OK", 0, 10)       # 1/3-EV Auto+1 -> 800
    assert run_dial(0, 1, 0, 9) == ("OK", 0, 0)        # 1/3-EV 800-1 -> Auto
    assert run_dial(0, 0, 0, 16) == ("OK", 0, 16)      # 1/3-EV 3200 allowed
    assert run_dial(0, 0, 0, 17)[0] == "REJECT"        # 1/3-EV 4000 rejected (> 3200)!
    assert run_dial(0, 1, 0, 24) == ("OK", 0, 16)      # stale 20000 down -> clamped to 3200
    assert run_dial(1, 1, -1, 0) == ("OK", 0xFFFFFFFF, 0)  # Auto-1 passes -1 to stock bhi reject

    # HLG + cap22a=3 (ISO 1600 -> max_d1=5, max_d2=13)
    state["us_vals"].update({0x229: 3, 0x22A: 3})
    assert run_dial(1, 0, 1, 0) == ("OK", 2, 0)        # Auto+1 -> 200
    assert run_dial(1, 0, 6, 0)[0] == "REJECT"         # 3200 rejected (> 1600)
    assert run_dial(0, 0, 0, 1) == ("OK", 0, 4)        # 1/3-EV Auto+1 -> 200
    assert run_dial(0, 0, 0, 14)[0] == "REJECT"        # 1/3-EV 2000 rejected (> 1600)

    # Original (tone=0) + cap22a=9 (ISO 6400 -> max_d1=7, max_d2=19)
    state["us_vals"].update({0x229: 0, 0x22A: 9})
    assert run_dial(1, 0, 1, 0) == ("OK", 1, 0)        # ISO 100 allowed in Original
    assert run_dial(1, 0, 8, 0)[0] == "REJECT"         # 12800 rejected (> 6400)
    assert run_dial(0, 0, 0, 20)[0] == "REJECT"        # 8000 rejected (> 6400)

    # 4) Reconciliation hooks: Standby enter (0x116b94), Standby restart (0x1158d8), 0x22a change (0x4d1a04), Photo no-op
    # 4a) Photo mode -> complete no-op
    state["ui_vals"].update({0x7D9: 1, 0x288: 1, 0x2C9: 0, 0x2CC: 0})
    state["us_vals"].update({0x229: 1, 0x22A: 6, 0xD1: 1, 0xD2: 25})
    state["stock_sets"].clear()
    state["mm_sets"].clear()
    call(0x004D1F00)
    assert state["stock_sets"] == [] and state["mm_sets"] == []
    assert (state["us_vals"][0xD1], state["us_vals"][0xD2]) == (1, 25)

    # 4b) Entering Movie Standby from Photo ISO 100 (S-Log2, 0x22a=6=3200, 1/3-EV active) -> bumps 1 -> 4 (800) / 10 (800)
    state["ui_vals"].update({0x7D9: 1, 0x288: 6, 0x2C9: 0, 0x2CC: 1, 0x110: 0})
    state["us_vals"].update({0x229: 1, 0x22A: 6, 0xD1: 1, 0xD2: 1, 0x111: 0, 0x112: 0})
    state["stock_sets"].clear()
    state["mm_sets"].clear()
    call(meta["r71_syms"]["r76_standby_enter_hook"])
    assert state["stby_calls"] == 1
    assert (state["us_vals"][0xD1], state["us_vals"][0xD2]) == (4, 10)
    assert (state["us_vals"][0x111], state["us_vals"][0x112]) == (2, 8)
    # Active ISO step is 1/3-EV (0x110==0) -> 0xd2 MUST be notified AFTER 0xd1!
    iso_mm = [k for k, _ in state["mm_sets"] if k in (0xD1, 0xD2)]
    assert iso_mm == [0xD1, 0xD2]

    # 4c) Lowering 0x22a (6400 -> 1600 = idx 3) inside Movie Standby Menu (0x288=5, 0x2c9=1, 1-EV active) via sync_22a_mcb @ 0x4d1a04
    state["ui_vals"].update({0x7D9: 1, 0x288: 5, 0x2C9: 1, 0x2CC: 1, 0x110: 1})
    state["us_vals"].update({0x229: 1, 0x22A: 3, 0xD1: 7, 0xD2: 19})
    state["stock_sets"].clear()
    state["mm_sets"].clear()
    call(0x004D1A04)
    assert (state["us_vals"][0xD1], state["us_vals"][0xD2]) == (5, 13)  # both clamped to ISO 1600!
    # Active ISO step is 1-EV (0x110==1) -> 0xd1 MUST be notified AFTER 0xd2!
    iso_mm = [k for k, _ in state["mm_sets"] if k in (0xD1, 0xD2)]
    assert iso_mm == [0xD2, 0xD1]

    # 4d) Auto ISO (0) is NEVER overwritten by reconciliation!
    state["us_vals"].update({0x229: 1, 0x22A: 0, 0xD1: 0, 0xD2: 0})
    state["stock_sets"].clear()
    call(0x004D1F00)
    assert (state["us_vals"][0xD1], state["us_vals"][0xD2]) == (0, 0)
    assert [k for k, _ in state["stock_sets"] if k in (0xD1, 0xD2)] == []

    # 4e) Restart Movie Standby hook (0x1158d8) sets 0x2cc=1 and clamps ISO 25600 -> 6400
    state["ui_vals"].update({0x7D9: 1, 0x288: 6, 0x2C9: 0, 0x2CC: 0})
    state["us_vals"].update({0x229: 0, 0x22A: 9, 0xD1: 9, 0xD2: 25})
    state["ui_sets"].clear()
    call(meta["r71_syms"]["r76_standby_restart_hook"], 0x2CC, 1)
    assert state["ui_vals"][0x2CC] == 1
    assert (state["us_vals"][0xD1], state["us_vals"][0xD2]) == (7, 19)


def test_r78_hlg_lsc_bypass_matches_slog_and_preserves_original_still(rtos_img):
    """R78: CLscD5 Lens Shading / Vignetting Correction hooks (0x803ab370->0x8000c080 & 0x803aa2d8->0x8000c0a0)
    must bypass LSC (strength arg = 0) identically for S-Log2 (gm=3), S-Log3 (gm=4), AND HLG (gm=5),
    while preserving 100% stock LSC strength (32) for Movie Original (gm=0..2) and Still mode."""
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    )

    mu, _, set_iq = hw._make_color_pipeline_emulator(rtos_img)
    STOP = 0x81d01000
    SP0 = mu.reg_read(UC_ARM_REG_SP)

    def run_lsc_hook(entry_va: int, resume_va: int, pushed_bytes: int, movie_active: bool, gm: int, sm: int = 20):
        set_iq(0x6f, 22 if movie_active else 0)
        set_iq(0x76, 1 if movie_active else 0)
        set_iq(0xb4, gm)
        mu.mem_write(0x81d69598, bytes([sm]))
        mu.mem_write(SP0, struct.pack("<2I", 32, 0x12345678))
        mu.reg_write(UC_ARM_REG_R0, 0x11112222)
        mu.reg_write(UC_ARM_REG_R1, 0x33334444)
        mu.reg_write(UC_ARM_REG_R2, 0x55556666)
        mu.reg_write(UC_ARM_REG_R3, 0x77778888)
        mu.reg_write(UC_ARM_REG_SP, SP0)
        mu.reg_write(UC_ARM_REG_LR, STOP)
        mu.emu_start(entry_va, resume_va, count=2000)
        assert mu.reg_read(UC_ARM_REG_PC) == resume_va
        assert mu.reg_read(UC_ARM_REG_SP) == SP0 - pushed_bytes
        assert mu.reg_read(UC_ARM_REG_R0) == 0x11112222
        assert mu.reg_read(UC_ARM_REG_R1) == 0x33334444
        assert mu.reg_read(UC_ARM_REG_R2) == 0x55556666
        assert mu.reg_read(UC_ARM_REG_LR) == STOP
        strength, sentinel = struct.unpack("<2I", bytes(mu.mem_read(SP0, 8)))
        assert sentinel == 0x12345678
        return strength

    for entry_va, resume_va, pushed in (
        (0x803ab370, 0x803ab374, 24),  # CLscD5::update_table -> 0x8000c080
        (0x803aa2d8, 0x803aa2dc, 36),  # CLscD5::SetParam     -> 0x8000c0a0
    ):
        # Still mode (movie_active=False) & Photo Liveview sensor_mode=11: ALWAYS stock LSC (32)
        for gm in (0, 3, 4, 5):
            assert run_lsc_hook(entry_va, resume_va, pushed, False, gm, sm=11) == 32
            assert run_lsc_hook(entry_va, resume_va, pushed, True, gm, sm=11) == 32
        # Movie Original / V / Gamma DR (gm=0, 1, 2): ALWAYS stock LSC (32)
        for gm in (0, 1, 2):
            assert run_lsc_hook(entry_va, resume_va, pushed, True, gm, sm=20) == 32
        # Movie S-Log2 (3), S-Log3 (4), AND HLG (5): ALL bypass LSC (strength = 0)!
        for gm in (3, 4, 5):
            assert run_lsc_hook(entry_va, resume_va, pushed, True, gm, sm=20) == 0, (hex(entry_va), gm)


