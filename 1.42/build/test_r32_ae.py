"""R45: Smooth Log Movie P AE (+0.375 EV iris hyst, stock f/8.0 cap, Log Anti-Flicker bypass, +/-0.25 EV iris slew limit).

Original P/A/S/M and Still mode remain 100% stock across all hooks (including both Anti-Flicker quantizers).
Log (S-Log2/S-Log3/HLG) Movie S/M and locked-iris PASM remain exact Original shifted by ISO floor.
Movie Log bypasses Anti-Flicker shutter quantizers (0x802df878, 0x802dfcb8) via 0x8000ddec so shutter glides
smoothly at ISO floor (e.g. ISO 800) past Movie P's stock f/8.0 ceiling without 1/50<->1/100 ping-pong.
Log Movie P widens iris-open hysteresis to +0.375 EV and limits single-update iris movement to +/-0.25 EV
(cold start uncapped).
"""
import os
import struct
import sys
from pathlib import Path

import pytest
from unicorn import UC_PROT_ALL
from unicorn.arm_const import UC_ARM_REG_R3

SOURCE_ROOT = Path(os.environ["NX1_SOURCE_ROOT"])
BUILD = Path(os.environ.get(
    "NX1_R30_BUILD_DIR",
    str(SOURCE_ROOT / "nx1-unified-r6-142-20261119" / "build" / "r51"),
))
STOCK_RTOS = SOURCE_ROOT / "native-af-diagnostic-142-20261114" / "inputs" / "stock-rtos-4f0ac875.bin"

sys.path.insert(0, str(SOURCE_ROOT / "nx1-slog-signaling-and-curve-142-20261119"))
import test_slog_signaling_and_curve as hw  # noqa: E402

OWNER, PARAMSET, OUT = 0x82D00000, 0x82D80000, 0x82DC0000
LENS_STOPS_Q4 = (0x3a, 0x40, 0x45, 0x4b, 0x50, 0x55, 0x5b, 0x60, 0x65,
                 0x6b, 0x70, 0x75, 0x7b, 0x80, 0x85, 0x8b, 0x90)
LENS_F20_Q4 = (0x21, 0x25, 0x2b, 0x30, 0x35, 0x3b, 0x40, 0x45, 0x4b, 0x50, 0x55,
               0x5b, 0x60, 0x65, 0x6b, 0x70, 0x75, 0x7b, 0x80, 0x85, 0x8b, 0x90)
LENS_1650S_Q4 = tuple(range(0x30, 0x91, 2))
ISO_CAP_Q4 = 0xb0
AE_MODES = {15: "P", 16: "A", 17: "S", 18: "M"}
LOG_FLOOR_SHIFT_Q4 = {3: 48, 4: 48, 5: 16}   # S-Log2, S-Log3: ISO 800; HLG: ISO 200
LOG_FLOOR_Q4 = {3: 0x80, 4: 0x80, 5: 0x60}


def _ret_ptr_stub(ptr: int) -> bytes:
    return struct.pack(
        "<III",
        0xe3000000 | ((ptr & 0xf000) << 4) | (ptr & 0xfff),
        0xe3400000 | (((ptr >> 16) & 0xf000) << 4) | ((ptr >> 16) & 0xfff),
        0xe12fff1e,
    )


class AeVm:
    def __init__(self, image: bytes):
        self.mu, self.call, self.set_iq = hw._make_color_pipeline_emulator(image)
        self.set_iq(0x6f, 22)
        self.set_iq(0x76, 1)
        self.mu.mem_protect(0x80000000, 0x01000000, UC_PROT_ALL)
        self.mu.mem_write(0x802d171c, _ret_ptr_stub(PARAMSET))  # paramset singleton -> fixture
        pset = bytearray(0x400)
        for bank in range(5):
            struct.pack_into("<3H", pset, 0x204 + 32 * bank, 0x60, 0x1b, 0x50)
        self.mu.mem_write(PARAMSET, bytes(pset))

    @staticmethod
    def _owner(ae, five):
        p = bytearray(0x1100)

        def put(off, v):
            struct.pack_into("<H", p, off, v & 0xffff)

        put(0x04, 0x80); put(0x0c, 0x80); put(0x10, 0x50)
        put(0x1e, ISO_CAP_Q4); put(0x20, ISO_CAP_Q4); put(0x24, 0xe0)
        for off in (0x26, 0x28, 0x2a, 0x2c, 0x48):
            put(off, 0x50)
        put(0x36, ae)
        put(0x40, 0x38); put(0x42, 0x60); put(0x44, 0)
        put(0x4c, ISO_CAP_Q4); put(0x50, 0); put(0x52, 0x3a)
        put(0x5c, five)
        put(0xf60, len(LENS_STOPS_Q4))
        for i, s in enumerate(LENS_STOPS_Q4):
            put(0xe60 + 2 * i, s)
        return bytes(p)

    def program(self, gamma, ae, bv, five=0, locked_iris=False):
        """Return (Tv, Av, Sv). Auto iris uses Q4 APEX; locked iris uses Q8."""
        self.set_iq(0xb4, gamma)
        self.mu.mem_write(OWNER, self._owner(ae, five))
        out = [0] * 16
        out[1] = 0x3a0 if locked_iris else 0x3a
        self.mu.mem_write(OUT, struct.pack("<16H", *out))
        fn = 0x802dedb0 if locked_iris else 0x802df068
        self.call(fn, OWNER, bv & 0xffffffff, OUT)
        return struct.unpack("<3h", bytes(self.mu.mem_read(OUT, 6)))

    def quantize_af(self, gamma, af_mode, raw_tv, old_sv=0x800, max_sv=0xb00, is_q4=0,
                    app_mode=22, rec_state=1):
        """Call anti-flicker Tv quantizer 0x802dfcb8 directly and return (tv, sv)."""
        self.set_iq(0x6f, app_mode)
        self.set_iq(0x76, rec_state)
        self.set_iq(0xb4, gamma)
        self.mu.mem_write(OWNER + 0x30, struct.pack("<H", af_mode))
        self.mu.mem_write(OUT, struct.pack("<HHH", raw_tv & 0xffff, 0, old_sv & 0xffff))
        self.mu.reg_write(UC_ARM_REG_R3, is_q4)
        self.call(0x802dfcb8, OWNER, OUT, max_sv)
        tv, _, sv = struct.unpack("<hhh", bytes(self.mu.mem_read(OUT, 6)))
        return tv, sv

    def quantize_af2(self, gamma, af_mode, raw_tv_q8, sv_q8=0x800,
                     min_tv_q4=0x50, min_sv_q4=0x50, app_mode=22, rec_state=1):
        """Call secondary floor anti-flicker quantizer 0x802df818 and return (tv_q8, sv_q8)."""
        self.set_iq(0x6f, app_mode)
        self.set_iq(0x76, rec_state)
        self.set_iq(0xb4, gamma)
        p = bytearray(self._owner(15, 0))
        struct.pack_into("<H", p, 0x0e, min_tv_q4)
        struct.pack_into("<H", p, 0x26, min_sv_q4)
        struct.pack_into("<H", p, 0x30, af_mode)
        self.mu.mem_write(OWNER, bytes(p))
        out = bytearray(32)
        struct.pack_into("<HHH", out, 0, raw_tv_q8 & 0xffff, 0, sv_q8 & 0xffff)
        self.mu.mem_write(OUT, bytes(out))
        self.call(0x802df818, OWNER, OUT)
        tv, _, sv = struct.unpack("<hhh", bytes(self.mu.mem_read(OUT, 6)))
        return tv, sv


@pytest.fixture(scope="module")
def rtos_img():
    return (BUILD / "unified-rtos.bin").read_bytes()


@pytest.fixture(scope="module")
def vm(rtos_img):
    return AeVm(rtos_img)


def _shift_mismatches(vm, gamma, ae, five, locked_iris):
    scale = 16 if locked_iris else 1
    shift = LOG_FLOOR_SHIFT_Q4[gamma] * scale
    # The 5-point line has a knee 1 EV below the (unshifted) ISO cap; compare below it.
    sv_limit = (ISO_CAP_Q4 - (16 if five else 0)) * scale
    bad, total = [], 0
    for bv_q4 in range(-0x20, 0x101, 4):
        bv = bv_q4 * scale
        o = vm.program(0, ae, bv + shift, five, locked_iris)
        if o[2] + shift > sv_limit:
            continue
        total += 1
        got = vm.program(gamma, ae, bv, five, locked_iris)
        want = (o[0], o[1], o[2] + shift)
        if got != want:
            bad.append((bv, want, got))
    return bad, total


def _run_movie_p_step(vm, gamma, bv, cur_av, stops, af_mode=1, min_tv=0x50, five=0, manual_sv=0):
    pset = bytearray(0x400)
    struct.pack_into("<HHH", pset, 0x204 + 32, min_tv, cur_av, LOG_FLOOR_Q4.get(gamma, 0x50))
    struct.pack_into("<H", pset, 0x204 + 32 + 0x0e, stops[0])
    vm.mu.mem_write(PARAMSET, bytes(pset))
    p = bytearray(vm._owner(15, five))
    struct.pack_into("<H", p, 0x10, min_tv)
    struct.pack_into("<H", p, 0x30, af_mode)
    struct.pack_into("<H", p, 0x44, manual_sv)
    struct.pack_into("<H", p, 0x52, stops[0])
    struct.pack_into("<H", p, 0xf60, len(stops))
    for i, s in enumerate(stops):
        struct.pack_into("<H", p, 0xe60 + 2 * i, s)
    vm.set_iq(0xb4, gamma)
    vm.mu.mem_write(OWNER, bytes(p))
    vm.mu.mem_write(OUT, struct.pack("<16H", 0, cur_av, *([0] * 14)))
    vm.call(0x802df068, OWNER, bv & 0xffffffff, OUT)
    return struct.unpack("<3h", bytes(vm.mu.mem_read(OUT, 6)))


def test_r45_ae_sites(rtos_img):
    """R45 restores stock f/8.0 ceiling and installs Anti-Flicker bypass + Movie P smooth AE hooks."""
    af_disp = ((0x8000e7b8 - (0x802dfcb8 + 8)) >> 2) & 0x00ffffff
    assert rtos_img[0x2dfcb8:0x2dfcbc] == struct.pack("<I", 0xea000000 | af_disp)
    af2_disp = ((0x8000e710 - (0x802df878 + 8)) >> 2) & 0x00ffffff
    assert rtos_img[0x2df878:0x2df87c] == struct.pack("<I", 0xea000000 | af2_disp)
    assert rtos_img[0x2e4df4:0x2e4df8] == bytes.fromhex("061ca0e3")  # stock f/8.0 ceiling
    hyst_disp = ((0x8000e77c - (0x802e4dd0 + 8)) >> 2) & 0x00ffffff
    assert rtos_img[0x2e4dd0:0x2e4dd4] == struct.pack("<I", 0xea000000 | hyst_disp)
    slew_disp = ((0x8000e4c8 - (0x802e50c8 + 8)) >> 2) & 0x00ffffff
    assert rtos_img[0x2e50c8:0x2e50cc] == struct.pack("<I", 0xea000000 | slew_disp)
    assert rtos_img[0x2e504c:0x2e5050] == bytes.fromhex("bda5f4eb")
    assert rtos_img[0x2e5068:0x2e506c] == bytes.fromhex("b6a5f4eb")


@pytest.mark.parametrize("five", (0, 1))
@pytest.mark.parametrize("ae", (17, 18))
@pytest.mark.parametrize("gamma", sorted(LOG_FLOOR_SHIFT_Q4))
def test_log_auto_iris_asm_equals_original_shifted_by_iso_floor(vm, gamma, ae, five):
    bad, total = _shift_mismatches(vm, gamma, ae, five, locked_iris=False)
    assert total >= 30
    assert not bad, f"{AE_MODES[ae]} gamma={gamma} five={five}: {len(bad)}/{total} differ, e.g. {bad[:3]}"


@pytest.mark.parametrize("af_mode", (1, 2))
@pytest.mark.parametrize("gamma", sorted(LOG_FLOOR_SHIFT_Q4))
def test_r45_log_movie_a_continuous_tv_no_af_jump(vm, gamma, af_mode):
    """Movie A in Log holds ISO floor without Anti-Flicker 1/50<->1/100 shutter-plus-ISO jumps."""
    fl = LOG_FLOOR_Q4[gamma]
    p = bytearray(vm._owner(16, 0))
    struct.pack_into("<H", p, 0x30, af_mode)
    bvs = range(126, 166) if gamma == 5 else range(96, 136)
    rows = []
    for bv in bvs:
        vm.set_iq(0x6f, 22)
        vm.set_iq(0x76, 1)
        vm.set_iq(0xb4, gamma)
        vm.mu.mem_write(OWNER, bytes(p))
        vm.mu.mem_write(OUT, struct.pack("<16H", 0, 0x3a, *([0] * 14)))
        vm.call(0x802df068, OWNER, bv & 0xffffffff, OUT)
        tv, av, sv = struct.unpack("<3h", bytes(vm.mu.mem_read(OUT, 6)))
        rows.append((bv, tv, av, sv))
    assert all(r[2] == 0x3a and r[3] == fl for r in rows), rows
    assert all(r[1] + r[2] - r[3] == r[0] - 0x50 for r in rows), rows
    tvs = [r[1] for r in rows]
    assert all(tvs[i + 1] - tvs[i] == 1 for i in range(len(tvs) - 1)), tvs


@pytest.mark.parametrize("five", (0, 1))
@pytest.mark.parametrize("ae", sorted(AE_MODES))
@pytest.mark.parametrize("gamma", (3, 4))
def test_log_locked_iris_pasm_equals_original_shifted_by_iso_floor(vm, gamma, ae, five):
    bad, total = _shift_mismatches(vm, gamma, ae, five, locked_iris=True)
    assert total >= 40
    assert not bad, f"{AE_MODES[ae]} gamma={gamma} five={five}: {len(bad)}/{total} differ, e.g. {bad[:3]}"


@pytest.mark.parametrize("gamma", (3, 4, 5))
def test_log_p_at_iso_floor_stops_down_before_raising_shutter(vm, gamma):
    """R62 ISO-first Movie P: keeps ISO strictly at floor during brightening, stops down cleanly to f/8."""
    fl = LOG_FLOOR_Q4[gamma]
    cur_av = 0x3a
    rows = []
    bvs = range(116, 157, 2) if gamma == 5 else range(80, 125, 2)
    for bv in bvs:
        tv, av, sv = _run_movie_p_step(vm, gamma, bv, cur_av, LENS_STOPS_Q4, af_mode=1, min_tv=0x50)
        cur_av = av
        rows.append((bv, tv, av, sv))
    mid = [r for r in rows if 0x3a < r[2] < 0x60]
    # R62 FLOOR Av: ISO stays pinned strictly at floor (never bumped above ISO 800 while closing iris!),
    # and Tv only absorbs <= 5 Q4 sub-stop lens quantization between discrete stops.
    assert mid and all(sv == fl and 80 <= tv <= 85 for _, tv, _, sv in mid), mid
    avs = [av for _, _, av, _ in rows]
    assert avs == sorted(avs) and avs[0] == 0x3a and avs[-1] >= 0x5b, rows


def test_original_program_identical_to_stock():
    stock_vm = AeVm(STOCK_RTOS.read_bytes())
    new_vm = AeVm((BUILD / "unified-rtos.bin").read_bytes())
    for ae in AE_MODES:
        for five in (0, 1):
            for af_mode in (0, 1, 2):
                for bv in range(-0x20, 0x101, 4):
                    p_s = bytearray(stock_vm._owner(ae, five))
                    struct.pack_into("<H", p_s, 0x30, af_mode)
                    for vm_i in (stock_vm, new_vm):
                        vm_i.set_iq(0xb4, 0)
                        vm_i.mu.mem_write(0x813c9044, b"\x00" * 4)
                        vm_i.mu.mem_write(OWNER, bytes(p_s))
                        vm_i.mu.mem_write(OUT, struct.pack("<16H", 0, 0x3a, *([0] * 14)))
                    stock_vm.call(0x802df068, OWNER, bv & 0xffffffff, OUT)
                    new_vm.call(0x802df068, OWNER, bv & 0xffffffff, OUT)
                    assert bytes(new_vm.mu.mem_read(OUT, 6)) == bytes(stock_vm.mu.mem_read(OUT, 6))
                if af_mode == 0:
                    assert (new_vm.program(0, ae, bv * 16, five, locked_iris=True)
                            == stock_vm.program(0, ae, bv * 16, five, locked_iris=True))


@pytest.mark.parametrize("stops", (LENS_F20_Q4, LENS_STOPS_Q4, LENS_1650S_Q4))
@pytest.mark.parametrize("min_tv", (0x50, 0x4a))
@pytest.mark.parametrize("gamma", sorted(LOG_FLOOR_SHIFT_Q4))
def test_r45_log_movie_p_full_range_hyst_and_deadband(vm, gamma, min_tv, stops):
    """R62 ISO-first Movie P: strictly holds ISO floor during brightening (never bumps ISO to stop down early),
    opens iris promptly on darkening (never stuck at ISO 1000 / f2.2!), and keeps >= 4 Q4 anti-hunting deadband."""
    fl = LOG_FLOOR_Q4[gamma]
    max_av = 0x60
    bv_lo = 80 if gamma == 5 else 48
    bv_hi = 172

    # 1) Brightening sweep (step=1 Q4 = 1/16 EV): strictly at ISO floor during ALL stop-down and shutter glide!
    up = []
    cur_av = stops[0]
    for bv in range(bv_lo, bv_hi + 1):
        tv, av, sv = _run_movie_p_step(vm, gamma, bv, cur_av, stops, af_mode=1, min_tv=min_tv)
        cur_av = av
        up.append((bv, tv, av, sv))
    first_sd = next(i for i, r in enumerate(up) if r[2] > stops[0])
    assert up[first_sd - 1][3] == fl, f"Did not reach ISO floor {fl} before stopping down: {up[first_sd - 1]}"
    assert up[-1][2] == max_av, f"Did not reach stock max_av={max_av:#x} at bv={bv_hi}: {up[-1]}"
    max_step = max(stops[i + 1] - stops[i] for i in range(len(stops) - 1) if stops[i + 1] <= max_av)
    up_mid = [r for r in up if stops[0] < r[2] < max_av]
    assert up_mid and all(r[3] == fl for r in up_mid), f"ISO rose above floor {fl} during stop-down: {up_mid[:6]}"
    assert all(min_tv <= r[1] < min_tv + max_step for r in up_mid), f"Shutter exceeded sub-stop gap: {up_mid[:6]}"
    up_hi = [r for r in up if r[2] == max_av]
    assert len(up_hi) >= 12
    assert all(r[3] == fl and r[1] + r[2] - r[3] == r[0] - 0x50 for r in up_hi), up_hi[:8]
    hi_tvs = [r[1] for r in up_hi]
    assert all(hi_tvs[i + 1] - hi_tvs[i] == 1 for i in range(len(hi_tvs) - 1)), hi_tvs[:8]

    # 2) Darkening sweep (max_av -> wide open): +0.25 EV (+4 Q4) hyst + FLOOR Av opens iris before ISO 1000!
    dn = []
    cur_av = max_av
    for bv in range(bv_hi, bv_lo - 1, -1):
        tv, av, sv = _run_movie_p_step(vm, gamma, bv, cur_av, stops, af_mode=1, min_tv=min_tv)
        cur_av = av
        dn.append((bv, tv, av, sv))
    dn_mid = [r for r in dn if stops[0] < r[2] < max_av]
    # Max ISO excess while iris is NOT wide open is <= 4 Q4 (~ISO 950, down from R45's 11 Q4 / ISO 1280!)
    assert max(r[3] - fl for r in dn_mid) <= 4, [(r, r[3] - fl) for r in dn_mid if r[3] - fl > 4][:6]

    # 3) Anti-hunting deadband >= 5 Q4 (0.3125 EV) at every stop boundary + zero reversals under +/-2 Q4 Bv jitter
    for k in range(len(stops) - 1):
        if stops[k + 1] > max_av:
            break
        bv_up = next(b for b in range(bv_lo, bv_hi + 1)
                     if _run_movie_p_step(vm, gamma, b, stops[k], stops, af_mode=1, min_tv=min_tv)[1] > stops[k])
        bv_dn = next(b for b in range(bv_hi, bv_lo - 1, -1)
                     if _run_movie_p_step(vm, gamma, b, stops[k + 1], stops, af_mode=1, min_tv=min_tv)[1] < stops[k + 1])
        assert bv_up - bv_dn >= 5, f"Deadband < 5 Q4 at stop {stops[k]}->{stops[k + 1]}: {bv_up} - {bv_dn}"

    cur_av = stops[1]
    avs_jit = []
    base_bv = next(r[0] for r in up if r[2] >= stops[1])
    for step in range(20):
        bv = base_bv + (2 if step % 2 else -2)
        _, av, _ = _run_movie_p_step(vm, gamma, bv, cur_av, stops, af_mode=1, min_tv=min_tv)
        cur_av = av
        avs_jit.append(av)
    assert avs_jit == sorted(avs_jit) and len(set(avs_jit[1:])) == 1, f"Iris hunted under +/-2 Q4 Bv jitter: {avs_jit}"
    if stops is not LENS_1650S_Q4:
        assert len(set(avs_jit)) == 1, f"Iris moved under +/-2 Q4 Bv jitter on 1/3-stop lens: {avs_jit}"


@pytest.mark.parametrize("stops", (LENS_F20_Q4, LENS_STOPS_Q4, LENS_1650S_Q4))
def test_r45_log_movie_p_iris_slew_limit_and_cold_start(vm, stops):
    """Single Movie P update moves iris by <= ~0.25 EV (~4..6 Q4), converges to f/8.0, and cold start snaps."""
    gamma = 4
    bv_lo, bv_hi = 48, 140
    # Cold start (cur_av=0 < stops[0]) snaps directly to stock f/8.0 cap (0x60)
    _, cold_av, _ = _run_movie_p_step(vm, gamma, bv_hi, 0, stops, af_mode=1, min_tv=0x50)
    assert cold_av == 0x60

    # Steady-state target at bv_lo and bv_hi (cold start from 0)
    _, lo_target, _ = _run_movie_p_step(vm, gamma, bv_lo, 0, stops, af_mode=1, min_tv=0x50)
    _, hi_target, _ = _run_movie_p_step(vm, gamma, bv_hi, 0, stops, af_mode=1, min_tv=0x50)
    assert hi_target == 0x60 and hi_target - lo_target >= 38  # f/2.0..f/3.5 -> f/8.0 (38..63 Q4)

    max_step_q4 = 4 if stops is LENS_1650S_Q4 else 6
    # Sudden +2.5 EV brightening jump: slew-limited step-by-step closing
    cur_av = lo_target
    close_seq = []
    for _ in range(30):
        _, nxt, _ = _run_movie_p_step(vm, gamma, bv_hi, cur_av, stops, af_mode=1, min_tv=0x50)
        assert 0 <= nxt - cur_av <= max_step_q4, f"Close step too large: {cur_av} -> {nxt} in {stops}"
        close_seq.append(nxt)
        cur_av = nxt
        if cur_av == hi_target:
            break
    assert cur_av == hi_target, f"Failed to converge closing: {close_seq} -> want {hi_target}"

    # Sudden -2.5 EV darkening jump: slew-limited step-by-step opening
    cur_av = hi_target
    open_seq = []
    for _ in range(30):
        _, nxt, _ = _run_movie_p_step(vm, gamma, bv_lo, cur_av, stops, af_mode=1, min_tv=0x50)
        assert 0 <= cur_av - nxt <= max_step_q4, f"Open step too large: {cur_av} -> {nxt} in {stops}"
        open_seq.append(nxt)
        cur_av = nxt
        if cur_av == lo_target:
            break
    assert cur_av == lo_target, f"Failed to converge opening: {open_seq} -> want {lo_target}"


@pytest.mark.parametrize("five", (0, 1))
@pytest.mark.parametrize("gamma", sorted(LOG_FLOOR_SHIFT_Q4))
def test_r44_movie_p_manual_iso_and_five_point_safe(vm, gamma, five):
    """Manual ISO & 5-point program line in Movie P remain monotonic, floor-bounded, and crash-free."""
    fl = LOG_FLOOR_Q4[gamma]
    for manual_sv in (0, fl):
        cur_av = LENS_F20_Q4[0]
        rows = []
        for bv in range(24, 161, 8):
            tv, av, sv = _run_movie_p_step(vm, gamma, bv, cur_av, LENS_F20_Q4, af_mode=1, five=five, manual_sv=manual_sv)
            cur_av = av
            rows.append((tv, av, sv))
            assert sv >= fl and sv <= ISO_CAP_Q4
        # Total exposure Ev = Tv + Av - Sv must be monotonically non-decreasing with Bv
        evs = [t + a - s for t, a, s in rows]
        assert evs == sorted(evs), rows


def test_r45_af_bypass_in_log_and_stock_in_original_and_still():
    """R45: Movie Log bypasses both Anti-Flicker quantizers (0x802dfcb8 & 0x802df818); Original & Still are stock."""
    stock_vm = AeVm(STOCK_RTOS.read_bytes())
    new_vm = AeVm((BUILD / "unified-rtos.bin").read_bytes())

    # 1) Original movie (gm=0) & Still mode (app=2, rec=0, any gm) remain 100% bit-identical to stock
    for gamma, app, rec in ((0, 22, 1), (0, 2, 0), (3, 2, 0), (4, 2, 0), (5, 2, 0)):
        for af_mode in (0, 1, 2, 5):
            for is_q4 in (0, 1):
                raw_range = range(64, 128, 4) if is_q4 else range(1024, 1920, 48)
                for raw_tv in raw_range:
                    got = new_vm.quantize_af(gamma, af_mode, raw_tv, old_sv=0x80 if is_q4 else 2048,
                                             max_sv=0xb0 if is_q4 else 0xb00, is_q4=is_q4,
                                             app_mode=app, rec_state=rec)
                    want = stock_vm.quantize_af(0, af_mode, raw_tv, old_sv=0x80 if is_q4 else 2048,
                                                max_sv=0xb0 if is_q4 else 0xb00, is_q4=is_q4,
                                                app_mode=app, rec_state=rec)
                    assert got == want, f"gm={gamma} app={app} af={af_mode} q4={is_q4} tv={raw_tv}: {got} != {want}"
            for raw_tv_q8 in range(1100, 1800, 40):
                got2 = new_vm.quantize_af2(gamma, af_mode, raw_tv_q8, app_mode=app, rec_state=rec)
                want2 = stock_vm.quantize_af2(0, af_mode, raw_tv_q8, app_mode=app, rec_state=rec)
                assert got2 == want2, f"af2 gm={gamma} app={app} af={af_mode} tv={raw_tv_q8}: {got2} != {want2}"

    # 2) Active Movie Log bypasses 0x802dfcb8 (returns raw_tv, old_sv) & 0x802df818 step quantization (keeps min clamps)
    for gamma in (3, 4, 5):
        for af_mode in (0, 1, 2, 5):
            for is_q4 in (0, 1):
                raw_tv = 100 if is_q4 else 1600
                old_sv = 0x80 if is_q4 else 0x800
                assert new_vm.quantize_af(gamma, af_mode, raw_tv, old_sv=old_sv, is_q4=is_q4) == (raw_tv, old_sv)
            assert new_vm.quantize_af2(gamma, af_mode, 1400, sv_q8=0x800) == (1400, 0x800)
            assert new_vm.quantize_af2(gamma, af_mode, 1200, sv_q8=0x400, min_tv_q4=0x50, min_sv_q4=0x50) == (0x500, 0x500)


@pytest.mark.parametrize("stops", (LENS_F20_Q4, LENS_STOPS_Q4, LENS_1650S_Q4))
def test_r66_ae_slew_cold_movie_entry_snaps_and_steady_slews(vm, stops):
    """R66: On Photo->Movie sensor reset (0x81b42568: tv!=0, av==0), iris snaps directly to target Av
    instead of crawling 0.25 EV/step for 1.5s; once steady (av!=0 or zeroed), smooth +/-0.25 EV slew applies."""
    AE_LIVE_TV_AV = 0x81b42568
    try:
        # 1) Cold Photo->Movie entry: tv_55c=2144 (0x0860), av_55c=0 (exact probe_108/110 state),
        #    cur_av=stops[0] (f/2.0..f/3.5 >= min_av) in bright scene -> MUST snap immediately to 0x60 (f/8.0)!
        vm.mu.mem_write(AE_LIVE_TV_AV, struct.pack("<HH", 2144, 0))
        _, snap_av, _ = _run_movie_p_step(vm, 4, 140, stops[0], stops, af_mode=1, min_tv=0x50)
        assert snap_av == 0x60, f"Expected instant cold-entry snap to f/8.0 (0x60), got {snap_av:#x}"

        # 2) Steady Movie Standby/Recording: tv_55c=2080, av_55c=stops[0] (!= 0) -> MUST slew smoothly <= 6 Q4!
        vm.mu.mem_write(AE_LIVE_TV_AV, struct.pack("<HH", 2080, stops[0]))
        _, slew_av, _ = _run_movie_p_step(vm, 4, 140, stops[0], stops, af_mode=1, min_tv=0x50)
        max_step_q4 = 4 if stops is LENS_1650S_Q4 else 6
        assert 0 < slew_av - stops[0] <= max_step_q4, f"Expected smooth slew, got {stops[0]:#x} -> {slew_av:#x}"
    finally:
        vm.mu.mem_write(AE_LIVE_TV_AV, b"\x00\x00\x00\x00")

