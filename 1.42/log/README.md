# S-Log2 / S-Log3 / HLG 完整硬件成像管线（v1.42 R78）

本目录包含 NX1 DRIMe V A7 RTOS 与用户态的完整宽动态 Log/HLG 成像管线源码与测试。固件直接接管 DRIMe V 硬件 ISP 的 **曝光标定、光学黑电平、白平衡、色彩矩阵、硬件 LUT 曲线、降噪模块、边缘锐度与暗角补偿**，输出与索尼官方工作流直接对齐的标准 Log / HLG 素材。

---

## 核心特性一览

### 1. 三档硬件 Log / HLG 曲线与精准色域矩阵
在视频菜单的 **Log 设置 → 伽玛（Gamma）** 中提供 4 种模式：

| 菜单项 | 传感器欠曝标定 | 标称起步 ISO | 硬件色域矩阵 | 配套官方还原 LUT |
|---|---|---|---|---|
| **原始（Original）** | 0 EV（100% 原厂） | ISO 100 | 原厂 Rec.709 | 无需 LUT |
| **S-Log2 (S-Gamut)** | **-3 EV**（传感器按标称/8 工作） | **ISO 800** | 精准 3×3 `S-Gamut` Q8 矩阵 `[145,88,23; 20,204,32; 6,28,222]` | Sony 官方 `S-Gamut / S-Log2` LUT |
| **S-Log3 (S-Gamut3.Cine)** | **-3 EV**（传感器按标称/8 工作） | **ISO 800** | 精准 3×3 `S-Gamut3.Cine` 矩阵 | Sony 官方 `S-Gamut3.Cine / S-Log3` LUT |
| **HLG (BT.2020)** | **-1 EV**（保留高光滚降） | **ISO 200** | Rec.2020 宽色域 + ITU-R BT.2100 HLG 曲线 | 原生 HDR 直出或 BT.2020 → Rec.709 CST |

> **原理解析：为什么欠曝 3 档录制，取景与成片曝光却看起来正常？**  
> 在 S-Log2/3 下，固件令 CMOS 传感器以**低 3 档物理增益**曝光（例如标称 ISO 800 时，传感器实际物理工作在 ISO 100，从而把高出 18% 灰 3 档的高光完整保留在饱和点以内，大幅拓宽可用高光动态范围）；随后 DRIMe V 硬件 ISP 通过 S-Log2/3 传输曲线将 18% 中灰精确映射回标准 IRE（S-Log2 ≈ 32% IRE，S-Log3 ≈ 41% IRE），因此机内取景与后期套用官方还原 LUT 后曝光完全准确。

### 2. 「Log 设置」二级菜单与独立机内锐度（`-7` ~ `+7`）
- 视频菜单内置 **Log 设置（`0x22c`）** 二级折叠子菜单（同步支持 LCD/EVF 与 HDMI 菜单），包含：
  1. **伽玛（Gamma，`0x229`）**：原始 / S-Log2 / S-Log3 / HLG
  2. **锐度（Sharpness，`0x22b`）**：15 档实时滑块 `-7` ~ `+7`（默认 `-7`，即 `0.00×` 完全关闭机内锐化，方便后期精细调色；`0` 为 `1.00×` 原厂基准；`+7` 对应 `1.80×`）。
- 用户态通过 `MCB 0x116b` 同步至 RTOS `CIpcEeD5` 动态缩放硬件边缘增强寄存器，并持久化保存；切回 **原始** 或 **静态拍照** 时自动恢复 100% 原厂锐度。

### 3. 精准光学黑电平、白平衡与镜头暗角控制
- **光学黑电平与白平衡同步**：`PP_OOC` 保留宽余量光学黑基底，配合 `IPC WB1` 1-ADU 精度偏移同步及 `CAwbSysDataImpl` 实时 AWB 统计补偿，保证暗部色彩纯净、自动白平衡准确。
- **Log / HLG 统一镜头暗角增益旁路**：S-Log2、S-Log3 与 HLG 模式下统一旁路 `CLscD5` 暗角放大，保持画面中心至边角亮度与底噪均匀；**原始模式与静态拍照**保持 100% 原厂镜头暗角校正。

### 4. 精细分档降噪标定
- **S-Log2 / S-Log3（ISO 800–25600）**：
  - **硬件色度降噪（`CIpcCnrD5`）**：等效 `S-Log 标称 ISO + 1 档` 原始模式强度（完整覆盖至 ISO 25600）。
  - **拜耳域色度降噪（`PP_BNR C`）**：等效 `传感器物理 ISO + 1 档`（ISO 800–25600 全程轻度 `C=2`）。
  - **拜耳域亮度降噪（`PP_BNR L`）与细节保留（`blend`）**：等效 `传感器物理 ISO`（保留自然细节与胶片质感）。
  - **时域/空域亮度底噪门限（`CIpcNanrD5`）**：等效 `S-Log 标称 ISO` 原始模式原厂曲线。
- **HLG**：
  - 全部 6 个硬件降噪模块（`PP_BNR`、`CIpcNanrD5`、`CIpcCfaiD5/YNR`、`CIpcCnrD5`、`CIpcWnrD5`、`CIpcBNRD5/AMCD`）100% 匹配同标称 ISO 原厂曲线。

### 5. S-Log2 / S-Log3 专属硬件自动对焦（PAF / CAF）参数适配
由于 S-Log2 / S-Log3 模式下 CMOS 传感器在物理上欠曝 3 档（输入至对焦硬件统计模块的原始电平仅为原厂模式的 `1/8`），固件在 A7 RTOS 中专门为 S-Log2 / S-Log3（`r2 == 3`）加入了完整的相位对焦（PAF）与反差对焦（CAF）硬件参数补偿（**原始模式、HLG 与静态拍照 100% 保持原厂对焦逻辑**）：

- **相位对焦（`PP_PAF`）灵敏度与置信度标定**：
  - `ISO 800–1600` 标准中心区域写入对称 8 寄存器 `1/64×` 相位门限组（`0x20805114..0x20805164`），`ISO > 1600` 保持 `1/24×` 保守门限；退出 S-Log 自动恢复原厂寄存器。
  - 调整 `DMA1 Kfd` 上限（`ISO 800–1600` 为 `650`，`> 1600` 为 `350`，原厂 `300`）并强制实施 `DMA0 max >= 8192` 幅值门控，避免弱信号误锁。
  - 相位 ROI 筛选时将失焦 `contrast_val` 保底为 `1`（不改动 CAF `roi_iir1`），确保有效相位锁定（`ModeF = 1/2`）不会因欠曝失焦对比度归零被误弃。
- **反差对焦（CAF）Coring、爬坡与峰值确认适配**：
  - **亮度门控 Coring（`slog_coring_fix`）**：按物理传感器 ISO（显示 ISO ÷ 8）与暗部亮度映射 IIR/FIR 降噪门限（极暗场景采用低 `C1/C2` 与 `C3=48` 平衡暗部噪点与弱对比度峰值，中高亮度与高 ISO 使用 `1×` 物理 ISO 映射），并保持 AF 系统对 `AF_ISO` 域的正确识别。
  - **消除无效微幅拉风箱与暗光误脱焦**：失焦无对比度信号（`roi0_iir1 == 0`）或低照度（`AF_Lv <= 63`）时跳过 `RoughScan` 无效微抖直接进入 `PeakCheck` 扫描；同步缩放 `Observation` 阶段的 `Ymax - Ymin` 门限（`1600 / 2400`）以匹配 S-Log `16×` 数值量纲，合焦后稳定咬焦不误重搜。
  - **弱峰值回收确认（`peak_recovery.c`）**：在原生相位与常规扫描均未直接合焦的暗光/低反差场景下，从单向或双向往返扫描历史中识别稳定的 `IIR1/IIR2` 双通道峰值位置，交由原厂精细对焦流程完成最终合焦确认。

### 6. 无缝模式切换与标准色彩元数据
- 拍照与视频待机/录制之间平滑切换，无过渡画面异常。
- `mmfcore_slog_color.S` + `app_slog_color_range.S` 写入标准 MP4 `colr` 与 HEVC VUI 色彩空间/范围元数据，供主流后期软件直接识别。

---

## 源码文件清单

| 文件 | 作用 |
|---|---|
| [`ooc_r30.S`](ooc_r30.S) | A7 RTOS 核心汇编：`PP_OOC` 宽动态基底、`IPC WB1` 同步、`CAwbSysDataImpl` 实时 AWB 补偿、模式切换守卫、Movie P AE 与 Anti-Flicker（抗频闪）旁路 |
| [`slog_caf_fix.S`](slog_caf_fix.S) | A7 RTOS S-Log2/3 专属相位（`PP_PAF`）与反差（`CAF`）对焦参数补偿汇编 |
| [`peak_recovery.c`](peak_recovery.c) | S-Log2/3 弱反差/暗光双通道对焦峰值回收与精细确认衔接算法 |
| [`build_slog_caf_fix.py`](build_slog_caf_fix.py) | S-Log 对焦补偿模块独立构建脚本 |
| [`direct_curve_thunks.S`](direct_curve_thunks.S) | S-Log2 / S-Log3 / HLG 硬件 Gamma LUT 与传输曲线汇编 |
| [`rtos_slog_cc_r2y.S`](rtos_slog_cc_r2y.S) | 硬件色彩校正（CC）与 RGB→YCbCr（R2Y）矩阵切换 |
| [`rtos_slog_color_accuracy.S`](rtos_slog_color_accuracy.S) | S-Gamut / S-Gamut3.Cine / BT.2020 精准色域矩阵标定补丁 |
| [`rtos_slog_curve_fix.S`](rtos_slog_curve_fix.S) | Log 曲线端点精确校准 |
| [`r68_rtos_ee_mcb.S`](r68_rtos_ee_mcb.S) | RTOS 侧 `CIpcEeD5` Log 锐度（`-7..+7`）与 `MCB 0x116b` 解包 |
| [`r68_app_cave.S`](r68_app_cave.S) | `di-camera-app` Log 设置二级菜单、锐度滑块 UI、8 字节持久化与 MCB 原子同步 |
| [`r68_userspec.S`](r68_userspec.S) | `libuser-spec.so` 私有键值扩展（`0x22b` 锐度、`0x22c` Log 设置容器） |
| [`mmfcore_slog_color.S`](mmfcore_slog_color.S) | `libmmfcore.so` HEVC VUI 色彩空间与 Full Range 标记写入 |
| [`app_slog_color_range.S`](app_slog_color_range.S) | `di-camera-app` 视频色彩范围与录制启动参数透传 |
| [`build_patches.py`](build_patches.py) | 独立 S-Log 补丁构建辅助脚本 |
| [`test_slog_caf_fix.py`](test_slog_caf_fix.py) / [`test_peak_recovery.py`](test_peak_recovery.py) | S-Log 对焦参数与峰值回收 Unicorn 回归测试 |
| [`test_slog_signaling_and_curve.py`](test_slog_signaling_and_curve.py) | Log 曲线数学精度、VUI 信令及寄存器仿真回归测试 |
