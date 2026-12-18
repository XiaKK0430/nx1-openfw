# NX1-OpenFW

**Open-Source Custom Firmware for Samsung NX1**

[简体中文](README.md) | [English](README_EN.md) | [Download v1.43](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.43-r128) | [Unbrick Guide](unbrick-recovery/README.md)

---

## Overview

**NX1-OpenFW** is an open-source custom firmware project for the **Samsung NX1**. Every new feature is integrated directly into the camera's native menus (LCD, EVF, and HDMI, with full English and Simplified Chinese support) — no external scripts required; simply flash `NX1.bin` like an official update.

---

## Latest Firmware (`v1.43`)

| Item | Details |
| :--- | :--- |
| **Version** | **`v1.43` (`r128`)** (previous release: [v1.42](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78)) |
| **Supported Camera** | **Samsung NX1 only** (do not flash on any other model) |
| **Download** | Download **`NX1.bin`** from [**GitHub Releases**](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.43-r128) |
| **File Size** | ~`393 MB` (`412,321,160` bytes) |
| **SHA-256** | `96cc96f16cbf64f7b7fce2e46e897ca464e4c2a6c2c3cfe0296e1e033aa623e5` |

---

## What's New in v1.43

### 1. Sensor Noise Calibration (Upgraded Pixel Mapping + 2D Dark-Bias Subtraction)
- Unifies and upgrades v1.42 Pixel Mapping under **Setup → Sensor Noise Calibration** (below Sensor Cleaning; LCD, EVF & HDMI):
  - **Capture Calibration Frames**: Guided two-stage run (~4–7 min with body cap on, preserving all personal settings) — Stage 1 runs factory-baseline `VFPN + DPC` pixel mapping (with permanent factory backup), followed by Stage 2 capturing 32 full-frame 14-bit dark frames with 5-layer light-leak rejection to build a 2D Master Bias map.
  - **Apply Noise Calibration (`Yes` / `No`)**: `Yes` applies both your pixel map and hardware in-place 2D bias subtraction for normal single shots at **ISO ≥ 1600** (~39–45 ms, both `.SRW` and `.JPG`, zero conflict with stock Long Exposure NR); `No` releases the 47.9 MiB RAM buffer and restores the factory pixel map while keeping your calibrated files stored for instant re-enabling.
- **Measured Real-Camera Results** (14-bit RAW dark frames): ISO 51200 2D glow peak-to-peak reduced **~9–10.5×** (`569–579 → 54–67 ADU`) and column banding **~10×**; ISO 6400 / 1600 banding reduced **>90%** with net dark SNR gain **`+0.45 to +0.67 dB`**; 8 s long-exposure hot pixels reduced **59%–63%**.

### 2. UHS-II Speed Unlock & Full-Stack Continuous Burst Optimization
With **zero Linux kernel partition changes** and **100% stock image quality, full resolution, AF, NR, and 14-bit single-shot behavior preserved**: unlocks `HD312` for all capable UHS-II cards (removing Samsung's 2014 5-card whitelist), accelerates exFAT multi-cluster Direct BIO + `QD=2` dual-writer + 500 ms `sync()` coalescing + lazy CMA burst buffer + `noop` scheduler, redesigns the A7 RTOS capture pool (bidirectional anti-fragmentation, 42 MiB 12-bit blocks, 1-pass 28MP RAW-only preview, `RAW+JPG` preview dedup), adds automatic burst-only `M=140` mild clock boost (`ISP 336 MHz` / `RCLK 62.2 MHz`, auto-returning to stock `M=117` after burst), and speeds up the JPG backend from `11.10 fps` to **`13.55–13.64 fps`**.

#### SD Card Write Speed Comparison (Same NX1 & Coxckoc `LX64G` 64GB UHS-II V90 · Decimal MB/s)

| Metric | ① General UHS-II V90<br>(Non-Whitelist, Stock · `FD156`) | ② Whitelisted UHS-II V90<br>(Whitelist Unlock Only · `HD312`, No Other Opt.) | ③ **v1.43 (`r128`) Fully Optimized** |
|---|---:|---:|---:|
| **exFAT Buffered Write (Bench)** | `62.27 MB/s` | `~67–68 MB/s` | — (camera bypasses page cache) |
| **Single-Queue `O_DIRECT` (Bench)** | `~98 MB/s` (new) / `101.68 MB/s` (overwrite) | `~136–138 MB/s` (new) / `143.93 MB/s` (overwrite) | **`205.01 – 206.28 MB/s`** (512 MiB AIO `QD=2`, stock clock) |
| **Live Burst — End-to-End Write** | Capped by `FD156` (`~98 MB/s` direct ceiling) | **`175.50 MB/s`** (32 RAW+JPG pairs) | Stock `M=117`: **`202.48 MB/s`** (0 stalls)<br>Auto `M=140`: **`212.4 – 216.1 MB/s`** incl. GC |
| **Live Burst — Active Disk Write** | `~60 – 98 MB/s` | **`185.33 MB/s`** | Stock `M=117`: **`203.66 MB/s`**<br>Auto `M=140`: **`210 – 233 MB/s`** (`231–237 MB/s` excl. GC) |
| **Live Burst — Peak Write** | `≤ 132.73 MB/s` (`FD156` wire limit) | `217.9 MB/s` (single chunk) | **`251.6 – 255.6 MB/s`** (1s peak) / **`244.7 – 246.9 MB/s`** (2s peak) |

#### 15 fps Full-Speed Burst Capacity Comparison (28MP Max Quality)

| Format (28MP 3:2) | ① General UHS-II V90<br>(Non-Whitelist, Stock · `FD156`) | ② Whitelisted UHS-II V90<br>(Whitelist Unlock / Stock Buffer & Clock Only) | ③ **v1.43 (`r128`) Fully Optimized** |
|---|---:|---:|---:|
| **JPG Only (Super Fine)** | ~**`70` shots** *(Samsung manual spec)* | **`97 – 103` shots** (high ISO ~10 MB)<br>**`123` shots** (low ISO ~7.5 MB) | **~`220 – 240` shots** (~**`230` shots** / ~14.7 s full-speed, camera-confirmed; backend `13.55–13.64 fps`) |
| **RAW Only (12-bit SRW, full 28MP preview)** | ~**`20` shots** *(Samsung manual spec)* | **`29 – 30` shots** (high ISO 4-pass retry)<br>**`46 – 47` shots** (low ISO) | **`50 – 55` shots** (15+ fps ISO 800 measured; up to `64` at `1/100s` low ISO) |
| **RAW + JPG (12-bit SRW + Super Fine JPG)** | `< 20` pairs *(FD156 write-bound)* | **`27 – 32` pairs** (`r97` measured `32`) | **`41 – 43` pairs** (15+ fps ISO 800 measured; up to `47` at `1/100s`) |

### 3. Native Simplified Chinese (`zh_CN`) Unlock on All Regions
- Patches a single instruction in `CAPPGUIMenuView::isVisibleLanguage` (`0x386d60`) to remove the factory country-code restriction hiding Simplified Chinese on non-CN overseas NX1 bodies.
- Also fixes the stock post-upgrade top-LCD persistent `1-2-3` status quirk and hardens 3 storage edge cases (`r128`).

---

## Inherited Features from v1.42

- **S-Log2 (S-Gamut) / S-Log3 (S-Gamut3.Cine) / HLG (BT.2020) & Log Sharpness (`-7` to `+7`)**: Native Video menu toggle with Sony official technical LUT compatibility and optimized color, NR, WB, LSC, and AF.
- **Video Auto ISO Range (`800–25600`) & Manual Video ISO `25600`**: Independent from still photo settings.
- **Release Without Lens Toggle**: Native Custom menu toggle above E-Shutter for vintage/manual/telescope lenses.
- **Unlimited Video Recording**: Removes the `29:59` per-clip limit (exFAT SD card recommended).
- **Bitrate Boost (`+50%`, `100 Mbps` Pro) & Log/HLG HEVC Tuning**: Enhanced HEVC quantization, deblocking, and VUI color metadata.

---

## How to Flash

1. Download **`NX1.bin`** from the [Releases page](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.43-r128).
2. Make sure your battery is **≥ 50%** charged and copy **`NX1.bin`** to the root directory of an **exFAT** SD card (≥ 1 GB free).
3. Insert the SD card into your NX1 and go to **MENU → Setup → Device Information → Software Update → Body Firmware Update → Yes** (direct upgrade from stock `1.41` or custom `1.42`).
4. Wait **2–3 minutes** while the camera updates (the screen will go black for a while and the camera will reboot automatically — do not power off or remove the battery/card). When the screen displays **`Body firmware update completed`**, the update is complete; you can then delete `NX1.bin` from the SD card.

> **Rolling back**: Place the official Samsung `NX1.bin` or `v1.42` firmware on your SD card root and flash it via the same camera menu update flow.

---

## Unbrick & Recovery

If the camera fails to boot after a bad flash, use the **camera-verified 4-button hardware recovery** to enter Recovery Mode and reflash `nx1.bin` without disassembly. See **[unbrick-recovery/README.md](unbrick-recovery/README.md)** for the illustrated step-by-step guide.

---

## Repository Structure

- `1.43/` — v1.43 (`r128`) sources, patches, tests, and build proofs (`sensor-noise-calibration`, `uhs2-burst-optimization`, `simplified-chinese-unlock`, `build`).
- `1.42/` — v1.42 (`R78`) sources, patches, tests, and build scripts (`log`, `video-auto-iso`, `pixel-mapping`, `release-without-lens`, `recording-limit-unlock`, `video-bitrate`, `build`).
- `unbrick-recovery/` — Illustrated 4-button recovery guide and technical reference.
- `docs/` — Release notes (`v1.43` & `v1.42`, with LUT workflow) and developer architecture overview.

---

## Disclaimer & License

This project is an independent community custom firmware and is **not affiliated with or endorsed by Samsung Electronics Co., Ltd. or Sony Group Corporation**. Flashing unofficial firmware, running sensor calibration, or performing recovery carries hardware risk (including bricking, calibration loss, or card data loss). Ensure battery charge is ≥ 50%, use only on Samsung NX1 bodies, and never power off during flashing. All firmware, source code, scripts, and documentation are provided **"AS IS"** without warranty of any kind — **you assume all risk**. Original patches, scripts, tests, and docs are released under the [MIT License](LICENSE); no copyrighted Samsung binaries are stored in this git repository.
