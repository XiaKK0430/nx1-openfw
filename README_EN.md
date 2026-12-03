# NX1-OpenFW

**Open-Source Custom Firmware for Samsung NX1**  
*(DRIMe V A7 T-Kernel RTOS + A9 Tizen Linux RootFS + Cortex-M4 HEVC)*

[简体中文](README.md) | [English](README_EN.md) | [v1.42 (R78) Release Notes](docs/RELEASE_v1.42-r78.md) | [Architecture](docs/ARCHITECTURE.md) | [Unbrick & Recovery Guide](unbrick-recovery/README.md)

---

> [!WARNING]
> **Flashing Warning**: This project modifies the NX1 RTOS, userland camera application, and HEVC rate-controller firmware and repacks them into a native `NX1.bin` SLP package. Flashing custom firmware carries inherent hardware risk. Always use a battery charged to **≥ 80%**, verify the **SHA-256 checksum** before flashing, and read the [Unbrick & Recovery Guide](unbrick-recovery/README.md) and [Disclaimer](#disclaimer--license).

## Overview

**NX1-OpenFW** is an open-source, firmware-level enhancement project for the **Samsung NX1**. Rather than relying on external SD-card shell scripts, it patches the camera's native **DRIMe V** multi-core pipeline (**ARM Cortex-A9 Linux + ARM Cortex-A7 T-Kernel RTOS + ARM Cortex-M4 HEVC**), integrating new capabilities directly into the native LCD/EVF and HDMI camera menus with full English and Simplified Chinese localization.

- **Current Release**: `v1.42` (Build **`R78`**)

---

## Latest Firmware Release (`v1.42 · R78`)

| Field | Value |
| :--- | :--- |
| **Version** | `v1.42` (Build **`R78`**) |
| **Target Model** | Samsung NX1 only (**do NOT flash onto NX500 or other models**) |
| **Download** | [**GitHub Releases → `v1.42-r78`**](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78) (`NX1.bin`) |
| **File Size** | `410,608,372` bytes (~391.6 MiB) |
| **Package SHA-256** | `4f78021e926e8468ab795fc1e3fe06b8ac0cc6edc21389b7efb4f15e7a04da26` |
| **RTOS SHA-256** | `15d989a13fafd96c9b66deed3f0a6e06744a774563f66df308ee3bbce7b16b7a` |
| **RootFS SHA-256** | `f95f84d39beb7cdc16a7a79097be4461c910edbffa4bca3f67c82e2bae9329d3` |
| **Verification Proof** | [package-r78-proof.json](1.42/build/package-r78-proof.json) (6/6 QEMU native updater admission checks passed) |

---

## Feature Summary (`v1.42 · R78`)

1. **Hardware S-Log2 / S-Log3 / HLG Pipeline (`1.42/log`)**
   - Native **Log Settings** expand submenu (LCD/EVF & HDMI, EN/ZH) offering **S-Log2 (S-Gamut)** (ISO 800, -3 EV physical gain), **S-Log3 (S-Gamut3.Cine)** (ISO 800, -3 EV), and **HLG (BT.2020)** (ISO 200, -1 EV), while keeping **Original** 100% stock.
   - Native liveview **Log Sharpness** slider (`-7` to `+7`, `0.00×` to `1.80×` `CIpcEeD5` edge-enhancement gain, default `-7` off), persisted across reboots.
   - Calibrated optical black level (`PP_OOC` + 1-ADU `IPC WB1` + `PP_AEAWB`), unified `CLscD5` lens-shading bypass across S-Log2/S-Log3/HLG, calibrated noise reduction (S-Log: CNR = nominal+1 EV, Bayer L/blend = physical ISO, Bayer C = physical+1 EV, NANR = nominal stock; HLG: 100% stock across all 6 NR blocks), smooth Photo→Movie transitions, and reliable AF/CAF.
   - Directly compatible with official Sony `S-Log2/S-Gamut` and `S-Log3/S-Gamut3.Cine` technical LUTs.
2. **Video Auto ISO Range 800–25600 & Smooth Log AE (`1.42/video-auto-iso`)**
   - Independent **Auto ISO Range** setting (`800–25600` in 1/3-EV steps, default `6400`), Manual Video ISO up to `25600` across menus/hotkeys/physical dials, automatic `[Log_min .. Auto_ISO_Max]` clamping, ISO-first smooth Movie P AE (`±0.25 EV` iris slew + fast entry convergence), and Log Anti-Flicker shutter-quantizer bypass.
3. **In-Body Pixel Mapping (`1.42/pixel-mapping`)**
   - Native **Setup → Pixel Mapping** submenu (LCD/EVF & HDMI) with **Start Pixel Mapping** and **Restore Pixel Map**.
   - Runs Samsung's service-level `dfmsd` VFPN & DEFECT calibration while preserving all user camera settings, automatically backs up all 3 eMMC calibration partitions (`adj_vfpn`, `adj_dpc`, `adj_dpc2`), retains a permanent factory copy across firmware upgrades, and rolls back automatically on failure.
4. **Release Without Lens Toggle (`1.42/release-without-lens`)**
   - Native **Custom → Release w/o Lens** menu switch across all 12 LCD/EVF and HDMI Custom layouts, wired directly to Samsung's persistent preference (`0x9d0`).
5. **Unlimited Video Recording (`1.42/recording-limit-unlock`)**
   - Removes the `29:59` (`1799 s`) per-file recording limit with accurate remaining-time OSD, preserving file-size limits and thermal protection; dynamically expands MP4 sample tables in `libmmfcore.so` for stable multi-hour exFAT recording.
6. **Bitrate Boost & Log/HLG HEVC Encoder Precision (`1.42/video-bitrate`)**
   - `+50%` bitrate boost across all resolutions and frame rates, with **100 Mbps** on 4K UHD/DCI Pro and FHD 50/60/120p Pro.
   - Dedicated Log/HLG HEVC hardware encoding parameters (`Cb/Cr QP Offset = -4/-4`, `Init QP -6`, `DBLK Beta/TC = +6/+6`, `enc_m4.bin` `rc_min_qp = 4`) plus accurate MP4 `colr` / HEVC SPS VUI color metadata.

---

## Flashing Instructions

1. Download **`NX1.bin`** from [Releases (`v1.42-r78`)](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78).
2. Verify SHA-256 equals **`4f78021e926e8468ab795fc1e3fe06b8ac0cc6edc21389b7efb4f15e7a04da26`**.
3. Copy `NX1.bin` to the root directory of a freshly formatted SD card (≥ 1 GB free).
4. With a charged battery (≥ 80%), insert the SD card into your NX1 and navigate to **MENU → Setup → Device Information → Software Update → Body Firmware Update → Yes**.
5. Wait **4–6 minutes** through two automatic reboots without touching power, battery, or SD card. Remove `NX1.bin` after completion.

---

## Unbrick & Recovery

If your camera fails to boot (black screen, stuck on boot logo, or boot loop), follow the **live-verified no-disassembly 4-button hardware recovery** (**Full Shutter + EVF + Wi-Fi + Top-LCD Backlight** on power-on → `rImage` → exFAT `/nx1.bin`):

- Step-by-step instructions: **[unbrick-recovery/README.md](unbrick-recovery/README.md)**
- Low-level boot-chain technical reference: **[unbrick-recovery/TECHNICAL_REPORT.md](unbrick-recovery/TECHNICAL_REPORT.md)**

---

## Repository Layout

- `1.42/build/` — Unified R78 builder, Unicorn A32/Thumb + ELF test suites, and QEMU 6/6 admission proofs.
- `1.42/log/` — S-Log2/S-Log3/HLG curves, gamut matrices, sharpness, OOC/WB1/AWB, and NR calibration.
- `1.42/video-auto-iso/` — Movie Auto ISO 800–25600, Manual ISO 25600, and smooth Movie P AE.
- `1.42/pixel-mapping/` — In-body VFPN/DEFECT pixel mapping UI, background runner, backup & rollback script.
- `1.42/release-without-lens/` — Custom menu "Release w/o Lens" switch & documentation.
- `1.42/recording-limit-unlock/` — 29:59 recording limit removal & `libmmfcore.so` dynamic sample-table expansion.
- `1.42/video-bitrate/` — Bitrate boost (+50% / 100 Mbps Pro) & Log/HLG HEVC encoder tuning.
- `unbrick-recovery/` — Live-verified 4-button unbrick recovery guide and low-level boot-chain technical report.

---

## Disclaimer & License

This project is an independent open-source community effort and is **not affiliated with or endorsed by Samsung Electronics Co., Ltd. or Sony Group Corporation**. No copyrighted Samsung firmware binaries are stored in this git repository. All original patches, assembly sources, scripts, tests, and documentation are released under the [MIT License](LICENSE). Use at your own risk.
