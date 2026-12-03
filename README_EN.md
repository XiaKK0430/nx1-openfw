# NX1-OpenFW

**Open-Source Custom Firmware for Samsung NX1**

[简体中文](README.md) | [English](README_EN.md) | [Download v1.42](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78) | [Unbrick Guide](unbrick-recovery/README.md)

---

## Overview

**NX1-OpenFW** is an open-source custom firmware project for the **Samsung NX1**. Every new feature is integrated directly into the camera's native menus (LCD, EVF, and HDMI, with full English and Simplified Chinese support) — no external scripts required; simply flash `NX1.bin` like an official update.

---

## Latest Firmware (`v1.42`)

| Item | Details |
| :--- | :--- |
| **Version** | `v1.42` |
| **Supported Camera** | **Samsung NX1 only** (do not flash on any other model) |
| **Download** | Download **`NX1.bin`** from [**GitHub Releases**](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78) |
| **File Size** | ~`392 MB` |

---

## What's New

1. **S-Log2 / S-Log3 / HLG Video Modes & Log Sharpness**
   - Adds a native **Log Settings** submenu in the Video menu with **Original**, **S-Log2 (S-Gamut)** (base ISO 800, expanded highlight dynamic range), **S-Log3 (S-Gamut3.Cine)** (base ISO 800), and **HLG (BT.2020)** (base ISO 200). Directly compatible with official Sony technical LUTs.
   - Adds a real-time **Sharpness** slider (`-7` to `+7`, default `-7` off) for cleaner grading.
   - Optimized color, noise reduction, white balance, lens shading, smooth mode switching, and reliable autofocus in Log/HLG modes.
2. **Video Auto ISO Range (800–25600)**
   - Adds an independent **Auto ISO Range** cap (`800–25600`, default `6400`) in the Video menu without affecting still photo settings.
   - Expands Manual Video ISO up to **25600** (menus, hotkeys, and physical dial).
3. **In-Body Pixel Mapping (with Factory Restore)**
   - Adds **Setup → Pixel Mapping** (below Sensor Cleaning) to run guided VFPN & dead-pixel remapping (~3–6 minutes with the body cap attached) while keeping all personal settings intact.
   - Automatically saves a permanent factory backup before the first run so you can restore factory calibration at any time.
4. **Release Without Lens Toggle**
   - Adds **Custom → Release w/o Lens** (above E-Shutter) so vintage, manual cinema, or telescope lenses work seamlessly for photos and video.
5. **Unlimited Video Recording**
   - Removes the `29:59` per-clip recording limit and displays true remaining recording time based on card space (exFAT cards recommended for long clips).
6. **Bitrate Boost & Enhanced Log/HLG HEVC Quality**
   - Boosts bitrates by **+50%** across all formats, with **100 Mbps** on 4K Pro and FHD 50/60/120p Pro (UHS-I U3 / V30 SD card recommended), plus enhanced HEVC encoding precision and color metadata for Log and HLG.

---

## How to Flash

1. Download **`NX1.bin`** from the [Releases page](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78).
2. Make sure your battery is **≥ 50%** charged and copy **`NX1.bin`** to the root directory of an SD card (≥ 1 GB free).
3. Insert the SD card into your NX1 and go to **MENU → Setup → Device Information → Software Update → Body Firmware Update → Yes**.
4. Wait **2–3 minutes** while the camera updates (the screen will go black for a while and the camera will reboot automatically — do not power off or remove the battery/card). When the screen displays **`Body firmware update completed`**, the update is complete and ready to use; you can then delete `NX1.bin` from the SD card.

> **Rolling back to stock firmware**: If you ever want to return to stock, simply place the official Samsung `NX1.bin` firmware on your SD card root and flash it back using the exact same camera menu update steps.

---

## Unbrick & Recovery

If the camera fails to boot after a bad flash, use the **camera-verified 4-button hardware recovery** to enter Recovery Mode and reflash `nx1.bin` without disassembly. See **[unbrick-recovery/README.md](unbrick-recovery/README.md)** for the illustrated step-by-step guide.

---

## Repository Structure

- `1.42/` — Source patches, tests, and build scripts organized by feature (`log`, `video-auto-iso`, `pixel-mapping`, `release-without-lens`, `recording-limit-unlock`, `video-bitrate`, `build`).
- `unbrick-recovery/` — Illustrated 4-button recovery guide and technical reference.
- `docs/` — Release notes (with LUT workflow) and developer architecture overview.

---

## Disclaimer & License

This project is an independent community custom firmware and is **not affiliated with or endorsed by Samsung Electronics Co., Ltd. or Sony Group Corporation**. Flashing unofficial firmware, running pixel mapping, or performing recovery carries hardware risk (including bricking, calibration loss, or card data loss). Ensure battery charge is ≥ 50%, use only on Samsung NX1 bodies, and never power off during flashing. All firmware, source code, scripts, and documentation are provided **"AS IS"** without warranty of any kind — **you assume all risk**. Original patches, scripts, tests, and docs are released under the [MIT License](LICENSE); no copyrighted Samsung binaries are stored in this git repository.
