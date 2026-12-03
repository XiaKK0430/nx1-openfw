# NX1-OpenFW

**面向三星 Samsung NX1 相机的开源自研固件项目**  
*Open-Source Custom Firmware for Samsung NX1 (DRIMe V RTOS + Tizen RootFS + Cortex-M4 HEVC)*

[简体中文](README.md) | [English](README_EN.md) | [最新固件 v1.42 (R78) 发布说明](docs/RELEASE_v1.42-r78.md) | [架构设计](docs/ARCHITECTURE.md) | [变砖恢复指南](unbrick-recovery/README.md)

---

> [!WARNING]
> **刷机风险提示**：本项目直接修改相机底层 RTOS、用户态主程序及 HEVC 编码器固件，并重新封装为官方升级包 `NX1.bin`。刷入自制固件存在一定硬件风险，请务必在**电量 ≥ 80%**、**校验 SHA-256 完全一致**的前提下操作，并先阅读 [变砖恢复指南](unbrick-recovery/README.md) 与 [免责声明](#免责声明与开源协议)。

## 目录
- [项目简介](#项目简介)
- [最新固件发布（v1.42 · R78）](#最新固件发布v142--r78)
- [新功能清单](#新功能清单)
- [固件刷入方式](#固件刷入方式)
- [系统架构与安全门控](#系统架构与安全门控)
- [仓库目录结构](#仓库目录结构)
- [变砖恢复](#变砖恢复)
- [离线构建与自动化验证](#离线构建与自动化验证)
- [免责声明与开源协议](#免责声明与开源协议)

---

## 项目简介

**Samsung NX1** 发布于 2014 年，是历史上首款支持 6.5K 超采样 4K HEVC 内录的 APS-C 旗舰无反相机，但三星官方固件自 2016 年后已停止更新。

**NX1-OpenFW** 通过原生 ARMv7/Thumb 汇编补丁与离线仿真验证（Unicorn 指令级测试 + QEMU 原厂升级器准入测试），直接深入 **DRIMe V 三核异构体系（A9 Linux + A7 T-Kernel RTOS + Cortex-M4 HEVC）**，在机身原生菜单（同步支持 LCD/EVF 与 HDMI 输出，完整中/英双语本地化）中为 NX1 带来专业级视频与机身功能扩展。

- **当前发布版本**：`v1.42`（Build **`R78`**）

---

## 最新固件发布（v1.42 · R78）

| 项目 | 数值 |
| :--- | :--- |
| **固件版本** | `v1.42`（Build **`R78`**） |
| **适用机型** | Samsung NX1（仅限 NX1，**切勿刷入 NX500 或其他机型**） |
| **下载链接** | 请前往本仓库 [**GitHub Releases → `v1.42-r78`**](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78) 下载可直接刷入的 **`NX1.bin`** |
| **固件包大小** | `410,608,372` 字节（约 391.6 MiB） |
| **固件包 SHA-256** | `4f78021e926e8468ab795fc1e3fe06b8ac0cc6edc21389b7efb4f15e7a04da26` |
| **RTOS 分区 SHA-256** | `15d989a13fafd96c9b66deed3f0a6e06744a774563f66df308ee3bbce7b16b7a` |
| **RootFS 分区 SHA-256** | `f95f84d39beb7cdc16a7a79097be4461c910edbffa4bca3f67c82e2bae9329d3` |
| **离线验证证明** | [package-r78-proof.json](1.42/build/package-r78-proof.json)（QEMU 原厂升级器 6/6 项准入验证全通过） |

> 完整发布说明与推荐后期还原 LUT 配置请查看：[docs/RELEASE_v1.42-r78.md](docs/RELEASE_v1.42-r78.md)。

---

## 新功能清单

### 1. 硬件级 S-Log2 / S-Log3 / HLG 宽动态视频管线（`1.42/log`）
- **原生「Log 设置」子菜单**：在视频菜单新增 **Log 设置（`Log Settings`）** 展开子菜单（支持 LCD/EVF 与 HDMI，完整中/英双语），提供以下 4 种色彩与伽马模式：
  - **关 / 原始（Original）**：100% 保持原厂色彩、曝光、降噪与编码行为。
  - **S-Log2 (S-Gamut)**：最低基准 ISO 800（传感器物理 -3 EV 曝光，带来额外 +3 档高光动态范围），搭载精准 S-Log2 硬件曲线与 `S-Gamut` 线性 3×3 色彩矩阵，兼容索尼官方 `S-Gamut / S-Log2` 还原 LUT。
  - **S-Log3 (S-Gamut3.Cine)**：最低基准 ISO 800（传感器物理 -3 EV 曝光），搭载精准 S-Log3 硬件曲线与 `S-Gamut3.Cine` 线性 3×3 色彩矩阵，兼容索尼官方 `S-Gamut3.Cine / S-Log3` 还原 LUT。
  - **HLG (BT.2020)**：最低基准 ISO 200（传感器物理 -1 EV 曝光），支持 ITU-R BT.2100 混合对数伽马与 `BT.2020` 宽色域矩阵，适合 HDR 直出或高效调色。
- **独立机内 Log 锐度调节（`-7` 至 `+7`）**：在 **Log 设置** 内提供原生实时滑块调节硬件边缘增强增益，覆盖 `-7`（`0.00×` 关闭锐化，默认）→ `0`（`1.00×` 原厂基准）→ `+7`（`1.80×`），关机自动保存。
- **精准色彩、黑电平与降噪标定**：
  - 宽余量光学黑电平（`PP_OOC`）、1-ADU 精度白平衡黑电平同步（`IPC WB1`）与实时 AWB 统计补偿，结合 Log / HLG 镜头暗角增益旁路，输出纯净、色彩准确的灰片与 HDR 画面。
  - **S-Log2 / S-Log3（ISO 800–25600）**：硬件色度降噪（CNR）等效标称 ISO + 1 档原始强度，拜耳色度等效物理 ISO + 1 档、拜耳亮度与细节保留等效物理 ISO，3D 时域亮度降噪（NANR）等效标称 ISO 原厂曲线，保留自然细腻纹理的同时压制暗部彩噪。
  - **HLG**：全 6 个硬件降噪模块 100% 匹配同标称 ISO 原厂水平。
  - 拍照与视频切换流畅自然，欠曝 3 档工况下自动对焦与连续追焦保持灵敏可靠。

### 2. 视频自动 ISO 上限扩展（800–25600）与平顺视频 AE（`1.42/video-auto-iso`）
- **独立视频自动 ISO 上限设置**：在视频菜单新增 **自动 ISO 范围（`Auto ISO Range`）**，支持在 **ISO 800 – 25600** 间按 1/3 EV 步进自由设定上限（默认 ISO 6400），独立持久化保存且与静态拍照自动 ISO 互不干扰。
- **视频手动 ISO 扩展至 25600**：视频待机与录制过程中（菜单、ISO 快捷键及机身物理拨盘）均支持最高手动设置至 ISO 25600，并与当前 Log 起步 ISO 及自动 ISO 上限自动联动约束。
- **Log 视频 P 档平滑自动曝光**：支持 ISO 优先光圈控光策略、`+0.25 EV` 防拉风箱迟滞带、录制中 `±0.25 EV` 平滑光圈过渡、入镜首帧快速收敛，以及 Log 模式 Anti-Flicker（抗频闪）快门量化旁路。

### 3. 机身原生像素映射与出厂校准恢复（`1.42/pixel-mapping`）
- **原生设置菜单集成**：在 **设置（Setup）→ 传感器清洁** 下方新增 **像素映射（`Pixel Mapping`）** 子菜单（同步支持 LCD/EVF 与 HDMI，含原生中/英文引导确认、进度旋转与结果弹窗）：
  - **开始像素映射**：取下镜头盖好机身盖后，机身后台自动执行原厂服务级 VFPN（垂直固定模式噪声）与 DEFECT（坏点）校准（约 3–6 分钟），**完整保留所有个人相机设置**。
  - **恢复原厂映射**：支持一键恢复首次执行像素映射前自动保存的出厂原始校准数据。
- **多重数据安全保障**：每次运行前自动备份并校验 `adj_vfpn`、`adj_dpc`、`adj_dpc2` 三块校准分区；首次运行时在 `/opt/share/dfms/nx1_pm_backup` 永久留存不可变出厂副本（跨固件升级保留）；若校准异常或未达标则自动回滚至原校准数据。

### 4. 原生「无镜头释放快门」菜单开关（`1.42/release-without-lens`）
- 在 **自定义（Custom）→ 电子快门** 上方新增 **无镜头释放快门（`Release w/o Lens`）** 原生开关（覆盖全部 12 组 LCD/EVF 与 HDMI 自定义菜单布局）。
- 直接对接相机原生持久首选项（UI ID `0x9d0`），转接老镜头、电影手动镜头或天文望远镜拍摄照片与视频时可自由释放快门，重启后自动记忆开关状态。

### 5. 解除视频 29 分 59 秒录制时长限制（`1.42/recording-limit-unlock`）
- 移除单段视频 `29:59`（`1799` 秒）录制时长上限，待机与录制界面按 SD 卡真实剩余空间与当前码率如实显示可录时长（完整保留文件大小限制与机身过热保护）。
- `libmmfcore.so` 采用事务性分块动态扩容机制管理 MP4 样本索引表，配合 exFAT 存储卡支持连续数小时稳定录制与安全封包。

### 6. 全格式视频码率提升与 Log / HLG HEVC 硬件编码增强（`1.42/video-bitrate`）
- **全格式视频码率提升**（专业高码率档为 **100 Mbps**，推荐搭配 UHS-I U3 / V30 及以上高速 SD 卡）：
  - **UHD 4K / DCI 4K**：普通 `32 → 48 Mbps`｜高画质 `50 → 75 Mbps`｜专业 `80 → 100 Mbps`
  - **FHD 1080p（24/25/30p）**：普通 `13 → 19.5 Mbps`｜高画质 `25 → 37.5 Mbps`｜专业 `60 → 90 Mbps`
  - **FHD 1080p（50/60p）**：普通 `19 → 28.5 Mbps`｜高画质 `37 → 55.5 Mbps`｜专业 `80 → 100 Mbps`
  - **FHD 1080p（120p）**：普通 `32 → 48 Mbps`｜高画质 `50 → 75 Mbps`｜专业 `80 → 100 Mbps`
  - **HD 720p / VGA 480p**：全帧率各档位同比例 `+50%`
- **Log & HLG 专属 HEVC 硬件编码调优**（`原始 / 鲜艳 / Gamma DR` 保持原厂编码参数）：
  - `libmmfmodules.so` 启用色度量化偏移 `Cb/Cr QP Offset = -4/-4`、初始量化 `Init QP -6`、环路去块滤波 `DBLK Beta/TC = +6/+6`，配合 Cortex-M4 编码器 `rc_min_qp = 4`，大幅提升暗部与渐变过渡的编码精细度。
  - MP4 `colr` 与 HEVC SPS VUI 精准写入色彩空间与满幅范围元数据，主流剪辑调色软件可直接准确识别。

---

## 固件刷入方式

> [!IMPORTANT]
> 本固件采用**原厂标准 SLP 升级包格式（`NX1.bin`）**，直接通过相机自带的官方升级菜单完成校验与刷写，无需第三方工具。升级前请务必确认：
> 1. 使用**电量 ≥ 80%（建议满电）的原厂或健康电池**，升级全程切勿断电或拔卡；
> 2. SD 卡采用 **exFAT / FAT32** 格式，剩余空间 **≥ 1 GB**（建议使用机身格式化过的可靠品牌卡）；
> 3. **刷入前务必核对 SHA-256 哈希值**，切勿刷入损坏或不完整的文件。

### 刷机步骤
1. **下载固件**：前往 [Releases (`v1.42-r78`)](https://github.com/XiaKK0430/nx1-openfw/releases/tag/v1.42-r78) 下载 **`NX1.bin`**（若文件名带版本号，请重命名为 **`NX1.bin`**）。
2. **校验文件完整性**：
   - Windows PowerShell：
     ```powershell
     Get-FileHash .\NX1.bin -Algorithm SHA256
     ```
   - macOS / Linux：
     ```bash
     sha256sum NX1.bin
     ```
   - 确认输出与 **`4f78021e926e8468ab795fc1e3fe06b8ac0cc6edc21389b7efb4f15e7a04da26`** 完全一致。
3. **复制到 SD 卡根目录**：将 `NX1.bin` 直接放入 SD 卡根目录（例如 `<SD卡根目录>/NX1.bin`），安全弹出 SD 卡。
4. **相机内执行升级**：
   - 将 SD 卡插入 NX1，开机进入 **菜单（MENU）→ 设置（扳手图标）→ 设备信息（Device Information）→ 软件更新（Software Update）→ 机身固件更新（Body Firmware Update）**；
   - 确认版本后选择 **是（Yes）** 开始升级；
   - 升级耗时约 **4–6 分钟**，期间相机会自动重启两次且指示灯闪烁，**全程切勿关闭电源、按按键或取出电池/SD 卡**。
5. **完成与清理**：自动重启回到正常取景界面即刷入成功，建议随后删除 SD 卡根目录下的 `NX1.bin`。

---

## 系统架构与安全门控

```text
Samsung NX1 (DRIMe V SoC)
├── ARM Cortex-A9 (Tizen Linux 3.5.0) ─── RootFS (SLP Entry 7, LZOP ext4)
│   ├── di-camera-app           # 原生 LCD/EVF & HDMI 菜单、Log设置/锐度、自动ISO、像素映射、无镜头快门、时长解锁
│   ├── libuser-spec.so         # 私有键值扩展 (0x229 Tone / 0x22a Auto ISO Max / 0x22b Sharpness / 0x22c Parent)
│   ├── libmmfcore.so           # MP4 colr/VUI 元数据写入 + 事务性动态样本表扩容
│   ├── libmmfmodules.so        # Log/HLG HEVC 硬件编码参数 (Cb/Cr -4, Init QP -6, DBLK +6/+6)
│   ├── libmmutil_movie.so.0    # 全格式视频码率表 (+50%, 专业档 100 Mbps)
│   ├── usr_share_locale.squash # 完整中/英双语 GNU MO 菜单与弹窗本地化
│   └── /usr/bin/nx1-pixel-map.sh # 机身像素映射校准与三分区备份/回滚执行器
├── ARM Cortex-A7 (T-Kernel RTOS) ─────── rom.bin (SLP Entry 6)
│   ├── 硬件 Tone Curve / CC 3×3 矩阵 / Sony-EI -3 EV & HLG -1 EV
│   ├── 宽余量 PP_OOC + 1-ADU IPC WB1 + PP_AEAWB 补偿 + 平滑 PGA
│   ├── 平滑切模式门控 + Log Movie P 平顺 AE + Anti-Flicker（抗频闪）旁路
│   ├── 精确等效 ISO 降噪标定 (CNR / PP_BNR / NANR) + Log/HLG LSC 旁路 + Log 锐度 LUT
│   └── 4 道离线安全门控 (Cave 白名单 & RomInfo/SYSCONF 零篡改 / 静态引用扫描 / _sbrk&printf 隔离 / 控制流终结审计)
└── ARM Cortex-M4 (HEVC RC) ───────────── /usr/share/hevc/enc_m4.bin
    └── rc_min_qp = 4 (配对 Log/HLG Cb/Cr -4 编码)
```

- **不可变底线**：SLP 10 分区中，Entry `1 (vImage)`、`2 (bootloader)`、`3 (uImage)`、`4 (rImage)`、`5 (devicem4)`、`8 (opt)`、`9 (pcache)`、`10 (snapshot)` 严格保持逐字节不可变，仅更新受保护的 `Entry 6 (RTOS)` 与 `Entry 7 (RootFS)`，从架构源头保障引导链与独立 `rImage` 恢复分区安全。
- 更多深度架构说明详见：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

---

## 仓库目录结构

本项目按 **固件版本** 分类维护，版本目录内按 **独立新功能模块** 清晰划分：

```text
nx1-openfw/
├── README.md                           # 中文主文档
├── README_EN.md                        # English README
├── CHANGELOG.md                        # 版本发布摘要
├── LICENSE                             # MIT 协议与免责条款
├── docs/
│   ├── RELEASE_v1.42-r78.md            # v1.42 (R78) 正式发布说明与后期 LUT 指南
│   └── ARCHITECTURE.md                 # DRIMe V 架构与安全门控设计文档
├── 1.42/
│   ├── README.md                       # v1.42 总览与模块索引
│   ├── build/                          # R78 统一整合构建器、全量测试与 QEMU 6/6 准入证明
│   ├── log/                            # 【功能 1】S-Log2 / S-Log3 / HLG、锐度、色彩矩阵与降噪标定
│   ├── video-auto-iso/                 # 【功能 2】视频自动 ISO (800–25600)、手动 ISO 25600 与平顺视频 AE
│   ├── pixel-mapping/                  # 【功能 3】机身原生像素映射 (VFPN/坏点校准 + 一键恢复原厂)
│   ├── release-without-lens/           # 【功能 4】无镜头释放快门原生菜单开关
│   ├── recording-limit-unlock/         # 【功能 5】视频 29:59 录制时长破解与 MP4 动态索引扩容
│   └── video-bitrate/                  # 【功能 6】全格式码率提升与 Log/HLG HEVC 硬件编码增强
└── unbrick-recovery/                   # 【专题】免拆机四键变砖恢复步骤与底层引导链档案
    ├── README.md                       # 四键强制恢复操作步骤（已实机验证有效）
    ├── TECHNICAL_REPORT.md             # 底层引导链、rImage 恢复与 eMMC 分区技术报告
    └── scripts/unpack_boot.py          # uImage / vImage / rImage 离线解包与校验工具
```

---

## 变砖恢复

若因刷机异常导致机身黑屏、卡在开机画面或循环重启，可使用**已实机验证有效**的**免拆机四键强制恢复**进入独立 `rImage` 分区，通过 **exFAT 格式 SD 卡**根目录的 `nx1.bin` 自动重刷恢复：

- 完整准备要求、按键位置与注意事项请查看：**[unbrick-recovery/README.md](unbrick-recovery/README.md)**
- 底层 Bootloader 触发机制与 `rImage` 分析报告详见：**[unbrick-recovery/TECHNICAL_REPORT.md](unbrick-recovery/TECHNICAL_REPORT.md)**

---

## 离线构建与自动化验证

本仓库**不包含任何三星原厂受版权保护的二进制文件或固件镜像**。开发者需自备合法获取的原厂 NX1 基础固件，按以下步骤在 Windows + WSL (`Ubuntu-24.04` + `arm-linux-gnueabihf` + `squashfs-tools` + `e2fsprogs` + `qemu-arm`) 环境下复现并验证构建：

```powershell
# 1. 构建 R78 候选 RTOS 与用户态补丁镜像
$env:NX1_SOURCE_ROOT = "<你的本地原始构建基线目录>"
py -3.12 1.42/build/build_r30.py $env:NX1_SOURCE_ROOT image

# 2. 运行 Unicorn ARMv7/Thumb 指令级与 ELF 回归测试套件
$env:NX1_R30_BUILD_DIR = "<候选输出目录>"
py -3.12 -m pytest -q 1.42/build/test_r30.py 1.42/build/test_r32_ae.py

# 3. 封装 RootFS、重打包 SLP 容器并执行 QEMU 原厂升级器 6 项准入验证
py -3.12 1.42/build/build_r30.py $env:NX1_SOURCE_ROOT package
```

详细模块依赖与验证清单见 [1.42/README.md](1.42/README.md)。

---

## 免责声明与开源协议

- **免责声明**：本项目为独立开源社区技术研究与自研固件成果，与 **Samsung Electronics Co., Ltd.** 或 **Sony Group Corporation** 均无任何官方关联。任何涉及相机固件修改、像素映射校准或底层恢复的操作均存在不可预知的风险（包括但不限于设备变砖、校准数据损坏、存储卡数据丢失等）。所有固件、脚本与文档均按“现状（AS IS）”提供，不附带任何明示或暗示的担保；**您需自行承担下载、构建与刷入本固件的全部风险与后果**。
- **开源协议**：本仓库内所有原创补丁源码、ARM 汇编、构建脚本、自动化测试与技术文档采用 [MIT License](LICENSE) 开源发布。
- **致谢**：向所有曾推动无反相机开源固件与逆向研究的社区项目（Magic Lantern、CHDK、NX-KS 等）致敬。
