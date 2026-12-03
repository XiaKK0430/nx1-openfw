# 全格式视频码率提升（+50% / 100 Mbps）与 Log/HLG HEVC 硬件编码增强（v1.42 R78）

本模块协同优化 **全格式码率表（`libmmutil_movie.so.0`）**、**HEVC 硬件编码参数（`libmmfmodules.so`）** 与 **Cortex-M4 码控固件（`enc_m4.bin`）**，显著提升画面细节保留与 Log/HLG 后期调色宽容度。

---

## 1. 全格式视频码率提升（专业档 100 Mbps）

覆盖全部 27 处分辨率/帧率/质量档位（常规档位全面 `+50%`，4K UHD/DCI Pro 及 FHD 50/60/120p Pro 档设定为 **100 Mbps**，兼顾超高画质与高速卡持续稳定写入）：

| 原厂码率（v1.41） | v1.42 (R78) 码率 | 典型对应录制规格 |
|---:|---:|---|
| **80 Mbps** | **100 Mbps** | 4K / UHD 24p / 25p / 30p（Pro 专业档）、FHD 50/60/120p Pro |
| **60 Mbps** | **90 Mbps** | 4K / UHD HQ 高质量档、FHD 24/25/30p Pro |
| **50 Mbps** | **75 Mbps** | FHD 60p / 50p / 120p HQ 档、4K HQ |
| **40 Mbps** | **60 Mbps** | 4K Normal / FHD 高帧率档 |
| **37 Mbps** | **55.5 Mbps** | FHD 50p / 60p HQ 档 |
| **32 Mbps** | **48 Mbps** | 4K / FHD 120p Normal 档 |
| **30 Mbps** | **45 Mbps** | FHD 30p / 25p 档 |
| **25 Mbps** | **37.5 Mbps** | FHD 24/25/30p HQ 档 |
| **24 Mbps** | **36 Mbps** | FHD 24p 档 |
| **19 Mbps** | **28.5 Mbps** | FHD 50p / 60p Normal 档 |
| **15 / 13 Mbps** | **22.5 / 19.5 Mbps** | FHD Normal / 720p 档 |
| **9 / 8 / 7 / 6 / 4 / 3 / 2 Mbps** | **13.5 / 12 / 10.5 / 9 / 6 / 4.5 / 3 Mbps** | HD 720p / VGA 低码率规格 |

> [!TIP]
> **SD 卡建议**：拍摄 4K Pro（100 Mbps ≈ 12.5 MB/s）或 4K HQ（90 Mbps）时，请使用正品 **UHS-I U3 / V30** 及以上规格高速 SD 卡。

---

## 2. Log & HLG 专属 HEVC 硬件编码参数

**原厂原始模式（Original）本身已开启 HEVC 硬件去块滤波（DBLK）**，默认参数为 `DBLK Beta/TC OffsetDiv2 = +3 / +2`（即实际偏移 `+6 / +4`）、`Cb/Cr QP Offset = +1 / +1`、`Init QP = 20 (4K) / 24 (FHD) / 25 (IBP)`。

在 **S-Log2、S-Log3 与 HLG** 模式下，`libmmfmodules.so` 会动态切换到更高精度的量化与去块滤波参数（**原始模式 Original 100% 保持原厂 `libmmfmodules.so` 参数**）：

| 参数 | 目标模块 | 原始模式（原厂默认） | Log / HLG | 实际效果 |
|---|---|---|---|---|
| `h_CB_QP_Offset` / `h_CR_QP_Offset` | `libmmfmodules.so` | **`+1 / +1`** | **`-4 / -4`** | 取消原厂色度 `+1` 惩罚并进一步细化色度量化精度（比亮度细 1.59 倍），增强后期拉饱和度后的色彩细腻度 |
| `slice_qp`（`h_Init_QP`） | `libmmfmodules.so` | **`20` (4K) / `24` (FHD) / `25` (IBP)** | **统一 `-6`**（`14 / 18 / 19`） | 降低初始帧与最大 QP 区间，平滑高光与暗部灰阶过渡 |
| `h_DBLK_Beta / TC_OffsetDiv2`（去块滤波） | `libmmfmodules.so` | **已开启：`+3 / +2`**（偏移 `+6 / +4`） | **`+6 / +6`**（偏移 `+12 / +12`） | 在 Log/HLG 更低 `QP_Y / QP_c` 下保持硬件去块滤波有效激活，消除平坦灰阶暗部块边界 |
| `rc_min_qp`（码控最小 QP 下限） | `enc_m4.bin` | **`6`** | **`4`** | 配合 `-4` 色度偏移（确保 `QP_c ≥ 0` 不下溢）实现更高精度的低噪暗部编码 |

---

## 源码文件清单

| 文件 | 作用 |
|---|---|
| [`build_r28.py`](build_r28.py) | 码率表与 HEVC 补丁独立构建脚本 |
| [`mmfcore_hevc_log.S`](mmfcore_hevc_log.S) | `libmmfcore.so` HEVC Log 色彩与封装辅助汇编 |
| [`mmfmodules_hevc_log.S`](mmfmodules_hevc_log.S) | `libmmfmodules.so` Log/HLG 编码参数注入汇编 |
| [`test_r28.py`](test_r28.py) | 码率表与 HEVC 补丁离线单元测试 |

> 注：R78 最终集成构建函数位于 [`../build/build_r30.py`](../build/build_r30.py) 中的 `build_libmmutil_r55()`、`build_libmmfmodules_r70()` 与 `build_enc_m4_r69()`。
