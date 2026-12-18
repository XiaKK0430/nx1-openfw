#!/usr/bin/env python3
"""Build NX1 Production R80 In-Camera 2D Sensor Bias Calibration Firmware.

Builds cleanly on top of the verified R78 artifacts directory (NX1_R78_DIR)
without touching R78's build_r30.py, r71_app_cave.S, or test_r30.py.

Changes relative to R78:
  1) RTOS (unified-rtos.bin):
     - Freestanding ARM32 bias engine (bias_cal_rtos.c) linked at 0x80153200..0x80154bff
     - Zero-initialized 768-byte mailbox at 0x80154c00..0x80154eff
     - Hook 1 @ 0x8019e5c8 (Create Normal Recipe -> RECIPE_PAGE_PP): gates strictly on
       normal single-shot (drive == 0), RAW/RAW+JPG (quality > 3), ISO >= 1600, enabled & ready
     - Hook 2 @ 0x8019fbb0 (RECIPE_PAGE_PP -> AddLRCMaterial): mode 4 -> 2 (OnlyLRC) when armed
     - Hook 3 @ 0x8018c040 (CMaterial_PP_Core_Still_Single::postProcess): handles 16-frame
       ISO 1600 dark calibration accumulation + 39.1 ms in-place PP_DSR + PP_DAMP bias sub
  2) di-camera-app + usr_share_locale.squash:
     - Extends RX cave 0x4d2000..0x4da000 with r80_app_cave.S (.bss -> 0x65ec00)
         - LCD & HDMI Setup menus: "Sensor Noise Calibration" ("传感器底噪校准")
         - Depth-2 submenu: "Capture Calibration Frames" ("采集校准图像") + "Apply Noise Calibration"
             ("应用底噪校准": "否"/"是")
     - Adds native Confirm (0x7e), Busy spinner (0xc7), Done (0xc8), Fail (0xc9) popups,
       UI_Get_Value hook (0x22596c), HDMI Depth-1/Depth-2 expand hooks (0x327520/0x321644),
             and 14 localized zh_CN & en entries per catalog in usr_share_locale.squash.
    3) RootFS (07_p07.unified-r80w.bin):
         - Updates /etc/version.info to 1.43 in place.
     - Installs /usr/bin/nx1-bias-daemon (static ARM32 ELF32, 0755, SMACK64 _)
     - Installs /usr/lib/systemd/system/nx1-bias-daemon.service (0644, SMACK64 _)
       + wants symlinks in default.target.wants & multi-user.target.wants (SMACK64 _)
     - Preserves 100% of R78 Pixel Mapping, HLG LSC, S-Log2/3, Video ISO unlock, stock units.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext, suppress
import hashlib
import json
import mmap
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

sys.dont_write_bytecode = True

BIAS_DIR = Path(__file__).resolve().parent
WORKTREE = BIAS_DIR.parent
FW_VERSION = "1.43"
RELEASE = "r117"
UNIFIED = "nx1-unified-r6-142-20261119"

R78_DIR_DEFAULT = Path(os.environ.get("NX1_R78_DIR", "./r78-build"))
R78_RTOS_SHA = "15d989a13fafd96c9b66deed3f0a6e06744a774563f66df308ee3bbce7b16b7a"
R78_APP_SHA = "af65971729ced779b91aefd5b5b1bed36f838c88812891bf7845b72465ef0f2a"
R78_PKG_SHA = "4f78021e926e8468ab795fc1e3fe06b8ac0cc6edc21389b7efb4f15e7a04da26"
R78_ENTRY7_SHA = "f95f84d39beb7cdc16a7a79097be4461c910edbffa4bca3f67c82e2bae9329d3"

# RTOS cave & hook constants
RTOS_BASE_VA = 0x80000000
CODE_VA = 0x80153200
CODE_LIMIT = 0x80154C00
MAILBOX_VA = 0x80154C00
MAILBOX_SIZE = 768

RTOS_HOOKS = (
    (0x198968, 0xEB001C35, "bias_normal_recipe_pp_hook",   "RecipeNormal->RECIPE_PAGE_PP"),
    (0x19FBB0, 0xEBFFFF0D, "bias_add_lrc_hook",            "RECIPE_PAGE_PP->AddLRCMaterial"),
    (0x1989D0, 0xEBFD22CF, "bias_normal_defer_lv_hook",    "RecipeNormal->defer_Permit_Liveview_for_OnlyLRC"),
    (0x1989F8, 0xEB00213E, "bias_normal_ipc_hook",         "RecipeNormal->RECIPE_PAGE_IPC_addDep"),
    (0x18C040, 0xEB0169B9, "bias_post_hook",               "StillSingle::postProcess->get_pp"),
    (0x0E7198, 0xEBFFE95A, "bias_cal_imgopt_hook",         "CAP_ADJ->imgOpt_mode7"),
    (0x1E5CA8, 0xEBFA1BAD, "bias_cal_nonadjust_mode_hook", "pp_apply_blocks->normal_still_ooc"),
    (0x2289CC, 0xEBF91064, "bias_cal_nonadjust_mode_hook", "CPP_Capture::set_crop_obr->normal_still_obr"),
    (0x14F1D4, 0xEBFC7662, "bias_cal_nonadjust_mode_hook", "CapSetPPCore->IQ_SetMode_2_still"),
    (0x14DBF4, 0xEBFC7BDA, "bias_cal_nonadjust_mode_hook", "getWaveDetectionWindow->normal_still"),
    (0x0E272C, 0xEBFE290C, "bias_cal_nonadjust_mode_hook", "CAP_ADJ->keep_976us_shutter"),
    (0x2BAE1C, 0xEB07665E, "bias_cal_damp_shift_hook",     "SetPPDamp->clean_damp_shift_bypass_ltnr_bulb"),
    (0x2BAE24, 0xEB076302, "bias_cal_damp_ctrl_hook",      "SetPPDamp->clean_damp_ctrl_bypass_ltnr_bulb"),
    (0x38EA28, 0xEB041401, "bias_cal_damp_ctrl_hook",      "StillPPDamp->clean_damp_ctrl_bypass_scene"),
    (0x38FE00, 0xEBFFF553, "bias_cal_not_bulb_hook",       "StillPP->not_bulb_bnr_dpc"),
    (0x38D418, 0xEBFFFFCD, "bias_cal_not_bulb_hook",       "StillBNR_a->not_bulb"),
    (0x38D4E4, 0xEBFFFF9A, "bias_cal_not_bulb_hook",       "StillBNR_b->not_bulb"),
    (0x0595E8, 0xEBFFFFDF, "bias_bg_recv_hook",            "CReceiver::t_Main->bg_preload_recv"),
    (0x0F0528, 0xEBFD434C, "bias_bg_sleep_hook",           "LvErrChk::t_Main->bg_preload_2s"),
    (0x000ED8, 0xEBFFFCF1, "bias_rtos_boot_hook",          "A7Reset->bias_rtos_boot_epoch"),
)

# Surgical inline ARM32 patches in unified-rtos.bin (VA, expected_r78_word, new_word, name, note)
# Plan A zero-IQ-loss continuous burst memory & pipeline optimization (r113):
#   1) Eliminate RAW-only 4-pass 28MP embedded JPEG retry storm (180ms -> 89ms): start case 2 (q=7/8 only) at JpegLevel=8
#   2) Bidirectional CCaptureMemoryManager anti-fragmentation: PP(28..30) top-down, JPEG(36..37)+SRW(38..40) bottom-up
#   3) Shrink 12-bit continuous PP/SRW blocks 45 MiB -> 42 MiB (+1.0 MiB over 41.02 MiB 12-bit DMA), unify Shot #1 (14-bit stays 60 MiB),
#      and tighten freeRemainRawBuffer SRW tail trim 1 MiB -> 64 KiB
#   4) Reduce redundant idle pre-allocation in isContiShutterMode from (P:2/2, S:2/2) -> (P:1/1, S:1/1) (+84 MiB active burst pool)
RTOS_INLINE_PATCHES = (
    # 1. RAW-only embedded 28MP JPEG 1-pass start level (CJpegEncoder::SetParam case 2 @ 0x8011ce2c, exclusively q=7/8)
    (0x8011CE2C, 0xE3A03005, 0xE3A03008, "raw_embjpg_lvl8",      "CJpegEncoder case 2: mov r3, #5 -> #8 (1-pass RAW EmbJPG)"),

    # 2. CCaptureMemoryManager::allocBlock (0x8008a7f4..0x8008a814): PP(28..30) top-down (r7=2), type>=36 (JPEG+SRW) bottom-up
    (0x8008A7F4, 0xE1A00005, 0xE3570000, "seg_cmp_dir0",         "cmp r7, #0"),
    (0x8008A7F8, 0xEBFFFFE6, 0x0246201C, "seg_subeq_pp",         "subeq r2, r6, #28"),
    (0x8008A7FC, 0xE3500000, 0x03520002, "seg_cmpeq_pp",         "cmpeq r2, #2"),
    (0x8008A800, 0x03A03024, 0x93A07002, "seg_movls_topdown",    "movls r7, #2 (PP 28..30 top-down)"),
    (0x8008A804, 0x0A000003, 0xE3A03024, "seg_mov_r3_36",        "mov r3, #36 (JPEG/SRW >= 36 bottom-up)"),
    (0x8008A808, 0xE2462024, 0xE1A00000, "seg_nop1",             "nop"),
    (0x8008A80C, 0xE3520001, 0xE1A00000, "seg_nop2",             "nop"),
    (0x8008A810, 0xE3A03026, 0xE1A00000, "seg_nop3",             "nop"),
    (0x8008A814, 0x93A07002, 0xE1A00000, "seg_nop4",             "nop"),

    # 3a. 12-bit PP/SRW block size 45 MiB (2880 blks) -> 42 MiB (2688 blks / 0x2a00000); 14-bit stays 60 MiB
    (0x8008914C, 0xE3550D2D, 0xE3550D2A, "trim_cmp_42m",         "freeRemainRawBuffer cmp r5, #2688"),
    (0x8008AA0C, 0x13A00D2D, 0x13A00D2A, "pp_blkcnt_42m",        "getPPBlockCnt movne r0, #2688"),
    (0x8008AC30, 0x13A00D2D, 0x13A00D2A, "srw_blkcnt_42m",       "getSrwBlockCnt movne r0, #2688"),
    (0x8008AD08, 0xE3A0062D, 0xE3A0062A, "getblocksize_42m",     "getBlockSize(29/40) mov r0, #0x2a00000"),
    (0x8008ADC8, 0xE3A0002D, 0xE3A0002A, "pp_maxwait_42m",       "getPpMaxWaitCount mov r0, #42"),
    (0x8008CCD4, 0xE3A01D2D, 0xE3A01D2A, "alloc_42m",            "alloc(29/40) mov r1, #2688"),

    # 3b. Eliminate 12-bit continuous Shot #1 60 MiB waste (guarded by is12BitMode()==1; 14-bit Single/Timer/BKT untouched)
    (0x8008AA08, 0x03A00C0F, 0x03A00D2A, "pp_shot1_42m",         "getPPBlockCnt(12bit,0) moveq r0, #2688"),
    (0x8008AC2C, 0x03A00C0F, 0x03A00D2A, "srw_shot1_42m",        "getSrwBlockCnt(12bit,0) moveq r0, #2688"),
    (0x8008ADB8, 0x1A000002, 0xEA000002, "pp_maxwait_12bit_all", "getPpMaxWaitCount(12bit) b -> div 42"),
    (0x8008CF24, 0x1A000021, 0xEA000021, "presrw_shot1_42m",     "pushPreAllocSrw(12bit) b -> type 40 (42M)"),
    (0x8008D0A4, 0x1A000021, 0xEA000021, "prepp_shot1_42m",      "pushPreAllocPp(12bit) b -> type 29 (42M)"),

    # 3c. Tighten freeRemainRawBuffer SRW tail-trim granularity 1 MiB -> 64 KiB (4 x 16 KiB blocks)
    (0x80089080, 0xE3520601, 0xE3520801, "srw_trim_thresh_64k",  "freeRemainRawBuffer cmp r2, #0x10000"),
    (0x80089188, 0xE1A02A22, 0xE1A02822, "srw_trim_lsr_16",      "freeRemainRawBuffer lsr r2, r2, #16"),
    (0x8008918C, 0xE0436A02, 0xE0436802, "srw_trim_sub_lsl16",   "freeRemainRawBuffer sub r6, r3, r2, lsl #16"),

    # 4. Reduce idle pre-allocation in CDriveContinuous::isContiShutterMode from (P:2/2, S:2/2) -> (P:1/1, S:1/1)
    (0x8017C208, 0x93A08002, 0x93A08001, "conti_presrw_1",       "isContiShutterMode movls r8, #1 (S:1/1)"),
    (0x8017C2EC, 0xE2807002, 0xE2807001, "conti_prepp_1",        "isContiShutterMode add r7, r0, #1 (P:1/1)"),
)

# di-camera-app RX cave & hook constants
APP_CAVE_FILE_OFF = 0x4CA000
APP_CAVE_SIZE = 0x8000
APP_CAVE_VA = 0x4D2000
APP_CAVE_LIM = 0x4DA000

APP_HOOKS = (
    # Existing R71/R73/R74/R75/R76 sites in R78 di-camera-app -> re-bound to r80_app_cave.S
    (0x39B6F0, 0xEA04DA5C, "r71_post_ctor",            False, 0xE),
    (0x225C34, 0xEA0AB15D, "r71_get_default_enable",   False, 0xE),
    (0x225B54, 0xEA0AB1A5, "r71_get_enable",           False, 0xE),
    (0x31060C, 0xEA070741, "r71_setup_ok_hook",        False, 0xE),
    (0x310DCC, 0xEA070559, "r75_d1_expand_hook",       False, 0xE),
    (0x347F54, 0xEA0628FE, "r75_d2_click_hook",        False, 0xE),
    (0x36891C, 0xEB05A697, "r71_gui_set_sys_hook",     True,  0xE),
    (0x154AC8, 0xEA0DF661, "r73_is_common_confirm",    False, 0xE),
    (0x2C952C, 0xEB0823CD, "r73_confirm_5ee_hook",     True,  0xE),
    (0x2E43F8, 0xEA07B822, "r73_common_confirm_resp",  False, 0xE),
    (0x22C89C, 0xEA0A979C, "r71_get_confirm_str",      False, 0xE),
    (0x330188, 0xEA068968, "r71_confirm_title",        False, 0xE),
    (0x330BA4, 0xEA0686EA, "r71_confirm_buttons",      False, 0xE),
    (0x3310B8, 0xEA0685A9, "r71_confirm_style",        False, 0xE),
    (0x331340, 0xEA06850B, "r71_confirm_style_hdmi",   False, 0xE),
    (0x33160C, 0xEA06845C, "r71_confirm_content",      False, 0xE),
    (0x22BDA4, 0xEA0A9A83, "r71_get_msg_str",          False, 0xE),
    (0x3731C8, 0xEA057D8D, "r71_msg_text",             False, 0xE),
    (0x37438C, 0x1A057931, "r71_msg_busy_check",       False, 0x1),
    (0x4D1E50, 0xEA0002A0, "r76_shared_video_tone",    False, 0xE),
    (0x4D1D20, 0xEA0002F9, "r76_iso_enable",           False, 0xE),
    (0x4D1DC0, 0xEA00030B, "r76_iso_dial",             False, 0xE),
    (0x4D1F00, 0xEA0002EC, "r76_reconcile_iso",        False, 0xE),
    (0x4D1A04, 0xEA000493, "r76_sync_22a_hook",        False, 0xE),
    (0x116B94, 0xEB0EF032, "r76_standby_enter_hook",   True,  0xE),
    (0x1158D8, 0xEB0EF4E5, "r76_standby_restart_hook", True,  0xE),
    # New R80/R93 sites
    (0x22596C, 0xE92D4008, "r80_ui_get_value",         False, 0xE),
    (0x327520, 0xE3003401, "r80_hdmi_d1_ok_hook",      False, 0xE),
    (0x321644, 0xE92D4008, "r80_hdmi_d2_ok_hook",      False, 0xE),
    (0x1584E8, 0xEB025347, "r93_status_lcd_start_hook", True,  0xE),
)

# Surgical 1-word inline patches in di-camera-app RX segment (VA, expected_r78_word, new_word, name, note)
APP_INLINE_PATCHES = (
    # CAPPGUIMenuView::isVisibleLanguage (0x386d2c): inside the lang_id==6 (zh_CN) branch,
    # change `0x386d60: beq 0x386da0` (0x0a00000e) -> `b 0x386da0` (0xea00000e) so zh_CN is visible
    # on ALL region/country codes without altering any non-6 language ID or CN-body behavior.
    (0x386D60, 0x0A00000E, 0xEA00000E, "zh_cn_region_unlock", "isVisibleLanguage(6) BEQ->B 0x386da0"),
)

BIAS_BIN_PATH = "/usr/bin/nx1-bias-daemon"
BIAS_SERVICE_PATH = "/usr/lib/systemd/system/nx1-bias-daemon.service"
BIAS_WANTS_PATHS = (
    "/usr/lib/systemd/system/default.target.wants/nx1-bias-daemon.service",
    "/usr/lib/systemd/system/multi-user.target.wants/nx1-bias-daemon.service",
)
BIAS_LINK_TARGET = "../nx1-bias-daemon.service"

BIAS_UNIT_BYTES = (
    b"[Unit]\n"
    b"Description=NX1 2D Sensor Bias Calibration Daemon\n"
    b"Requires=opt.mount opt-usr.mount\n"
    b"After=opt.mount opt-usr.mount\n"
    b"RequiresMountsFor=/opt /opt/usr\n"
    b"\n"
    b"[Service]\n"
    b"Type=simple\n"
    b"ExecStartPre=-/usr/bin/nx1-pixel-map.sh --boot-reconcile\n"
    b"ExecStart=/usr/bin/nx1-bias-daemon --daemon\n"
    b"Restart=always\n"
    b"RestartSec=2\n"
    b"KillMode=process\n"
    b"StandardInput=null\n"
    b"StandardOutput=null\n"
    b"StandardError=null\n"
)

UHS2_KO_PATH = "/lib/modules/3.5.0/nx1_uhs2_unlock.ko"
EXFAT_FAST_KO_PATH = "/lib/modules/3.5.0/nx1_exfat_fast.ko"
BURST_EXT_KO_PATH = "/lib/modules/3.5.0/nx1_burst_ext.ko"
UHS2_SERVICE_PATH = "/usr/lib/systemd/system/nx1-uhs2-unlock.service"
UHS2_WANTS_PATHS = (
    "/usr/lib/systemd/system/sysinit.target.wants/nx1-uhs2-unlock.service",
)
UHS2_LINK_TARGET = "../nx1-uhs2-unlock.service"

UHS2_UNIT_BYTES = (
    b"[Unit]\n"
    b"Description=NX1 UHS-II HD312, exFAT Fast Multi-Cluster & Lazy Burst CMA Pool\n"
    b"DefaultDependencies=no\n"
    b"Conflicts=shutdown.target\n"
    b"After=systemd-modules-load.service\n"
    b"Before=sysinit.target deviced.service shutdown.target\n"
    b"ConditionCapability=CAP_SYS_MODULE\n"
    b"ConditionPathExists=/lib/modules/3.5.0/nx1_uhs2_unlock.ko\n"
    b"\n"
    b"[Service]\n"
    b"Type=oneshot\n"
    b"RemainAfterExit=yes\n"
    b"ExecStart=-/sbin/insmod /lib/modules/3.5.0/nx1_uhs2_unlock.ko\n"
    b"ExecStart=-/sbin/insmod /lib/modules/3.5.0/nx1_burst_ext.ko\n"
    b"ExecStart=-/sbin/insmod /lib/modules/3.5.0/nx1_exfat_fast.ko\n"
    b"StandardInput=null\n"
    b"StandardOutput=null\n"
    b"StandardError=null\n"
)

UDEV_NOOP_PATH = "/usr/lib/udev/rules.d/60-nx1-sd-noop.rules"
UDEV_NOOP_BYTES = (
    b"# Switch SD card (mmcblk1) I/O scheduler to noop for deterministic UHS-II burst latency\n"
    b'ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="mmcblk1", ATTR{queue/scheduler}="noop"\n'
    b'ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="mmcblk1p[0-9]", RUN+="/bin/sh -c \'echo noop > /sys/block/mmcblk1/queue/scheduler 2>/dev/null || true\'"\n'
)

BURST_QD2_SO_PATH = "/usr/lib/libnx1_burst_qd2.so"
CAMERA_DROPIN_DIR = "/usr/lib/systemd/system/di-camera-app.service.d"
CAMERA_DROPIN_PATH = "/usr/lib/systemd/system/di-camera-app.service.d/10-nx1-burst-qd2.conf"
CAMERA_DROPIN_BYTES = (
    b"[Service]\n"
    b"Environment=LD_PRELOAD=/usr/lib/libnx1_burst_qd2.so\n"
)

ALLOWED_KERNEL_ARM_RELOCS = {
    "R_ARM_NONE", "R_ARM_PC24", "R_ARM_ABS32", "R_ARM_CALL",
    "R_ARM_JUMP24", "R_ARM_V4BX", "R_ARM_PREL31",
    "R_ARM_MOVW_ABS_NC", "R_ARM_MOVT_ABS",
}

R80_LOCALE_ROWS = {
    "en": {
        b"Sensor Noise Calibration": b"Sensor Noise Calibration",
        b"Sensor Noise Calibration Help": b"Capture pixel map and bias frames, and toggle high-ISO noise calibration.",
        b"Capture Calibration Frames": b"Capture Calibration Frames",
        b"Capture Calibration Frames Help": b"Attach body cap to run pixel mapping and dark bias capture.",
        b"Apply Noise Calibration": b"Apply Noise Calibration",
        b"Apply Noise Calibration Help": b"Yes applies pixel map and bias calibration (ISO 1600+); No restores factory map.",
        b"Noise Cal No": b"No",
        b"Noise Cal Yes": b"Yes",
        b"Noise Cal Confirm": b"Remove lens and attach the body cap to block all light.\nSelect Yes to start Sensor Noise Calibration (~4-7 min).\nDo not turn off the camera.",
        b"Noise Cal Running": b"Calibrating sensor noise... Do not turn off the camera.",
        b"Noise Cal Done": b"Calibration frames saved.\nSet Apply Noise Calibration to Yes to enable.",
        b"Noise Cal Fail": b"Sensor noise calibration failed.\nCheck the body cap blocks all light and retry.",
        b"Noise Apply Running": b"Switching noise calibration...",
        b"Noise Apply Fail": b"Failed to switch noise calibration.\nRetry or restart the camera.",
    },
    "zh_CN": {
        b"Sensor Noise Calibration": "传感器底噪校准".encode("utf-8"),
        b"Sensor Noise Calibration Help": "采集像素映射与暗场偏置图像，并控制高 ISO 底噪校准开关。".encode("utf-8"),
        b"Capture Calibration Frames": "采集校准图像".encode("utf-8"),
        b"Capture Calibration Frames Help": "盖好机身盖依次完成像素映射与偏置图像采集。".encode("utf-8"),
        b"Apply Noise Calibration": "应用底噪校准".encode("utf-8"),
        b"Apply Noise Calibration Help": "选“是”同时应用偏置校准与像素映射；选“否”回退原厂映射并保留采集数据。".encode("utf-8"),
        b"Noise Cal No": "否".encode("utf-8"),
        b"Noise Cal Yes": "是".encode("utf-8"),
        b"Noise Cal Confirm": "请取下镜头并盖好机身盖（确保完全遮光）。\n按“是”开始传感器底噪校准（约需 4-7 分钟）。\n校准期间请勿关机。".encode("utf-8"),
        b"Noise Cal Running": "正在执行传感器底噪校准，请勿关机...".encode("utf-8"),
        b"Noise Cal Done": "校准图像已保存。\n可在“应用底噪校准”中选择“是”启用。".encode("utf-8"),
        b"Noise Cal Fail": "传感器底噪校准失败。\n请确认已盖好机身盖完全遮光后重试。".encode("utf-8"),
        b"Noise Apply Running": "正在切换底噪校准，请稍候...".encode("utf-8"),
        b"Noise Apply Fail": "切换底噪校准失败。\n请重试或重启相机。".encode("utf-8"),
    },
}


def _locale_rows_sha256() -> str:
    rows = [
        (lang, key.hex(), value.hex())
        for lang, entries in sorted(R80_LOCALE_ROWS.items())
        for key, value in sorted(entries.items())
    ]
    return sha256_bytes(json.dumps(rows, separators=(",", ":")).encode("utf-8"))


def _wsl_path(p: Path) -> str:
    s = str(p.resolve())
    if os.name == "nt":
        return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/")
    return s


def _arm_branch_va(from_va: int, target_va: int, *, link: bool = False, cond: int = 0xE) -> bytes:
    diff = target_va - (from_va + 8)
    if diff % 4 != 0 or not (-0x2000000 <= diff < 0x2000000):
        raise ValueError(f"ARM branch out of range: {from_va:#x} -> {target_va:#x}")
    op = 0xB if link else 0xA
    word = (cond << 28) | (op << 24) | ((diff >> 2) & 0x00FFFFFF)
    return struct.pack("<I", word)


def _refresh_gnu_build_id(buf: bytearray, desc_off: int) -> str:
    hdr_off = desc_off - 16
    if bytes(buf[hdr_off:desc_off]) != b"\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00":
        raise ValueError(f"Unexpected NT_GNU_BUILD_ID header at {hdr_off:#x}")
    buf[desc_off:desc_off + 20] = b"\x00" * 20
    digest = hashlib.sha1(buf).digest()
    buf[desc_off:desc_off + 20] = digest
    return digest.hex()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def compile_rtos_bias(out_dir: Path) -> tuple[bytes, dict[str, int]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ld_path = out_dir / "bias_cal_rtos.ld"
    ld_path.write_text(
        f"SECTIONS {{\n"
        f"  . = {CODE_VA:#x};\n"
        f"  .text : {{ *(.text*) *(.rodata*) }}\n"
        f"  .data : {{ *(.data*) }}\n"
        f"  .bss  : {{ *(.bss*) *(COMMON) }}\n"
        f"  /DISCARD/ : {{ *(.ARM.*) *(.comment) *(.note*) *(.eh_frame*) }}\n"
        f"}}\n",
        encoding="utf-8",
        newline="\n",
    )
    obj_path = out_dir / "bias_cal_rtos.o"
    elf_path = out_dir / "bias_cal_rtos.elf"
    bin_path = out_dir / "bias_cal_rtos.bin"

    cmd = (
        f"arm-linux-gnueabihf-gcc -Os -Wall -Wextra -Werror "
        f"-mcpu=cortex-a7 -marm -msoft-float "
        f"-ffreestanding -fno-builtin -fno-stack-protector "
        f"-fno-jump-tables -fno-unwind-tables -fno-asynchronous-unwind-tables "
        f"-I '{_wsl_path(BIAS_DIR)}' -c '{_wsl_path(BIAS_DIR / 'bias_cal_rtos.c')}' "
        f"-o '{_wsl_path(obj_path)}' && "
        f"arm-linux-gnueabihf-ld -T '{_wsl_path(ld_path)}' -nostdlib "
        f"'{_wsl_path(obj_path)}' -o '{_wsl_path(elf_path)}' && "
        f"arm-linux-gnueabihf-objcopy -O binary '{_wsl_path(elf_path)}' '{_wsl_path(bin_path)}'"
    )
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "sh", "-eu", "-c", cmd], check=True)

    undef = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-nm", "-u", _wsl_path(obj_path)],
        text=True,
    ).strip()
    if undef:
        raise ValueError(f"RTOS bias engine has undefined symbols:\n{undef}")

    sec_hdrs = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-objdump", "-h", _wsl_path(elf_path)],
        text=True,
    )
    for line in sec_hdrs.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] in (".data", ".bss"):
            if int(parts[2], 16) != 0:
                raise ValueError(f"RTOS section {parts[1]} must be 0 bytes")

    nm_out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-nm", "-n", _wsl_path(elf_path)],
        text=True,
    )
    syms: dict[str, int] = {}
    want = {s for _, _, s, _ in RTOS_HOOKS}
    for line in nm_out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] in want:
            syms[parts[2]] = int(parts[0], 16)
    if set(syms) != want:
        raise ValueError(f"Missing RTOS hook symbols: {want - set(syms)}")

    raw = bin_path.read_bytes()
    cap = CODE_LIMIT - CODE_VA
    if not (0 < len(raw) <= cap):
        raise ValueError(f"RTOS bias engine size {len(raw)} exceeds cave limit {cap}")
    return raw, syms


def compile_linux_daemon(out_dir: Path) -> bytes:
    out_dir.mkdir(parents=True, exist_ok=True)
    bin_path = out_dir / "nx1-bias-daemon"
    cmd = (
        f"arm-linux-gnueabihf-gcc -O2 -static -pthread -Wall -Wextra -Werror "
        f"-mcpu=cortex-a9 -marm "
        f"-I '{_wsl_path(BIAS_DIR)}' '{_wsl_path(BIAS_DIR / 'bias_cal_daemon.c')}' "
        f"-o '{_wsl_path(bin_path)}' && "
        f"arm-linux-gnueabihf-strip '{_wsl_path(bin_path)}'"
    )
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "sh", "-eu", "-c", cmd], check=True)
    image = bin_path.read_bytes()
    if image[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<H", image, 18)[0] != 40:
        raise ValueError("nx1-bias-daemon is not little-endian EM_ARM ELF32")
    e_phoff = struct.unpack_from("<I", image, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", image, 42)
    for i in range(e_phnum):
        p_type = struct.unpack_from("<I", image, e_phoff + i * e_phentsize)[0]
        if p_type in (2, 3):
            raise ValueError(f"nx1-bias-daemon must be static (found p_type={p_type})")
    return image


def _load_exported_ksyms(source_root: Path) -> set[str]:
    syms_tsv = source_root / "throughput-proposal-audit" / "kernel-binding" / "symbols.tsv"
    ksyms: set[str] = set()
    for ln in syms_tsv.read_text(encoding="utf-8").splitlines():
        parts = ln.split("\t")
        if len(parts) >= 3 and parts[2].startswith("__ksymtab_"):
            ksyms.add(parts[2][len("__ksymtab_"):])
    if not ksyms:
        raise ValueError(f"Failed to load exported #1456 ksyms from {syms_tsv}")
    return ksyms


def _compile_and_audit_ko(source_root: Path, src_path: Path, ko_path: Path) -> bytes:
    """Compile & strictly ELF/ksym/ISA-audit a permanent #1456 Linux 3.5.0 ARMv7 .ko module."""
    ko_path.parent.mkdir(parents=True, exist_ok=True)
    name = ko_path.name
    wsl_ko = _wsl_path(ko_path)
    cmd = (
        f"arm-linux-gnueabihf-gcc -c "
        f"-marm -march=armv7-a -msoft-float -mabi=aapcs-linux "
        f"-fno-pic -fno-pie -fno-stack-protector -fno-common -fno-strict-aliasing "
        f"-fno-unwind-tables -fno-asynchronous-unwind-tables "
        f"-mno-unaligned-access -ffreestanding -O2 "
        f"-Wall -Wextra -Werror "
        f"'{_wsl_path(src_path)}' -o '{wsl_ko}'"
    )
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "sh", "-eu", "-c", cmd], check=True)

    # Audit .modinfo vermagic & license
    modinfo = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-readelf", "-p", ".modinfo", wsl_ko],
        text=True,
    )
    if "vermagic=3.5.0 preempt mod_unload ARMv7 p2v8 " not in modinfo:
        raise ValueError(f"{name} vermagic mismatch:\n{modinfo}")
    if "license=GPL" not in modinfo:
        raise ValueError(f"{name} missing license=GPL")

    # Audit __this_module size (320 B) and ensure every UND symbol is exported by #1456 kernel
    ksyms = _load_exported_ksyms(source_root)
    syms_out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-readelf", "-W", "-s", wsl_ko],
        text=True,
    )
    found_this_mod = False
    for ln in syms_out.splitlines():
        toks = ln.split()
        if len(toks) >= 8 and toks[7] == "__this_module":
            if int(toks[2]) != 320:
                raise ValueError(f"{name} sizeof(__this_module)={toks[2]} != 320")
            found_this_mod = True
        if len(toks) >= 8 and toks[6] == "UND" and toks[7]:
            if toks[7] not in ksyms:
                raise ValueError(f"{name} unresolved non-exported ksym {toks[7]!r}")
    if not found_this_mod:
        raise ValueError(f"{name} missing __this_module")

    # Audit ARM relocations & struct module init(+0xbc)/exit(+0x138) bindings
    rel_out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-readelf", "-W", "-r", wsl_ko],
        text=True,
    )
    seen_init = False
    seen_exit = False
    in_this_mod = False
    for ln in rel_out.splitlines():
        if "Relocation section" in ln:
            in_this_mod = ".rel.gnu.linkonce.this_module" in ln
            continue
        toks = ln.split()
        if len(toks) >= 3 and toks[2].startswith("R_ARM_"):
            rtype = toks[2]
            if rtype not in ALLOWED_KERNEL_ARM_RELOCS:
                raise ValueError(f"{name} unsupported ARM reloc {rtype}")
            if in_this_mod and len(toks) >= 5:
                off = int(toks[0], 16)
                if off == 0xBC and toks[4] == "init_module" and rtype == "R_ARM_ABS32":
                    seen_init = True
                if off == 0x138:
                    seen_exit = True
    if not seen_init or seen_exit:
        raise ValueError(f"{name} permanent module relocs invalid (init={seen_init}, exit={seen_exit})")

    # Reject any VFP/NEON/HW-DIV instructions in kernel text
    dis_out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-objdump", "-d", wsl_ko],
        text=True,
    )
    for ln in dis_out.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 3:
            mnem = parts[2].split()[0].lower()
            if mnem.startswith(("vmov", "vldr", "vstr", "vpush", "vpop")) or mnem in ("udiv", "sdiv"):
                raise ValueError(f"{name} forbidden kernel instruction {mnem!r}: {ln}")

    image = ko_path.read_bytes()
    if image[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", image, 16) != (1, 40):
        raise ValueError(f"{name} is not little-endian ET_REL EM_ARM ELF32")
    return image


def compile_uhs2_unlock_ko(source_root: Path, out_dir: Path) -> bytes:
    """Compile & audit nx1_uhs2_unlock.ko (HD312 + N_DATA_GAP=0 unlock)."""
    return _compile_and_audit_ko(source_root, BIAS_DIR / "nx1_uhs2_unlock.c", out_dir / "nx1_uhs2_unlock.ko")


def compile_exfat_fast_ko(source_root: Path, out_dir: Path) -> bytes:
    """Compile & audit nx1_exfat_fast.ko (multi-cluster O_DIRECT exFAT accelerator)."""
    return _compile_and_audit_ko(source_root, BIAS_DIR / "nx1_exfat_fast.c", out_dir / "nx1_exfat_fast.ko")


def compile_burst_ext_ko(source_root: Path, out_dir: Path) -> bytes:
    """Compile & audit nx1_burst_ext.ko (lazy 16 MiB CMA burst extension pool)."""
    return _compile_and_audit_ko(source_root, BIAS_DIR / "nx1_burst_ext.c", out_dir / "nx1_burst_ext.ko")


def compile_burst_qd2_so(source_root: Path, out_dir: Path) -> bytes:
    """Compile & audit libnx1_burst_qd2.so (ARM32 softfp, NX1 glibc 2.13, LD_PRELOAD for di-camera-app)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    so_path = out_dir / "libnx1_burst_qd2.so"
    src_path = BIAS_DIR / "nx1_burst_qd2.c"
    rootfs_lib = source_root / "ext" / "rootfs2" / "lib"
    for req in ("libpthread-2.13.so", "libdl-2.13.so", "libc-2.13.so"):
        if not (rootfs_lib / req).is_file():
            raise FileNotFoundError(f"Missing NX1 glibc reference library: {rootfs_lib / req}")

    wsl_so = _wsl_path(so_path)
    wsl_src = _wsl_path(src_path)
    wsl_lib = _wsl_path(rootfs_lib)
    cmd = (
        f"INC=$(mktemp -d /tmp/nx1_softfp_inc.XXXXXX); trap 'rm -rf \"$INC\"' EXIT; "
        f"mkdir -p \"$INC/gnu\"; : > \"$INC/gnu/stubs-soft.h\"; "
        f"arm-linux-gnueabihf-gcc -O2 -Wall -Wextra -Werror -fPIC -shared "
        f"-U_TIME_BITS -U_FILE_OFFSET_BITS "
        f"-mcpu=cortex-a9 -marm -mfloat-abi=softfp -mfpu=vfpv3 "
        f"-I\"$INC\" -nostdlib -Wl,--no-undefined -Wl,-z,noexecstack "
        f"-Wl,-soname,libnx1_burst_qd2.so -Wl,-rpath-link,'{wsl_lib}' "
        f"'{wsl_src}' '{wsl_lib}/libpthread.so.0' '{wsl_lib}/libdl.so.2' '{wsl_lib}/libc.so.6' "
        f"-o '{wsl_so}' && "
        f"arm-linux-gnueabihf-strip --strip-unneeded '{wsl_so}'"
    )
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "sh", "-eu", "-c", cmd], check=True)

    # Audit ELF32 ET_DYN soft-float ABI & GLIBC <= 2.13 symbol versions
    hdr = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-readelf", "-h", wsl_so],
        text=True,
    )
    if "soft-float ABI" not in hdr or "hard-float" in hdr:
        raise ValueError(f"libnx1_burst_qd2.so ABI mismatch:\n{hdr}")
    ver = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-readelf", "-V", wsl_so],
        text=True,
    )
    import re
    for m in re.finditer(r"GLIBC_2\.(\d+)", ver):
        if int(m.group(1)) > 13:
            raise ValueError(f"libnx1_burst_qd2.so requires incompatible glibc symbol {m.group(0)}")
    dynsym = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-readelf", "-W", "-s", wsl_so],
        text=True,
    )
    for req_sym in ("chunk_size", "_ZN7DscJPEG14getWriteBufferEv",
                    "_ZN14DscFileHandler7operateEP13tImage_buffer",
                    "_ZN14ImageGenerator14runFromCaptureEv",
                    "_ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo",
                    "open64", "close", "mmap64", "munmap", "sem_init", "sync"):
        if req_sym not in dynsym:
            raise ValueError(f"libnx1_burst_qd2.so missing required exported symbol {req_sym}")

    image = so_path.read_bytes()
    if image[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", image, 16) != (3, 40):
        raise ValueError("libnx1_burst_qd2.so is not little-endian ET_DYN EM_ARM ELF32")
    return image


def compile_app_cave_r80(out_dir: Path) -> tuple[bytes, dict[str, int]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ld_path = out_dir / "r80_app_cave.ld"
    ld_path.write_text(
        f"SECTIONS {{\n"
        f"  .r71_cave {APP_CAVE_VA:#x} : {{ *(.r71_cave) }}\n"
        f"  /DISCARD/ : {{ *(.ARM.*) *(.comment) *(.note*) *(.eh_frame*) }}\n"
        f"}}\n",
        encoding="utf-8",
        newline="\n",
    )
    obj_path = out_dir / "r80_app_cave.o"
    elf_path = out_dir / "r80_app_cave.elf"
    bin_path = out_dir / "r80_app_cave.bin"
    cmd = (
        f"arm-linux-gnueabihf-as -march=armv7-a '{_wsl_path(BIAS_DIR / 'r80_app_cave.S')}' "
        f"-o '{_wsl_path(obj_path)}' && "
        f"arm-linux-gnueabihf-ld -T '{_wsl_path(ld_path)}' -e r71_post_ctor "
        f"'{_wsl_path(obj_path)}' -o '{_wsl_path(elf_path)}' && "
        f"arm-linux-gnueabihf-objcopy -O binary -j .r71_cave '{_wsl_path(elf_path)}' '{_wsl_path(bin_path)}'"
    )
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "sh", "-eu", "-c", cmd], check=True)

    nm_out = subprocess.check_output(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-nm", "-n", _wsl_path(elf_path)],
        text=True,
    )
    syms: dict[str, int] = {}
    for line in nm_out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            syms[parts[2]] = int(parts[0], 16)
    raw = bin_path.read_bytes()
    if not (0 < len(raw) <= APP_CAVE_SIZE):
        raise ValueError(f"r80_app_cave size {len(raw)} exceeds {APP_CAVE_SIZE}")
    return raw, syms


def patch_rtos(r78_rtos: bytes, code_bin: bytes, syms: dict[str, int]) -> tuple[bytes, dict]:
    if sha256_bytes(r78_rtos) != R78_RTOS_SHA:
        raise ValueError(f"R78 RTOS SHA mismatch: {sha256_bytes(r78_rtos)} != {R78_RTOS_SHA}")

    buf = bytearray(r78_rtos)
    code_off = CODE_VA - RTOS_BASE_VA
    code_lim = CODE_LIMIT - RTOS_BASE_VA
    mbox_off = MAILBOX_VA - RTOS_BASE_VA
    mbox_lim = mbox_off + MAILBOX_SIZE

    buf[code_off:code_off + len(code_bin)] = code_bin
    buf[code_off + len(code_bin):code_lim] = b"\x00" * (code_lim - (code_off + len(code_bin)))
    buf[mbox_off:mbox_lim] = b"\x00" * MAILBOX_SIZE

    hook_meta = {}
    hook_sites = []
    for off, exp_word, sym_name, label in RTOS_HOOKS:
        got = struct.unpack_from("<I", buf, off)[0]
        if got != exp_word:
            raise ValueError(f"RTOS preimage mismatch at {RTOS_BASE_VA + off:#x} ({label}): {got:#x} != {exp_word:#x}")
        buf[off:off + 4] = _arm_branch_va(RTOS_BASE_VA + off, syms[sym_name], link=True)
        hook_site = {"va": hex(RTOS_BASE_VA + off), "target": hex(syms[sym_name]), "label": label}
        hook_meta[sym_name] = hook_site
        hook_sites.append({**hook_site, "symbol": sym_name})

    inline_meta = {}
    for va, exp_word, new_word, name, note in RTOS_INLINE_PATCHES:
        off = va - RTOS_BASE_VA
        got = struct.unpack_from("<I", buf, off)[0]
        if got != exp_word:
            raise ValueError(f"RTOS inline preimage mismatch at {va:#x} ({name}): {got:#x} != {exp_word:#x}")
        struct.pack_into("<I", buf, off, new_word)
        inline_meta[name] = {
            "va": hex(va),
            "old_word": f"0x{exp_word:08x}",
            "new_word": f"0x{new_word:08x}",
            "note": note,
        }

    out = bytes(buf)
    return out, {
        "base_rtos_sha256": R78_RTOS_SHA,
        "new_rtos_sha256": sha256_bytes(out),
        "code_va": hex(CODE_VA),
        "code_bytes": len(code_bin),
        "code_limit": hex(CODE_LIMIT),
        "mailbox_va": hex(MAILBOX_VA),
        "mailbox_bytes": MAILBOX_SIZE,
        "hooks": hook_meta,
        "hook_sites": hook_sites,
        "inline_patches": inline_meta,
    }


def patch_di_camera_app_r80(r78_app: bytes, out_dir: Path) -> tuple[bytes, dict]:
    if sha256_bytes(r78_app) != R78_APP_SHA:
        raise ValueError(f"R78 di-camera-app SHA mismatch: {sha256_bytes(r78_app)} != {R78_APP_SHA}")

    cave_code, syms = compile_app_cave_r80(out_dir)
    out = bytearray(r78_app)

    # Replace 32 KiB RX cave @ 0x4ca000..0x4d2000 (VA 0x4d2000..0x4da000)
    out[APP_CAVE_FILE_OFF:APP_CAVE_FILE_OFF + len(cave_code)] = cave_code
    out[APP_CAVE_FILE_OFF + len(cave_code):APP_CAVE_FILE_OFF + APP_CAVE_SIZE] = (
        b"\x00" * (APP_CAVE_SIZE - len(cave_code))
    )

    # Extend RW PT_LOAD memsz 0x184200 -> 0x184c00 (.bss ends at 0x65ec00)
    e_phoff = struct.unpack_from("<I", out, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", out, 42)
    rw_patched = False
    for i in range(e_phnum):
        po = e_phoff + i * e_phentsize
        p_type, _p_off, p_vaddr, _paddr, _pfs, p_memsz, _fl, _al = struct.unpack_from("<8I", out, po)
        if p_type == 1 and p_vaddr == 0x4DA000:
            if p_memsz != 0x00184200:
                raise ValueError(f"Unexpected R78 RW PT_LOAD memsz: {p_memsz:#x}")
            struct.pack_into("<I", out, po + 20, 0x00184C00)
            rw_patched = True
            break
    if not rw_patched:
        raise ValueError("RW PT_LOAD 0x4da000 not found in di-camera-app")

    # Extend .bss sh_size 0x129388 -> 0x129d88 (+0xa00) and update 4 _end literals 0x65e200 -> 0x65ec00
    bss_sh_off = 0x5253C8 + APP_CAVE_SIZE
    if struct.unpack_from("<I", out, bss_sh_off)[0] != 0x00129388:
        raise ValueError(f"Unexpected R78 .bss sh_size: {struct.unpack_from('<I', out, bss_sh_off)[0]:#x}")
    struct.pack_into("<I", out, bss_sh_off, 0x00129D88)
    for eo in (0x1E390, 0x31640, 0x34600, 0x4D9F0):
        if struct.unpack_from("<I", out, eo)[0] != 0x0065E200:
            raise ValueError(f"Unexpected R78 _end literal at {eo:#x}")
        struct.pack_into("<I", out, eo, 0x0065EC00)

    # Patch all 29 RX hooks (26 existing R78 + 3 new R80)
    for va, exp_word, sym_name, link, cond in APP_HOOKS:
        off = va - 0x8000
        got = struct.unpack_from("<I", out, off)[0]
        if got != exp_word:
            raise ValueError(f"di-camera-app preimage mismatch at {va:#x} ({sym_name}): {got:#x} != {exp_word:#x}")
        out[off:off + 4] = _arm_branch_va(va, syms[sym_name], link=link, cond=cond)

    # Apply surgical inline RX patches (e.g., zh_CN region unlock in isVisibleLanguage)
    inline_meta = {}
    for va, exp_word, new_word, name, note in APP_INLINE_PATCHES:
        off = va - 0x8000
        got = struct.unpack_from("<I", out, off)[0]
        if got != exp_word:
            raise ValueError(f"di-camera-app inline preimage mismatch at {va:#x} ({name}): {got:#x} != {exp_word:#x}")
        struct.pack_into("<I", out, off, new_word)
        inline_meta[name] = {
            "va": hex(va),
            "file_off": hex(off),
            "old_word": f"0x{exp_word:08x}",
            "new_word": f"0x{new_word:08x}",
            "note": note,
        }

    build_id = _refresh_gnu_build_id(out, 0x178)
    res = bytes(out)
    return res, {
        "base_r78_app_sha256": R78_APP_SHA,
        "patched_sha256": sha256_bytes(res),
        "bytes": len(res),
        "gnu_build_id": build_id,
        "rx_cave_used_bytes": len(cave_code),
        "rx_cave_limit_bytes": APP_CAVE_SIZE,
        "bss_end_va": "0x65ec00",
        "inline_patches": inline_meta,
        "r80_syms": {
            k: hex(syms[k]) for k in (
                "r71_post_ctor", "r80_ui_get_value", "r71_get_default_enable", "r71_get_enable",
                "r71_setup_ok_hook", "r75_d1_expand_hook", "r75_d2_click_hook",
                "r80_hdmi_d1_ok_hook", "r80_hdmi_d2_ok_hook", "r71_gui_set_sys_hook",
                "r73_is_common_confirm", "r73_confirm_5ee_hook", "r73_common_confirm_resp",
                "r80_bias_apply_start_idle", "r71_pm_worker", "r71_pm_finish_idle",
                "r93_status_lcd_start_hook",
            )
        },
    }


def build_locale_squash_r80(source_root: Path, work_dir: Path, src_squash: Path) -> tuple[Path, dict]:
    """Rebuild usr_share_locale.squash on top of R78, appending the R80 zh_CN & en entries."""
    rel = source_root / UNIFIED
    sys.path[:0] = [str(rel), str(source_root / "fw-142-slog-package")]
    from nx142 import locale as locmod, mo

    work_dir.mkdir(parents=True, exist_ok=True)
    header = src_squash.open("rb").read(96)
    if header[:4] != b"hsqs" or struct.unpack_from("<H", header, 0x14)[0] != 3:
        raise ValueError("Expected LZO SquashFS")
    created, block = struct.unpack_from("<2I", header, 8)

    orig_pf = work_dir / "r78.pseudo"
    locmod._run(["unsquashfs", "-no-progress", "-pf", str(orig_pf), str(src_squash)])
    data, pseudo, entries, attrs = locmod._pseudo(orig_pf)

    catalogs = {}
    replacements = {}
    for loc, name in locmod.TARGETS.items():
        raw_mo = locmod._run(["unsquashfs", "-cat", str(src_squash), name])
        old = mo.parse(raw_mo)
        if any(k in old for k in R80_LOCALE_ROWS[loc]):
            raise ValueError(f"R80 msgid already exists in {loc}")
        rebuilt = mo.encode({**old, **R80_LOCALE_ROWS[loc]})
        new = mo.parse(rebuilt)
        dst_mo = work_dir / f"{loc}.di-camera-app.mo"
        dst_mo.write_bytes(rebuilt)
        replacements[name] = dst_mo
        catalogs[loc] = {
            "r78_entries": len(old),
            "r80_entries": len(new),
            "all_old_pairs_identical": all(new[k] == v for k, v in old.items()),
            "sha256": sha256_bytes(rebuilt),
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

    mod_pf = work_dir / "r80.pseudo"
    at = data.find(locmod.MARKER)
    with mod_pf.open("wb") as stream:
        stream.write(b"\n".join(patched) + b"\n" + locmod.MARKER)
        stream.write(data[at + len(locmod.MARKER):])

    empty = work_dir / "empty"
    empty.mkdir(exist_ok=True)
    result = work_dir / "usr_share_locale.r80.squash"
    root_time, root_mode, root_uid, root_gid = entries["/"]["metadata"]
    locmod._run([
        "mksquashfs", str(empty), str(result), "-pf", str(mod_pf), "-noappend", "-no-progress",
        "-processors", "1", "-comp", "lzo", "-b", str(block), "-mkfs-time", str(created),
        "-root-time", root_time, "-root-mode", root_mode, "-root-uid", root_uid, "-root-gid", root_gid,
    ])

    ver_pf = work_dir / "r80_ver.pseudo"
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
        "sha256": sha256_file(result),
        "r80_rows_sha256": _locale_rows_sha256(),
        "bytes": result.stat().st_size,
        "inode_count": len(entries),
        "catalogs": catalogs,
    }


def _check_output_dir(out_dir: Path, source_root: Path, r78_dir: Path) -> None:
    destination = out_dir.resolve()
    for protected in (r78_dir, source_root, WORKTREE):
        root = protected.resolve()
        if destination.is_relative_to(root):
            raise ValueError(f"--out-dir {destination} must be outside protected directory {root}")


def stage_rootfs_in_wsl(source_root: Path, r78_dir: Path, out_dir: Path) -> None:
    """Update R78 entry 7 in /dev/shm with R80 di-camera-app, locales, nx1-bias-daemon & service."""
    _check_output_dir(out_dir, source_root, r78_dir)
    rel = source_root / UNIFIED
    sys.path[:0] = [str(rel), str(source_root / "fw-142-slog-package")]
    from nx142 import rootfs, slp

    r78_pkg = r78_dir / "nx1-unified-r78-15d989a1.bin"
    r78_stage = json.loads((r78_dir / "rootfs-r78-stage.json").read_text(encoding="utf-8"))
    exp_r78_e7_sha = r78_stage["entry7_sha256"]
    if exp_r78_e7_sha != R78_ENTRY7_SHA:
        raise ValueError(f"Unexpected R78 entry7 SHA: {exp_r78_e7_sha} != {R78_ENTRY7_SHA}")

    daemon_bin = out_dir / "nx1-bias-daemon"
    app_bin = out_dir / "di-camera-app"
    uhs2_ko = out_dir / "nx1_uhs2_unlock.ko"
    exfat_ko = out_dir / "nx1_exfat_fast.ko"
    burst_ext_ko = out_dir / "nx1_burst_ext.ko"
    qd2_so = out_dir / "libnx1_burst_qd2.so"
    if not (r78_pkg.is_file() and daemon_bin.is_file() and app_bin.is_file()
            and uhs2_ko.is_file() and exfat_ko.is_file() and burst_ext_ko.is_file() and qd2_so.is_file()):
        raise ValueError("Missing R78 package, daemon, app, .ko modules, or libnx1_burst_qd2.so; run image step first")

    shm = Path(tempfile.mkdtemp(prefix=f"nx1-{RELEASE}-", dir="/dev/shm"))
    try:
        info = slp.inspect(r78_pkg)
        e7 = info["entries"][6]
        src_lzop = shm / "r78_entry7.bin"
        with r78_pkg.open("rb") as f, src_lzop.open("wb") as out_f:
            f.seek(e7["offset"])
            rem = e7["size"]
            while rem:
                chunk = f.read(min(rem, 1 << 20))
                if not chunk:
                    raise ValueError("Truncated R78 entry 7")
                out_f.write(chunk)
                rem -= len(chunk)
        if sha256_file(src_lzop) != exp_r78_e7_sha:
            raise ValueError(f"Extracted R78 entry 7 SHA mismatch: {sha256_file(src_lzop)} != {exp_r78_e7_sha}")

        raw = shm / "rootfs.img"
        rootfs.decode(src_lzop, raw)
        baseline = rootfs.fsck(raw, shm / "baseline-e2fsck.log")
        if baseline["exit_code"] != 0:
            raise ValueError("Baseline R78 e2fsck failed: " + baseline["output"])

        with raw.open("rb") as f:
            f.seek(1024)
            superblock = f.read(1024)

        app_path = "/usr/apps/com.samsung.di-camera-app/bin/di-camera-app"
        locale_path = "/usr/share/usr_share_locale.squash"
        pixel_map_path = "/usr/bin/nx1-pixel-map.sh"
        version_path = "/etc/version.info"

        def inode_identity(fs: rootfs.Ext4, path: str) -> tuple[int, int, int, int, str | None]:
            ino, meta = fs.inode(path)
            fields = rootfs.inode_fields(meta)
            return ino, fields["mode"], fields["uid"], fields["gid"], fields["smack64"]

        fs_ro = rootfs.Ext4(raw, writable=False)
        try:
            baseline_inodes = {
                path: inode_identity(fs_ro, path)
                for path in (app_path, locale_path, pixel_map_path, version_path)
            }
            for path in (app_path, pixel_map_path, version_path):
                if baseline_inodes[path][2:] != (0, 0, "_"):
                    raise ValueError(f"Unexpected R78 inode uid/gid/SMACK64 for {path}")
            if baseline_inodes[pixel_map_path][1] != 0o100755:
                raise ValueError(f"Unexpected R78 inode mode for {pixel_map_path}")

            old_ver = fs_ro.read(version_path)
            if old_ver != b"1.42\nNX1\nNX1GLU0APD1\nDSP_NX1GLU0APD1_SR1\nECEC865\n":
                raise ValueError("Unexpected R78 /etc/version.info contents")
            new_ver = FW_VERSION.encode("ascii") + b"\n" + old_ver[5:]

            r78_loc_bytes = fs_ro.read(locale_path)
            r78_loc_sha = sha256_bytes(r78_loc_bytes)
        finally:
            fs_ro.close()

        r78_loc_path = shm / "r78_locale.squash"
        r78_loc_path.write_bytes(r78_loc_bytes)
        r80_loc_path, locale_report = build_locale_squash_r80(source_root, shm / "locale_r80", r78_loc_path)
        r80_loc_bytes = r80_loc_path.read_bytes()
        shutil.copyfile(r80_loc_path, out_dir / "usr_share_locale.r80.squash")

        new_app_bytes = app_bin.read_bytes()
        noise_cal_src = BIAS_DIR / "nx1-noise-cal.sh"
        noise_cal_bytes = noise_cal_src.read_bytes().replace(b"\r\n", b"\n")
        if b"\r" in noise_cal_bytes or not noise_cal_bytes.startswith(b"#!/bin/sh\n"):
            raise ValueError("nx1-noise-cal.sh must be clean LF shell script starting with #!/bin/sh")
        fs = rootfs.Ext4(raw, writable=True)
        try:
            fw_path = "/usr/lib/libfirmware-upgrade.so"
            _, fw_meta = fs.inode(fw_path)
            fw_link = rootfs.inode_fields(fw_meta)["fast_link"]
            if fw_link:
                fw_path = "/usr/lib/" + fw_link
            (out_dir / "libfirmware-upgrade.so").write_bytes(fs.read(fw_path))

            for target_path, exp_old_sha, new_bytes in (
                (app_path, R78_APP_SHA, new_app_bytes),
                (locale_path, r78_loc_sha, r80_loc_bytes),
            ):
                got_old = sha256_bytes(fs.read(target_path))
                if got_old != exp_old_sha:
                    raise ValueError(f"Pre-edit SHA mismatch for {target_path}: {got_old} != {exp_old_sha}")
                fs.write(target_path, new_bytes)

            old_pm = fs.read(pixel_map_path)
            if not old_pm.startswith(b"#!/bin/sh\n"):
                raise ValueError("Unexpected pre-edit /usr/bin/nx1-pixel-map.sh in R78 rootfs")
            fs.write(pixel_map_path, noise_cal_bytes)
            fs.write(version_path, new_ver)
        finally:
            fs.close()

        # Install daemon, kernel modules, udev noop rule, libnx1_burst_qd2.so & systemd units/drop-in via debugfs
        unit_staged = shm / "nx1-bias-daemon.service"
        unit_staged.write_bytes(BIAS_UNIT_BYTES)
        bin_staged = shm / "nx1-bias-daemon"
        shutil.copyfile(daemon_bin, bin_staged)
        uhs2_unit_staged = shm / "nx1-uhs2-unlock.service"
        uhs2_unit_staged.write_bytes(UHS2_UNIT_BYTES)
        uhs2_ko_staged = shm / "nx1_uhs2_unlock.ko"
        shutil.copyfile(uhs2_ko, uhs2_ko_staged)
        exfat_ko_staged = shm / "nx1_exfat_fast.ko"
        burst_ext_ko_staged = shm / "nx1_burst_ext.ko"
        shutil.copyfile(burst_ext_ko, burst_ext_ko_staged)
        shutil.copyfile(exfat_ko, exfat_ko_staged)
        udev_noop_staged = shm / "60-nx1-sd-noop.rules"
        udev_noop_staged.write_bytes(UDEV_NOOP_BYTES)
        qd2_so_staged = shm / "libnx1_burst_qd2.so"
        shutil.copyfile(qd2_so, qd2_so_staged)
        dropin_staged = shm / "10-nx1-burst-qd2.conf"
        dropin_staged.write_bytes(CAMERA_DROPIN_BYTES)

        ts = "20160404142222"
        dbg_script = "\n".join([
            "cd /usr/bin",
            f"write {bin_staged} nx1-bias-daemon",
            "set_inode_field nx1-bias-daemon mode 0100755",
            "set_inode_field nx1-bias-daemon uid 0",
            "set_inode_field nx1-bias-daemon gid 0",
            "set_inode_field nx1-bias-daemon extra_isize 28",
            f"set_inode_field nx1-bias-daemon ctime {ts}",
            f"set_inode_field nx1-bias-daemon mtime {ts}",
            f"set_inode_field nx1-bias-daemon atime {ts}",
            f"set_inode_field nx1-bias-daemon crtime {ts}",
            "ea_set nx1-bias-daemon security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib",
            f"write {qd2_so_staged} libnx1_burst_qd2.so",
            "set_inode_field libnx1_burst_qd2.so mode 0100755",
            "set_inode_field libnx1_burst_qd2.so uid 0",
            "set_inode_field libnx1_burst_qd2.so gid 0",
            "set_inode_field libnx1_burst_qd2.so extra_isize 28",
            f"set_inode_field libnx1_burst_qd2.so ctime {ts}",
            f"set_inode_field libnx1_burst_qd2.so mtime {ts}",
            f"set_inode_field libnx1_burst_qd2.so atime {ts}",
            f"set_inode_field libnx1_burst_qd2.so crtime {ts}",
            "ea_set libnx1_burst_qd2.so security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib/udev/rules.d",
            f"write {udev_noop_staged} 60-nx1-sd-noop.rules",
            "set_inode_field 60-nx1-sd-noop.rules mode 0100644",
            "set_inode_field 60-nx1-sd-noop.rules uid 0",
            "set_inode_field 60-nx1-sd-noop.rules gid 0",
            "set_inode_field 60-nx1-sd-noop.rules extra_isize 28",
            f"set_inode_field 60-nx1-sd-noop.rules ctime {ts}",
            f"set_inode_field 60-nx1-sd-noop.rules mtime {ts}",
            f"set_inode_field 60-nx1-sd-noop.rules atime {ts}",
            f"set_inode_field 60-nx1-sd-noop.rules crtime {ts}",
            "ea_set 60-nx1-sd-noop.rules security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /lib/modules/3.5.0",
            f"write {uhs2_ko_staged} nx1_uhs2_unlock.ko",
            "set_inode_field nx1_uhs2_unlock.ko mode 0100644",
            "set_inode_field nx1_uhs2_unlock.ko uid 0",
            "set_inode_field nx1_uhs2_unlock.ko gid 0",
            "set_inode_field nx1_uhs2_unlock.ko extra_isize 28",
            f"set_inode_field nx1_uhs2_unlock.ko ctime {ts}",
            f"set_inode_field nx1_uhs2_unlock.ko mtime {ts}",
            f"set_inode_field nx1_uhs2_unlock.ko atime {ts}",
            f"set_inode_field nx1_uhs2_unlock.ko crtime {ts}",
            "ea_set nx1_uhs2_unlock.ko security.SMACK64 _",
            f"write {exfat_ko_staged} nx1_exfat_fast.ko",
            "set_inode_field nx1_exfat_fast.ko mode 0100644",
            "set_inode_field nx1_exfat_fast.ko uid 0",
            "set_inode_field nx1_exfat_fast.ko gid 0",
            "set_inode_field nx1_exfat_fast.ko extra_isize 28",
            f"set_inode_field nx1_exfat_fast.ko ctime {ts}",
            f"set_inode_field nx1_exfat_fast.ko mtime {ts}",
            f"set_inode_field nx1_exfat_fast.ko atime {ts}",
            f"set_inode_field nx1_exfat_fast.ko crtime {ts}",
            "ea_set nx1_exfat_fast.ko security.SMACK64 _",
            f"write {burst_ext_ko_staged} nx1_burst_ext.ko",
            "set_inode_field nx1_burst_ext.ko mode 0100644",
            "set_inode_field nx1_burst_ext.ko uid 0",
            "set_inode_field nx1_burst_ext.ko gid 0",
            "set_inode_field nx1_burst_ext.ko extra_isize 28",
            f"set_inode_field nx1_burst_ext.ko ctime {ts}",
            f"set_inode_field nx1_burst_ext.ko mtime {ts}",
            f"set_inode_field nx1_burst_ext.ko atime {ts}",
            f"set_inode_field nx1_burst_ext.ko crtime {ts}",
            "ea_set nx1_burst_ext.ko security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib/systemd/system",
            f"write {unit_staged} nx1-bias-daemon.service",
            "set_inode_field nx1-bias-daemon.service mode 0100644",
            "set_inode_field nx1-bias-daemon.service uid 0",
            "set_inode_field nx1-bias-daemon.service gid 0",
            "set_inode_field nx1-bias-daemon.service extra_isize 28",
            f"set_inode_field nx1-bias-daemon.service ctime {ts}",
            f"set_inode_field nx1-bias-daemon.service mtime {ts}",
            f"set_inode_field nx1-bias-daemon.service atime {ts}",
            f"set_inode_field nx1-bias-daemon.service crtime {ts}",
            "ea_set nx1-bias-daemon.service security.SMACK64 _",
            f"write {uhs2_unit_staged} nx1-uhs2-unlock.service",
            "set_inode_field nx1-uhs2-unlock.service mode 0100644",
            "set_inode_field nx1-uhs2-unlock.service uid 0",
            "set_inode_field nx1-uhs2-unlock.service gid 0",
            "set_inode_field nx1-uhs2-unlock.service extra_isize 28",
            f"set_inode_field nx1-uhs2-unlock.service ctime {ts}",
            f"set_inode_field nx1-uhs2-unlock.service mtime {ts}",
            f"set_inode_field nx1-uhs2-unlock.service atime {ts}",
            f"set_inode_field nx1-uhs2-unlock.service crtime {ts}",
            "ea_set nx1-uhs2-unlock.service security.SMACK64 _",
            "mkdir di-camera-app.service.d",
            "set_inode_field di-camera-app.service.d mode 0040755",
            "set_inode_field di-camera-app.service.d uid 0",
            "set_inode_field di-camera-app.service.d gid 0",
            "set_inode_field di-camera-app.service.d extra_isize 28",
            f"set_inode_field di-camera-app.service.d ctime {ts}",
            f"set_inode_field di-camera-app.service.d mtime {ts}",
            f"set_inode_field di-camera-app.service.d atime {ts}",
            f"set_inode_field di-camera-app.service.d crtime {ts}",
            "ea_set di-camera-app.service.d security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib/systemd/system/di-camera-app.service.d",
            f"write {dropin_staged} 10-nx1-burst-qd2.conf",
            "set_inode_field 10-nx1-burst-qd2.conf mode 0100644",
            "set_inode_field 10-nx1-burst-qd2.conf uid 0",
            "set_inode_field 10-nx1-burst-qd2.conf gid 0",
            "set_inode_field 10-nx1-burst-qd2.conf extra_isize 28",
            f"set_inode_field 10-nx1-burst-qd2.conf ctime {ts}",
            f"set_inode_field 10-nx1-burst-qd2.conf mtime {ts}",
            f"set_inode_field 10-nx1-burst-qd2.conf atime {ts}",
            f"set_inode_field 10-nx1-burst-qd2.conf crtime {ts}",
            "ea_set 10-nx1-burst-qd2.conf security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib/systemd/system/sysinit.target.wants",
            f"symlink nx1-uhs2-unlock.service {UHS2_LINK_TARGET}",
            "set_inode_field nx1-uhs2-unlock.service uid 0",
            "set_inode_field nx1-uhs2-unlock.service gid 0",
            "set_inode_field nx1-uhs2-unlock.service extra_isize 28",
            f"set_inode_field nx1-uhs2-unlock.service ctime {ts}",
            f"set_inode_field nx1-uhs2-unlock.service mtime {ts}",
            f"set_inode_field nx1-uhs2-unlock.service atime {ts}",
            f"set_inode_field nx1-uhs2-unlock.service crtime {ts}",
            "ea_set nx1-uhs2-unlock.service security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib/systemd/system/default.target.wants",
            f"symlink nx1-bias-daemon.service {BIAS_LINK_TARGET}",
            "set_inode_field nx1-bias-daemon.service uid 0",
            "set_inode_field nx1-bias-daemon.service gid 0",
            "set_inode_field nx1-bias-daemon.service extra_isize 28",
            f"set_inode_field nx1-bias-daemon.service ctime {ts}",
            f"set_inode_field nx1-bias-daemon.service mtime {ts}",
            f"set_inode_field nx1-bias-daemon.service atime {ts}",
            f"set_inode_field nx1-bias-daemon.service crtime {ts}",
            "ea_set nx1-bias-daemon.service security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "cd /usr/lib/systemd/system/multi-user.target.wants",
            f"symlink nx1-bias-daemon.service {BIAS_LINK_TARGET}",
            "set_inode_field nx1-bias-daemon.service uid 0",
            "set_inode_field nx1-bias-daemon.service gid 0",
            "set_inode_field nx1-bias-daemon.service extra_isize 28",
            f"set_inode_field nx1-bias-daemon.service ctime {ts}",
            f"set_inode_field nx1-bias-daemon.service mtime {ts}",
            f"set_inode_field nx1-bias-daemon.service atime {ts}",
            f"set_inode_field nx1-bias-daemon.service crtime {ts}",
            "ea_set nx1-bias-daemon.service security.SMACK64 _",
            f"set_inode_field . ctime {ts}",
            f"set_inode_field . mtime {ts}",
            f"set_inode_field . atime {ts}",
            "",
        ])
        dbg_run = subprocess.run(
            ["debugfs", "-w", str(raw)],
            input=dbg_script,
            env=dict(os.environ, TZ="UTC"),
            capture_output=True,
            text=True,
        )
        if dbg_run.returncode != 0 or "error" in (dbg_run.stdout + dbg_run.stderr).lower():
            raise ValueError("debugfs update failed: " + dbg_run.stdout + dbg_run.stderr)

        pre = rootfs.fsck(raw, shm / "pre-finalize.log")
        if pre["exit_code"] != 0 or "warning" in pre["output"].lower() or "error" in pre["output"].lower():
            raise ValueError("Pre-finalize e2fsck failed: " + pre["output"])
        fin = rootfs.fsck(raw, shm / "finalize.log", repair=True)
        if fin["exit_code"] not in (0, 1):
            raise ValueError("Finalize e2fsck failed: " + fin["output"])
        chk = rootfs.fsck(raw, shm / "candidate.log")
        if chk["exit_code"] != 0 or "warning" in chk["output"].lower() or "error" in chk["output"].lower():
            raise ValueError("Candidate e2fsck failed: " + chk["output"])

        # Strict post-write verification
        fs = rootfs.Ext4(raw, writable=False)
        try:
            for path, before in baseline_inodes.items():
                after = inode_identity(fs, path)
                assert after == before, f"Inode metadata changed for {path}: {before!r} -> {after!r}"

            assert fs.read(app_path) == new_app_bytes
            assert fs.read(locale_path) == r80_loc_bytes

            bin_bytes = daemon_bin.read_bytes()
            b_ino, b_meta = fs.inode(BIAS_BIN_PATH)
            b_fld = rootfs.inode_fields(b_meta)
            assert fs.read(BIAS_BIN_PATH) == bin_bytes
            assert b_fld["mode"] == 0o100755 and b_fld["uid"] == b_fld["gid"] == 0 and b_fld["smack64"] == "_"

            u_ino, u_meta = fs.inode(BIAS_SERVICE_PATH)
            u_fld = rootfs.inode_fields(u_meta)
            assert fs.read(BIAS_SERVICE_PATH) == BIAS_UNIT_BYTES
            assert u_fld["mode"] == 0o100644 and u_fld["uid"] == u_fld["gid"] == 0 and u_fld["smack64"] == "_"

            for wp in BIAS_WANTS_PATHS:
                _, w_meta = fs.inode(wp)
                w_fld = rootfs.inode_fields(w_meta)
                assert w_fld["fast_link"] == BIAS_LINK_TARGET
                assert w_fld["uid"] == w_fld["gid"] == 0 and w_fld["smack64"] == "_"

            ko_bytes = uhs2_ko.read_bytes()
            k_ino, k_meta = fs.inode(UHS2_KO_PATH)
            k_fld = rootfs.inode_fields(k_meta)
            assert fs.read(UHS2_KO_PATH) == ko_bytes
            assert k_fld["mode"] == 0o100644 and k_fld["uid"] == k_fld["gid"] == 0 and k_fld["smack64"] == "_"

            exfat_bytes = exfat_ko.read_bytes()
            ef_ino, ef_meta = fs.inode(EXFAT_FAST_KO_PATH)
            ef_fld = rootfs.inode_fields(ef_meta)
            assert fs.read(EXFAT_FAST_KO_PATH) == exfat_bytes
            assert ef_fld["mode"] == 0o100644 and ef_fld["uid"] == ef_fld["gid"] == 0 and ef_fld["smack64"] == "_"

            burst_ext_bytes = burst_ext_ko.read_bytes()
            be_ino, be_meta = fs.inode(BURST_EXT_KO_PATH)
            be_fld = rootfs.inode_fields(be_meta)
            assert fs.read(BURST_EXT_KO_PATH) == burst_ext_bytes
            assert be_fld["mode"] == 0o100644 and be_fld["uid"] == be_fld["gid"] == 0 and be_fld["smack64"] == "_"

            ku_ino, ku_meta = fs.inode(UHS2_SERVICE_PATH)
            ku_fld = rootfs.inode_fields(ku_meta)
            assert fs.read(UHS2_SERVICE_PATH) == UHS2_UNIT_BYTES
            assert ku_fld["mode"] == 0o100644 and ku_fld["uid"] == ku_fld["gid"] == 0 and ku_fld["smack64"] == "_"

            un_ino, un_meta = fs.inode(UDEV_NOOP_PATH)
            un_fld = rootfs.inode_fields(un_meta)
            assert fs.read(UDEV_NOOP_PATH) == UDEV_NOOP_BYTES
            assert un_fld["mode"] == 0o100644 and un_fld["uid"] == un_fld["gid"] == 0 and un_fld["smack64"] == "_"

            qd2_bytes = qd2_so.read_bytes()
            q_ino, q_meta = fs.inode(BURST_QD2_SO_PATH)
            q_fld = rootfs.inode_fields(q_meta)
            assert fs.read(BURST_QD2_SO_PATH) == qd2_bytes
            assert q_fld["mode"] == 0o100755 and q_fld["uid"] == q_fld["gid"] == 0 and q_fld["smack64"] == "_"

            dd_ino, dd_meta = fs.inode(CAMERA_DROPIN_DIR)
            dd_fld = rootfs.inode_fields(dd_meta)
            assert dd_fld["mode"] == 0o040755 and dd_fld["uid"] == dd_fld["gid"] == 0 and dd_fld["smack64"] == "_"

            dc_ino, dc_meta = fs.inode(CAMERA_DROPIN_PATH)
            dc_fld = rootfs.inode_fields(dc_meta)
            assert fs.read(CAMERA_DROPIN_PATH) == CAMERA_DROPIN_BYTES
            assert dc_fld["mode"] == 0o100644 and dc_fld["uid"] == dc_fld["gid"] == 0 and dc_fld["smack64"] == "_", f"dc_fld={dc_fld!r}"

            for wp in UHS2_WANTS_PATHS:
                _, w_meta = fs.inode(wp)
                w_fld = rootfs.inode_fields(w_meta)
                assert w_fld["fast_link"] == UHS2_LINK_TARGET
                assert w_fld["uid"] == w_fld["gid"] == 0 and w_fld["smack64"] == "_"

            # Confirm stock systemd units untouched and combined /usr/bin/nx1-pixel-map.sh verified
            for spath, ssha in rootfs.STOCK_SYSTEMD_UNITS.items():
                assert sha256_bytes(fs.read(spath)) == ssha
            assert fs.read(pixel_map_path) == noise_cal_bytes

            verified_ver = fs.read(version_path)
            assert verified_ver == new_ver and len(verified_ver) == 49
            assert verified_ver.splitlines()[0] == FW_VERSION.encode("ascii")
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
        if sha256_file(rt_raw) != sha256_file(raw):
            raise ValueError("LZOP round-trip decode mismatch")

        entry7_out = out_dir / f"07_p07.unified-{RELEASE}.bin"
        shutil.copyfile(packed, entry7_out)
        stage_info = {
            "fw_version": FW_VERSION,
            "version_info_sha256": sha256_bytes(new_ver),
            "entry7": entry7_out.name,
            "entry7_bytes": entry7_out.stat().st_size,
            "entry7_sha256": sha256_file(entry7_out),
            "changed_lzop_blocks": changed_blocks,
            "di_camera_app_sha256": sha256_bytes(new_app_bytes),
            "locale": locale_report,
            "daemon_inode": b_ino,
            "daemon_sha256": sha256_bytes(bin_bytes),
            "daemon_bytes": len(bin_bytes),
            "service_inode": u_ino,
            "service_sha256": sha256_bytes(BIAS_UNIT_BYTES),
            "uhs2_ko_inode": k_ino,
            "uhs2_ko_sha256": sha256_bytes(ko_bytes),
            "uhs2_ko_bytes": len(ko_bytes),
            "exfat_fast_ko_inode": ef_ino,
            "exfat_fast_ko_sha256": sha256_bytes(exfat_bytes),
            "exfat_fast_ko_bytes": len(exfat_bytes),
            "burst_ext_ko_inode": be_ino,
            "burst_ext_ko_sha256": sha256_bytes(burst_ext_bytes),
            "burst_ext_ko_bytes": len(burst_ext_bytes),
            "uhs2_service_inode": ku_ino,
            "uhs2_service_sha256": sha256_bytes(UHS2_UNIT_BYTES),
            "udev_noop_inode": un_ino,
            "udev_noop_sha256": sha256_bytes(UDEV_NOOP_BYTES),
            "burst_qd2_so_inode": q_ino,
            "burst_qd2_so_sha256": sha256_bytes(qd2_bytes),
            "burst_qd2_so_bytes": len(qd2_bytes),
            "camera_dropin_dir_inode": dd_ino,
            "camera_dropin_inode": dc_ino,
            "camera_dropin_sha256": sha256_bytes(CAMERA_DROPIN_BYTES),
            "nx1_pixel_map_sha256": sha256_bytes(noise_cal_bytes),
            "nx1_pixel_map_bytes": len(noise_cal_bytes),
        }
        (out_dir / f"rootfs-{RELEASE}-stage.json").write_text(json.dumps(stage_info, indent=2), encoding="utf-8")
    finally:
        shutil.rmtree(shm, ignore_errors=True)


def repack_slp_to_143(base_pkg: Path, replacements: dict[int, Path], output: Path, *,
                      expected_base_sha: str, target_version: str = FW_VERSION) -> dict:
    from nx142 import slp

    base = slp.inspect(base_pkg)
    assert base["sha256"] == expected_base_sha, "Unexpected base SLP SHA-256"
    assert base["version"] == "1.42", "Repack source must be v1.42"
    assert all(type(number) is int and number in (6, 7) for number in replacements), "Only SLP entries 6 and 7 may be replaced"
    input_paths = {path.resolve() for path in (base_pkg, *replacements.values())}
    if output.resolve() in input_paths:
        raise ValueError("SLP output must not overwrite an input")

    identities = {number: slp._file_identity(path) for number, path in replacements.items()}
    base_header = bytes.fromhex(base["header_hex"])
    header = bytearray(base_header)
    version_field = target_version.encode("ascii").ljust(8, b"\x00")
    if len(version_field) != 8:
        raise ValueError("SLP version field exceeds 8 bytes")
    header[4:12] = version_field
    cursor = slp.HEADER_SIZE
    for entry in base["entries"]:
        number = entry["number"]
        size, crc = identities[number][:2] if number in identities else (entry["size"], entry["crc32"])
        if cursor + size > 0xFFFFFFFF:
            raise ValueError("SLP offset overflow")
        struct.pack_into("<3I", header, 0x40 + (number - 1) * 24, size, crc, cursor)
        cursor += size

    output.unlink(missing_ok=True)
    created = False
    try:
        with base_pkg.open("rb") as original, output.open("xb") as target:
            created = True
            target.write(header)
            for entry in base["entries"]:
                number = entry["number"]
                if number in replacements:
                    source_context = replacements[number].open("rb")
                    remaining = identities[number][0]
                else:
                    original.seek(entry["offset"])
                    source_context = nullcontext(original)
                    remaining = entry["size"]
                with source_context as source:
                    while remaining:
                        chunk = source.read(min(remaining, 1 << 20))
                        if not chunk:
                            raise ValueError(f"SLP input for entry {number} was truncated during repack")
                        target.write(chunk)
                        remaining -= len(chunk)
                    if number in replacements and source.read(1):
                        raise ValueError(f"SLP replacement for entry {number} grew during repack")
            target.flush()
            os.fsync(target.fileno())

        cand = slp.inspect(output)
        assert cand["version"] == target_version, "Unexpected candidate SLP version"
        cand_header = bytes.fromhex(cand["header_hex"])
        assert cand_header[:4] + cand_header[12:0x40] == base_header[:4] + base_header[12:0x40], "Unapproved fixed SLP header edit"
        for before, after in zip(base["entries"], cand["entries"]):
            number = before["number"]
            assert all(before[key] == after[key] for key in ("number", "flags", "name_hex")), f"SLP entry {number} identity changed"
            if number in identities:
                assert after["sha256"] == identities[number][2], f"SLP replacement {number} changed during repack"
            else:
                assert all(before[key] == after[key] for key in ("size", "crc32", "sha256")), f"Unrelated SLP entry {number} changed"
        return cand
    except BaseException:
        if created:
            output.unlink(missing_ok=True)
        raise


def run_qemu_updater_validator_143(slp_path: Path, *, build_dir: Path, release: str) -> dict:
    wsl = ["wsl", "-d", "Ubuntu-24.04", "--exec"]
    probe_src = _wsl_path(BIAS_DIR / "probe_package_143.c")
    probe_bin = f"/dev/shm/probe_package_143_{release}.arm"
    try:
        compile_run = subprocess.run(
            [*wsl, "arm-linux-gnueabihf-gcc", "-O2", "-static", probe_src, "-o", probe_bin],
            capture_output=True, text=False,
        )
        if compile_run.returncode != 0:
            raise RuntimeError(f"ARM updater validator compile failed (exit {compile_run.returncode}):\n"
                               + compile_run.stderr.decode("utf-8", errors="replace"))
        run = subprocess.run(
            [
                *wsl, "qemu-arm", probe_bin, _wsl_path(slp_path),
                _wsl_path(build_dir / "libfirmware-upgrade.so"), _wsl_path(build_dir / "di-camera-app"),
            ],
            capture_output=True, text=False,
        )
        if run.returncode != 0:
            raise RuntimeError(f"QEMU updater validator failed (exit {run.returncode}):\n"
                               + run.stderr.decode("utf-8", errors="replace"))
        res = json.loads(run.stdout.decode("utf-8"))
    finally:
        with suppress(Exception):
            subprocess.run([*wsl, "rm", "-f", "--", probe_bin], capture_output=True, text=False, check=False)

    assert res["fw_version"] == FW_VERSION
    assert res["ui_common_menu_branch_passed"] is True
    assert all(res[key] is True for key in (
        "native_fw_validate_passed", "native_crc_all_entries", "ui_body_rule_passed",
        "upgrade_from_141_passed", "upgrade_from_142_passed", "same_version_143_passed",
        "higher_version_144_rejected", "actual_ui_function_executed", "wrong_project_rejected",
        "downgrade_rejected", "system_commands_blocked",
    ))
    assert res["real_dynamic_loader_executed"] is False and res["flash_entry_invoked"] is False
    return res


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_root", type=Path)
    parser.add_argument("step", choices=("image", "stage-rootfs", "package"))
    parser.add_argument("--r78-dir", type=Path, default=R78_DIR_DEFAULT)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Do not run with -O")

    source_root = args.source_root.resolve()
    r78_dir = args.r78_dir.resolve()
    out_dir = args.out_dir.resolve()
    _check_output_dir(out_dir, source_root, r78_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.step == "stage-rootfs":
        stage_rootfs_in_wsl(source_root, r78_dir, out_dir)
        return

    rel = source_root / UNIFIED
    sys.path[:0] = [str(rel), str(source_root / "fw-142-slog-package")]
    from nx142 import slp

    code_bin, rtos_syms = compile_rtos_bias(out_dir)
    daemon_bytes = compile_linux_daemon(out_dir)
    uhs2_ko_bytes = compile_uhs2_unlock_ko(source_root, out_dir)
    exfat_ko_bytes = compile_exfat_fast_ko(source_root, out_dir)
    burst_ext_ko_bytes = compile_burst_ext_ko(source_root, out_dir)
    qd2_so_bytes = compile_burst_qd2_so(source_root, out_dir)
    r78_rtos = (r78_dir / "unified-rtos.bin").read_bytes()
    new_rtos, rtos_meta = patch_rtos(r78_rtos, code_bin, rtos_syms)

    r78_app = (r78_dir / "di-camera-app").read_bytes()
    new_app, app_meta = patch_di_camera_app_r80(r78_app, out_dir)

    rtos_out = out_dir / "unified-rtos.bin"
    app_out = out_dir / "di-camera-app"
    if args.step == "image":
        rtos_out.write_bytes(new_rtos)
        app_out.write_bytes(new_app)
        manifest = {
            "release": RELEASE,
            "fw_version": FW_VERSION,
            "base_r78_dir": str(r78_dir),
            "rtos": rtos_meta,
            "di_camera_app": app_meta,
            "daemon_bytes": len(daemon_bytes),
            "daemon_sha256": sha256_bytes(daemon_bytes),
            "uhs2_ko_bytes": len(uhs2_ko_bytes),
            "uhs2_ko_sha256": sha256_bytes(uhs2_ko_bytes),
            "exfat_fast_ko_bytes": len(exfat_ko_bytes),
            "exfat_fast_ko_sha256": sha256_bytes(exfat_ko_bytes),
            "burst_ext_ko_bytes": len(burst_ext_ko_bytes),
            "burst_ext_ko_sha256": sha256_bytes(burst_ext_ko_bytes),
            "burst_qd2_so_bytes": len(qd2_so_bytes),
            "burst_qd2_so_sha256": sha256_bytes(qd2_so_bytes),
        }
        (out_dir / f"{RELEASE}-image-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps(manifest, indent=2))
        return

    # Package step
    entry7_path = out_dir / f"07_p07.unified-{RELEASE}.bin"
    updater = out_dir / "libfirmware-upgrade.so"
    if rtos_out.read_bytes() != new_rtos or app_out.read_bytes() != new_app:
        raise ValueError("Run image step before package")
    if not entry7_path.is_file() or not updater.is_file():
        raise ValueError("Run stage-rootfs before package")

    r78_pkg = r78_dir / "nx1-unified-r78-15d989a1.bin"
    orig = slp.inspect(r78_pkg)
    assert orig["sha256"] == R78_PKG_SHA, "R78 package SHA does not match the pinned R78 baseline"
    stage_meta = json.loads((out_dir / f"rootfs-{RELEASE}-stage.json").read_text(encoding="utf-8"))
    assert stage_meta["fw_version"] == FW_VERSION, "Staged rootfs firmware version mismatch"
    assert stage_meta["di_camera_app_sha256"] == app_meta["patched_sha256"], "Staged rootfs di-camera-app SHA mismatch"
    assert stage_meta["daemon_sha256"] == sha256_bytes(daemon_bytes), "Staged rootfs daemon SHA mismatch"
    assert stage_meta["service_sha256"] == sha256_bytes(BIAS_UNIT_BYTES), "Staged rootfs service SHA mismatch"
    assert stage_meta["uhs2_ko_sha256"] == sha256_bytes(uhs2_ko_bytes), "Staged rootfs uhs2_ko SHA mismatch"
    assert stage_meta["exfat_fast_ko_sha256"] == sha256_bytes(exfat_ko_bytes), "Staged rootfs exfat_fast_ko SHA mismatch"
    assert stage_meta["burst_ext_ko_sha256"] == sha256_bytes(burst_ext_ko_bytes), "Staged rootfs burst_ext_ko SHA mismatch"
    assert stage_meta["uhs2_service_sha256"] == sha256_bytes(UHS2_UNIT_BYTES), "Staged rootfs uhs2_service SHA mismatch"
    assert stage_meta["udev_noop_sha256"] == sha256_bytes(UDEV_NOOP_BYTES), "Staged rootfs udev_noop SHA mismatch"
    assert stage_meta["burst_qd2_so_sha256"] == sha256_bytes(qd2_so_bytes), "Staged rootfs burst_qd2_so SHA mismatch"
    assert stage_meta["camera_dropin_sha256"] == sha256_bytes(CAMERA_DROPIN_BYTES), "Staged rootfs camera_dropin SHA mismatch"
    noise_cal_bytes = (BIAS_DIR / "nx1-noise-cal.sh").read_bytes().replace(b"\r\n", b"\n")
    assert stage_meta["nx1_pixel_map_sha256"] == sha256_bytes(noise_cal_bytes), "Staged rootfs pixel-map SHA mismatch"
    assert stage_meta["locale"]["r80_rows_sha256"] == _locale_rows_sha256(), "Staged rootfs locale rows SHA mismatch"
    if sha256_file(entry7_path) != stage_meta["entry7_sha256"]:
        raise ValueError("Staged entry 7 SHA mismatch")

    short_hash = sha256_bytes(new_rtos)[:8]
    final_pkg = out_dir / f"nx1-unified-143-{RELEASE}-{short_hash}.bin"
    result = repack_slp_to_143(
        r78_pkg,
        {6: rtos_out, 7: entry7_path},
        final_pkg,
        expected_base_sha=R78_PKG_SHA,
    )

    if (result["entries"][5]["sha256"], result["entries"][6]["sha256"]) != (
        sha256_bytes(new_rtos),
        stage_meta["entry7_sha256"],
    ):
        raise ValueError("Final package entry 6/7 SHA mismatch")

    admission = run_qemu_updater_validator_143(final_pkg, build_dir=out_dir, release=RELEASE)

    summary = {
        "release": RELEASE,
        "fw_version": FW_VERSION,
        "package_path": str(final_pkg),
        "package_bytes": result["bytes"],
        "package_sha256": result["sha256"],
        "rtos": rtos_meta,
        "di_camera_app": app_meta,
        "rootfs": stage_meta,
        "qemu": admission,
        "camera_qualified": False,
    }
    (out_dir / f"{RELEASE}-package-manifest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
