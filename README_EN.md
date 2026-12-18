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

### 1. Sensor Noise Calibration (Upgraded Pixel Mapping + 2D Dark-Bias Removal)
- Replaces v1.42 Pixel Mapping under **Setup → Sensor Noise Calibration** (LCD, EVF & HDMI):
  - **Capture Calibration Frames**: Guided one-tap run (~4–7 min with body cap on, preserving all settings) that performs pixel mapping (hot pixels & vertical banding) followed by dark-frame bias calibration with built-in light-leak rejection.
  - **Apply Noise Calibration (`Yes` / `No`)**: `Yes` enables both your pixel map and high-ISO 2D bias removal (normal single shots at **ISO ≥ 1600**, for both RAW and JPG, zero impact on continuous burst speed); `No` restores the factory pixel map while keeping your calibrated data saved for instant re-enabling.

| Before Calibration (OFF) | After Calibration (ON) |
| :---: | :---: |
| ![Before Noise Calibration](docs/images/noise-cal-before.jpg) | ![After Noise Calibration](docs/images/noise-cal-after.jpg) |

*Pushed dark-frame comparison: severe left-edge red/magenta amp glow and vertical banding are virtually eliminated (~9–10× reduction at ISO 51200, >90% banding reduction at ISO 1600–6400).*

### 2. UHS-II Speed Unlock & Continuous Burst Optimization
- **All-Card UHS-II `HD312` Unlock**: Removes Samsung's legacy 5-vendor whitelist so modern UHS-II V90 cards run at full `HD312` speed.
- **Full-Stack Write & Burst Speedup**: Optimizes SD writing, burst buffer allocation, and JPG backend throughput with automatic mild burst-only clock boost (single-shot and video stay stock), keeping **100% stock image quality, full resolution, and AF**.

#### SD Card Write Speed Comparison (Same NX1 & 64GB UHS-II V90 · Decimal MB/s)

| Metric | General UHS-II V90<br>(Non-Whitelist, Stock) | Whitelisted UHS-II V90<br>(Whitelist Unlock Only, No Other Opt.) | **v1.43 Fully Optimized** |
|---|---:|---:|---:|
| **Standalone Benchmark (Heap `O_DIRECT`)** | `98 – 101.7 MB/s` | `136 – 143.9 MB/s` | **`205.0 – 206.3 MB/s`** |
| **Live Burst — End-to-End Write** | Capped by `FD156` (`≤ 132.7 MB/s` wire limit) | `175.5 MB/s` | **`212.4 – 216.1 MB/s`** |
| **Live Burst — Sustained Active Write** | Capped by `FD156` (`≤ 132.7 MB/s` wire limit) | `185.3 MB/s` | **`210 – 237 MB/s`** |
| **Live Burst — Peak Write** | `≤ 132.7 MB/s` (`FD156` wire limit) | `217.9 MB/s` (single chunk) | **`251.6 – 255.6 MB/s`** (1s peak) |

> *Note: The standalone `O_DIRECT` benchmark writes from cached heap memory (requiring CPU cache flushes), whereas live camera bursts write from a dedicated uncached DMA pool (`/dev/blk_burst`), allowing live burst speeds to exceed single-queue `O_DIRECT` benchmarks.*

#### 15 fps Full-Speed Burst Capacity (28MP Max Quality)

| Format | General UHS-II V90<br>(Non-Whitelist, Stock) | Whitelisted UHS-II V90<br>(Whitelist Unlock Only, No Burst Opt.) | **v1.43 Fully Optimized** |
|---|---:|---:|---:|
| **JPG Only (Super Fine)** | ~`86` shots | `97 – 123` shots | **~`220 – 240` shots** (~`230` shots / `~14.7 s`) |
| **RAW Only (Full 28MP Preview)** | ~`27` shots | `29 – 47` shots | **`50 – 55` shots** (up to `64` at slower shutter) |
| **RAW + JPG** | ~`24` pairs | `27 – 32` pairs | **`41 – 43` pairs** (up to `47` at slower shutter) |

### 3. Native Simplified Chinese (`zh_CN`) Unlock on Overseas Bodies
- Removes the region restriction that hides Simplified Chinese on non-CN (KR/US/EU, etc.) NX1 bodies — selectable directly in **Setup → Language** with full translations for all custom menus.
- Also fixes the stock post-upgrade top-LCD persistent `1-2-3` status quirk.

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
