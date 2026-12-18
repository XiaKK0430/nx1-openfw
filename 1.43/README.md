# NX1-OpenFW v1.43 (Release r128)

本目录存放 **Samsung NX1 自研固件 v1.43 (`r128`)** 的全部新增功能源码、ARMv7 / Thumb-2 汇编补丁、Linux 内核模块、预加载写入库、QEMU/Unicorn 离线验证测试、构建脚本与校验清单。

**v1.43 (`r128`) 完整继承 v1.42 (`R78`) 的全部视频与机身增强功能**（S-Log2 / S-Log3 / HLG 与 Log 锐度、视频自动 ISO 800–25600 与手动 ISO 25600、无镜头释放快门、解除 29:59 录影时长限制、全格式视频码率 +50% / Pro 100 Mbps 与 HEVC 增强），并将 v1.42 的“像素映射”升级整合进全新的 **传感器底噪校准**，同时新增 **UHS-II 卡速与连拍全链路优化** 与 **外版机原生简体中文解锁**。

> [!IMPORTANT]
> 本仓库**不包含**任何三星专有闭源固件镜像（`.bin` / `.so` / `.ko` / 官方维修手册）。直接可刷入相机的完整固件包 `NX1.bin`（`412,321,160` 字节，SHA-256 `96cc96f16cbf64f7b7fce2e46e897ca464e4c2a6c2c3cfe0296e1e033aa623e5`）发布于 GitHub Releases 页面（Tag: `v1.43-r128`）。

---

## 目录与功能模块索引

| 子目录 | 功能模块 | 核心改动目标 | 说明文档 |
|---|---|---|---|
| [`sensor-noise-calibration/`](sensor-noise-calibration/) | **传感器底噪校准（含像素映射升级整合）** | `rom.bin` (A7 2D 偏置硬件扣除引擎) + `di-camera-app` (`0x4d2000` RX cave + 肩屏 `1-2-3` 修复) + `/usr/bin/nx1-bias-daemon` + `/usr/bin/nx1-pixel-map.sh` | [sensor-noise-calibration/README.md](sensor-noise-calibration/README.md) |
| [`uhs2-burst-optimization/`](uhs2-burst-optimization/) | **UHS-II 卡速解锁与全链路连拍优化** | 3 个可逆内核模块 (`nx1_uhs2_unlock.ko` / `nx1_exfat_fast.ko` / `nx1_burst_ext.ko`) + `libnx1_burst_qd2.so` + `rom.bin` (Plan A 内存池 + `r118b–r121` JPG 后端优化) | [uhs2-burst-optimization/README.md](uhs2-burst-optimization/README.md) |
| [`simplified-chinese-unlock/`](simplified-chinese-unlock/) | **外版机原生简体中文解锁** | `di-camera-app` (`CAPPGUIMenuView::isVisibleLanguage` @ `0x386d60` 单指令补丁) + `en` / `zh_CN` 语言包 | [simplified-chinese-unlock/README.md](simplified-chinese-unlock/README.md) |
| [`build/`](build/) | **v1.43 (`r128`) 构建、审计、差异与离线验收证明** | `build_r80.py`, `test_r80.py`, `build128.py`, `exfat128.py`, `container128.py`, `audit128.py`, `release128.py`, `package-r128-proof.json` | 见下方构建说明 |

> 继承自 v1.42 (`R78`) 的视频 Log / HLG、自动 ISO、无镜头快门、录影时长解除、视频码率与 HEVC 优化源码位于 [`../1.42/`](../1.42/)。

---

## SLP 分区与组件修改边界

NX1 官方升级包 `NX1.bin` 采用 10-entry SLP 容器格式。**v1.43 (`r128`) 严格保持全部 5 个底层引导/内核分区及 `opt`/`pcache` 共 7 个条目零字节改动（与官方原厂 v1.41 逐字节一致）**，无需触碰 Linux 内核分区 Entry 3：

| SLP 条目 | 逻辑镜像 | 目标分区 | v1.43 (`r128`) 状态 |
|---|---|---|---|
| Entry 1 (`01_p01.bin`) | `vImage` | 临时升级内核 | **原版未动（Bit-Exact）** |
| Entry 2 (`02_ECEC865.bin`) | `bootloader.bin` | `/dev/mmcblk0boot0` | **原版未动（Bit-Exact）** |
| Entry 3 (`03_p03.bin`) | `uImage` | `/dev/mmcblk0p6` | **原版未动（Bit-Exact）** |
| Entry 4 (`04_p04.bin`) | `rImage` | `/dev/mmcblk0p13` | **原版未动（Bit-Exact）** |
| Entry 5 (`05_p05.bin`) | `devicem4.bin` | `/dev/mmcblk0boot1` | **原版未动（Bit-Exact）** |
| **Entry 6 (`06_p06.bin`)** | **`rom.bin`** | **`/dev/mmcblk0p7`** | **已修补**（SHA-256 `e3386ac3...`：含 R78 全部补丁 + 2D 偏置扣除 + Plan A 连拍池 + `r118b–r121` JPG 后端优化） |
| **Entry 7 (`07_p07.bin`)** | **`rootfs.img`** | **`/dev/mmcblk0p10`** | **已修补**（SHA-256 `5b47cef8...`，`e2fsck = 0`，20,416 路径、582 语言文件完整） |
| Entry 8 (`08_p08.bin`) | `opt.img` | `/dev/mmcblk0p11` | **原版未动（Bit-Exact）** |
| Entry 9 (`09_p09.bin`) | `pcache.list` | `/dev/mmcblk0p12` | **原版未动（Bit-Exact）** |
| **Entry 10 (`10_p10.bin`)** | **`snapshot.img`** | **`/dev/mmcblk0p9`** | **首块休眠签名置无效**（强制刷机后首次开机干净冷启动加载新服务与模块，其余 599 块原样保留） |

### Entry 7 RootFS 中相对 v1.42 (`R78`) 新增/更新的关键文件

全部保留原厂文件权限、`uid/gid = 0` 及 `security.SMACK64="_"` 安全标签：

1. `/usr/bin/di-camera-app`：更新扩展 RX 代码洞（`0x4d2000`，占用 `6,188 / 32,768 B`）承载「传感器底噪校准」合并菜单与升级后肩屏 `1-2-3` 清除修复，并在 `0x386d60` 应用单指令外版机简体中文解锁。
2. `/usr/share/usr_share_locale.squash`：更新 `en` 与 `zh_CN` 的 `di-camera-app.mo`（其余 580 个语言文件逐字节一致）。
3. `/etc/version.info`：版本号更新为 `1.43`。
4. `/usr/bin/nx1-pixel-map.sh`：升级为两阶段「像素映射 + 32 帧 2D 偏置采集」与统一开关切换脚本。
5. `/usr/bin/nx1-bias-daemon` 与 `nx1-bias-daemon.service`：静态链接 ARM32 守护进程（负责暗场叠加、5 层防漏光校验、快速 prefman 切表、STR 休眠全量 CRC32 缓存复用）。
6. `/lib/modules/3.5.0/nx1_uhs2_unlock.ko`：解除三星 2014 年 5 卡白名单限制，全卡按真实能力启用 UHS-II `HD312`。
7. `/lib/modules/3.5.0/nx1_exfat_fast.ko`（`r128` 最终版）：exFAT 连续簇批量分配 + Direct BIO 直写 + 新文件首簇分配前目录项预检修复。
8. `/lib/modules/3.5.0/nx1_burst_ext.ko`：连拍 CMA 延迟扩展池（闲时归零）+ 连拍自动温和提频 `M=140`（`ISP 336 MHz` / `RCLK 62.2 MHz`，安全监护与完拍自动回落 `M=117`）。
9. `/usr/lib/libnx1_burst_qd2.so`（`r128` 最终版）及 `di-camera-app.service.d/10-nx1-burst-qd2.conf`：双写线程 `QD=2`、500 ms 延迟 `sync()` 合并、RAW+JPG 配对去重预览，以及 `r128` 同步回退失败记录与前序延迟同步防阻塞修复。
10. `/usr/lib/systemd/system/nx1-uhs2-unlock.service` 与 `/usr/lib/udev/rules.d/60-nx1-sd-noop.rules`：系统早期加载存储模块并将 SD 卡默认调度器切换为 `noop`。

---

## 本地离线复现与验证

需要自行准备三星官方 NX1 v1.41 基线提取目录（通过环境变量 `NX1_SOURCE_ROOT`、`NX1_R78_DIR`、`NX1_R117_DIR` 指定）及 Linux / WSL (`Ubuntu-24.04`) 交叉编译与仿真环境：

- `arm-linux-gnueabihf-gcc` / `as` / `ld` / `objcopy` / `nm` / `readelf`
- `e2fsprogs` (`debugfs`, `e2fsck`)
- `qemu-arm`（用于加载 ARM32 模块测试及原厂 `libfirmware-upgrade.so` 准入校验）
- Python 3.10+、`pytest` 与 `unicorn`（ARMv7 Cortex-A7 仿真）

离线验收证明已归档于 [`build/package-r128-proof.json`](build/package-r128-proof.json)，包含：
- **5 项 ARM32 QEMU 定向套件**：`libnx1_burst_qd2.so`（真实相机 glibc-2.13 仿真）、`nx1_burst_ext.ko`、`nx1_uhs2_unlock.ko`、`nx1_exfat_fast.ko`（2 项新增目录读错注入 + 29 项继承场景）、RTOS Plan A 26 项内联补丁全路径测试；
- **80 组 RTOS 连拍内存分配决策仿真**（[`uhs2-burst-optimization/memory128.py`](uhs2-burst-optimization/memory128.py)）；
- **85 项历史继承 RTOS 回归检查**；
- **QEMU 原厂升级器全项准入校验**：10/10 分区 CRC 通过、`1.41 / 1.42 → 1.43` 及同版 `1.43` 升级规则通过、错误机型与非法版本拒绝通过、`e2fsck` 零告警。
