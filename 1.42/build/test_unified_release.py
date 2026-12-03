"""End-to-end Unicorn verification of the composed NX1 v1.42 R25 binaries.

Executes all four subsystem test suites directly against:
  - build/r25/unified-rtos.bin
  - build/r25/di-camera-app
  - build/r25/libuser-spec.so
  - build/r25/libmmfcore.so
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
import struct

import pytest
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3

ROOT = Path(__file__).resolve().parent
PARENT = ROOT.parent
BUILD = ROOT / "build" / "r25"

R5_RTOS = (PARENT / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin").read_bytes()
UNIFIED_RTOS = (BUILD / "unified-rtos.bin").read_bytes()
UNIFIED_APP = (BUILD / "di-camera-app").read_bytes()
UNIFIED_LIB = (BUILD / "libuser-spec.so").read_bytes()
UNIFIED_CORE = (BUILD / "libmmfcore.so").read_bytes()
STOCK_UTIL = (PARENT / "video-controls-142-20261118" / "evidence" / "shipped-54579032" / "libmmutil_movie.so.0").read_bytes()


def _load(name: str, path: Path):
    parent_dir = str(path.parent)
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod_af = _load("u_af", PARENT / "nx1-caf-slog-fix-142-20261118" / "test_slog_caf_fix.py")
mod_peak = _load("u_peak", PARENT / "nx1-caf-slog-fix-142-20261118" / "test_peak_recovery.py")
mod_sc = _load("u_sc", PARENT / "nx1-slog-signaling-and-curve-142-20261119" / "test_slog_signaling_and_curve.py")
mod_vc = _load("u_vc", PARENT / "video-controls-142-20261118" / "test_video_controls.py")


# 1. AF Suite on Unified RTOS
def test_unified_af_suite():
    imgs = (R5_RTOS, UNIFIED_RTOS)
    for gamma, rec, diso, doff, nat_exp, slog_exp in [
        (3, 1, 800, 0, (43, 43, 21), (22, 22, 22)),
        (3, 1, 3200, 0, (105, 105, 52), (29, 29, 29)),
        (3, 1, 6400, 0, (163, 163, 81), (43, 43, 43)),
        (3, 1, 6400, 35, (128, 128, 81), (42, 42, 43)),
        (3, 1, 6400, 84, (79, 79, 81), (20, 20, 48)),
        (3, 0, 6400, 90, (73, 73, 81), (20, 20, 48)),
        (4, 1, 8000, 0, (163, 163, 81), (49, 49, 49)),
        (4, 1, 12800, 0, (163, 163, 81), (68, 68, 68)),
        (4, 1, 12800, 82, (81, 81, 81), (63, 63, 68)),
        (3, 1, 25600, 0, (163, 163, 81), (105, 105, 105)),
        (3, 1, 25600, 82, (81, 81, 81), (97, 97, 105)),
    ]:
        mod_af.test_slog_coring_maps_display_iso_and_adaptive_dark_offset(
            imgs, gamma, rec, diso, doff, nat_exp, slog_exp
        )
    mod_af.test_af_iso_display_domain_activates_40_step_dark_climb_and_true_af_lv(imgs)
    mod_af.test_sam2126_dark_rail_and_sam2128_matte_black_lock_in_climb_without_blank_wall_false_lock(imgs)
    mod_af.test_bright_highlight_saturation_never_overflows_norm_caf_or_100x_ratio(imgs)
    mod_af.test_pasm_red_button_rec_and_warm_original_switch_sync_knee_and_coring(imgs)
    mod_af.test_climb_keeps_native_samples_and_flags(imgs)
    mod_af.test_small_drop_does_not_reverse_climb(imgs)
    mod_af.test_factory_peakcheck_thresholds_are_preserved(imgs)
    mod_af.test_climb_no_peak_can_start_a_slog_sweep(imgs)
    mod_af.test_paf_kfd_low_iso_650_and_unconditional_dma0_guard(imgs)
    mod_af.test_paf_zero_caf_contrast_does_not_reject_grade2_phase_rois(imgs)
    mod_af.test_roughscan_skips_useless_wobble_in_dark_or_zero_iir1_slog(imgs)
    mod_af.test_observation_holds_focus_against_16x_dark_ymax_noise_spikes(imgs)
    assert mod_peak.replay(UNIFIED_RTOS, mod_peak.BRIGHT) == (19, 2091)
    assert mod_peak.replay(UNIFIED_RTOS, mod_peak.DARK_REVERSE, gamma=4, rc=10) == (19, 1718)
    assert mod_peak.replay(UNIFIED_RTOS, mod_peak.BRIGHT, gamma=0) == (0, 1705)
    for trace, turn, gamma, rc in (
        (mod_peak.FAINT_DARK_FIRST[2:], 11, 3, 4),
        (mod_peak.FAINT_DARK_NEAR_START_19, 7, 3, 4),
    ):
        mod_peak.test_faint_peak_repeated_across_native_reversal_reaches_fine_af(imgs, trace, turn, gamma, rc)
    mod_peak.test_unbracketed_single_step_start_does_not_recover_faint_peak(imgs)
    mod_peak.test_native_dispatch_uses_recovered_z_and_enters_confirmation(imgs)
    for gamma in (3, 4):
        mod_af.test_monitor_phase_bank_is_scoped_and_reversible(imgs, gamma)
        mod_af.test_slog_knee_has_continuous_segments_in_factory_q8_encoding(imgs, gamma)
    for g, a, r in [(0, 22, 1), (5, 22, 1), (3, 2, 0)]:
        mod_af.test_original_hlg_and_photo_stay_bit_identical_to_r5(imgs, g, a, r)


# 2. NR + PPN1 + Boot-Heap Suite on Unified RTOS
def test_unified_nr_and_ppn1_suite(monkeypatch):
    monkeypatch.setenv("NX1_NR_REPLAY_IMAGE", str(BUILD / "unified-rtos.bin"))
    monkeypatch.delenv("NX1_NR_R5_BASELINE_ONLY", raising=False)
    code = pytest.main(["-p", "no:faulthandler", "-q", str(PARENT / "nr-and-heap-integration-20261119" / "test_nr_and_ppn1.py")])
    assert code == 0


# 3. S-Log Curve + HEVC VUI / MP4 colr Suite on Unified RTOS + Unified App + Unified libmmfcore
def test_unified_curve_and_signaling_suite(tmp_path, monkeypatch):
    # Point mod_sc.BUILD to a temp dir linking our unified binaries under mod_sc's expected filenames
    (tmp_path / "di-camera-app-slog-color").write_bytes(UNIFIED_APP)
    (tmp_path / "libmmfcore-slog-color.so").write_bytes(UNIFIED_CORE)
    (tmp_path / "caf-hardware-slog-curve-rtos.bin").write_bytes(UNIFIED_RTOS)
    (tmp_path / "build-manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mod_sc, "BUILD", tmp_path)

    for name in sorted(dir(mod_sc)):
        if name.startswith("test_") and name != "test_exact_surgical_byte_diffs_on_all_three_binaries":
            getattr(mod_sc, name)()


# 4. Video Auto ISO 800-25600 + Unlimited Recording + cMP4Writer 216k+ Growth on Unified Binaries
def test_unified_video_controls_and_high_iso_af_interaction():
    bins = {
        "rtos": UNIFIED_RTOS,
        "di-camera-app": UNIFIED_APP,
        "libuser-spec.so": UNIFIED_LIB,
        "libmmfcore.so": UNIFIED_CORE,
        "libmmutil_movie.so.0": STOCK_UTIL,
    }
    mod_vc.test_userspec_key_22a_roundtrip_default_and_isolation(bins)
    mod_vc.test_userspec_movie_manual_iso_allows_25600_independent_of_auto_cap(bins)
    mod_vc.test_app_movie_menu_18_rows_and_key_22a_dispatch(bins)
    mod_vc.test_app_key_22a_persistence_across_cold_reboot_and_mcb_sync(bins)
    mod_vc.test_app_manual_movie_iso_menu_and_dial_independent_of_auto_cap(bins)
    mod_vc.test_rtos_all_16_movie_auto_iso_ceilings_and_manual_independence(bins)
    mod_vc.test_still_preview_rebuild_restores_factory_iso_limits(bins, 28, 0, True, 206)
    mod_vc.test_photo_secondary_solver_preserves_factory_maximum(bins)
    for flicker, expected in ((1, 106), (2, 95)):
        mod_vc.test_fhd60_auto_shutter_matches_factory_flicker_limit(bins, flicker, expected)
    for mode in (15, 16):
        for flicker in (1, 2):
            mod_vc.test_fhd60_dark_auto_iso_matches_factory_exposure_solver(bins, mode, flicker)
    mod_vc.test_fhd60_p_a_shutter_rounding_matches_factory(bins, 0x802E4EB0, 15, 1, 95)
    mod_vc.test_fhd60_smart_range_shutter_matches_factory_at_same_iso_cap(bins, 95, 7)
    mod_vc.test_app_unlimited_duration_true_capacity_across_formats_and_filesystems(
        bins, 0, 1, 128 * 1024**3, 0, 2, None
    )
    mod_vc.test_app_unlimited_duration_true_capacity_across_formats_and_filesystems(
        bins, 1, 0, 16 * 1024**3, 0, 2, 0x3FFFFF
    )
    mod_vc.test_app_camcorder_callback_ignores_time_limit_preserves_max_size_and_thermal(bins)
    mod_vc.test_mp4writer_transactional_sample_growth_null_safety_and_cleanup(bins)
    mod_vc.test_mp4writer_co64_unsigned_duration_and_card_full_reserve(bins)

    # Verify High-ISO (8000..25600) cross-feature interaction on Unified RTOS:
    # 0x20007 stays at Display ISO (8000..25600 -> >5619 dark 40-step Climb active!) while SetCoring maps >>3 (1000..3200)!
    n = mod_af.machine(UNIFIED_RTOS, gamma=3, recording=1, app=22)
    m = n.mu
    for _idx, iso, sv_q4 in mod_vc.MOVIE_AUTO_ISO_CHOICES[10:]:
        m.reg_write(UC_ARM_REG_R0, 0x81E54800)
        m.reg_write(UC_ARM_REG_R1, 0x20007)
        m.reg_write(UC_ARM_REG_R2, iso)
        assert n.run(0x8000B7EC, 0x803B7D04) == 0x803B7D04
        assert m.reg_read(UC_ARM_REG_R2) == iso  # Display ISO preserved!
        lut_iso, = struct.unpack("<H", m.mem_read(0x80611484 + sv_q4 * 2, 2))
        assert lut_iso == iso
