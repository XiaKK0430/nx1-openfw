# NX1-OpenFW v1.42 (Release R78)

本目录存放 **Samsung NX1 官方 v1.41 基线 → 自研 v1.42 (R78)** 的全部功能源码、ARMv7 汇编补丁、Unicorn/离线验证测试、构建编排工具与校验清单。

> [!IMPORTANT]
> 本仓库**不包含**任何三星专有闭源固件镜像（`.bin` / `.so` / `.ko` / 官方维修手册）。直接可刷入相机的完整固件包 `NX1.bin`（`410,608,372` 字节，SHA-256 `4f78021e926e8468ab795fc1e3fe06b8ac0cc6edc21389b7efb4f15e7a04da26`）发布于 GitHub Releases 页面（Tag: `v1.42-r78`）。

---

## 目录与功能模块索引

| 子目录 | 功能模块 | 核心改动目标 | 说明文档 |
|---|---|---|---|
| [`log/`](log/) | **S-Log2 / S-Log3 / HLG 管线** | `rom.bin` (A7 RTOS) + `di-camera-app` + `libmmfcore.so` + `libuser-spec.so` | [log/README.md](log/README.md) |
| [`video-auto-iso/`](video-auto-iso/) | **视频自动 ISO (800–25600) & 曝光系统** | `di-camera-app` + `libuser-spec.so` + `rom.bin` (Movie P AE) | [video-auto-iso/README.md](video-auto-iso/README.md) |
| [`pixel-mapping/`](pixel-mapping/) | **机内像素映射（VFPN & DEFECT）与出厂恢复** | `di-camera-app` (`0x4d2000` RX cave) + `/usr/bin/nx1-pixel-map.sh` | [pixel-mapping/README.md](pixel-mapping/README.md) |
| [`release-without-lens/`](release-without-lens/) | **无镜头释放快门（Custom 菜单）** | `di-camera-app` (12 组 LCD/EVF + HDMI Custom 菜单，ID `0x9d0`) | [release-without-lens/README.md](release-without-lens/README.md) |
| [`recording-limit-unlock/`](recording-limit-unlock/) | **解除 29:59 录影时长限制 & MP4 索引扩容** | `di-camera-app` + `libmmfcore.so` (分块堆扩容) | [recording-limit-unlock/README.md](recording-limit-unlock/README.md) |
| [`video-bitrate/`](video-bitrate/) | **全格式码率提升 +50%（100 Mbps）与 Log/HLG HEVC 调优** | `libmmutil_movie.so.0` + `libmmfmodules.so` + `enc_m4.bin` | [video-bitrate/README.md](video-bitrate/README.md) |
| [`build/`](build/) | **R78 统一构建脚本、SLP 打包库、测试与验收证明** | `build_r30.py`, `nx142/`, `package-r78-proof.json`, `r78-build-manifest.json` | 见下方构建说明 |

---

## SLP 分区与组件修改边界

NX1 官方升级包 `NX1.bin` 采用 10-entry SLP 容器格式。**v1.42 (R78) 严格保持 8 个关键底层条目零字节改动**，仅修改 Entry 6（A7 RTOS）与 Entry 7（RootFS）：

| SLP 条目 | 逻辑镜像 | 目标分区 | v1.42 (R78) 状态 |
|---|---|---|---|
| Entry 1 (`01_p01.bin`) | `vImage` | 临时升级内核 | **原版未动（Bit-Exact）** |
| Entry 2 (`02_ECEC865.bin`) | `bootloader.bin` | `/dev/mmcblk0boot0` | **原版未动（Bit-Exact）** |
| Entry 3 (`03_p03.bin`) | `uImage` | `/dev/mmcblk0p6` | **原版未动（Bit-Exact）** |
| Entry 4 (`04_p04.bin`) | `rImage` | `/dev/mmcblk0p13` | **原版未动（Bit-Exact）** |
| Entry 5 (`05_p05.bin`) | `devicem4.bin` | `/dev/mmcblk0boot1` | **原版未动（Bit-Exact）** |
| **Entry 6 (`06_p06.bin`)** | **`rom.bin`** | **`/dev/mmcblk0p7`** | **已修补**（SHA-256 `15d989a1...`） |
| **Entry 7 (`07_p07.bin`)** | **`rootfs.img`** | **`/dev/mmcblk0p10`** | **已修补**（SHA-256 `f95f84d3...`，LZOP 仅改写 71 块） |
| Entry 8 (`08_p08.bin`) | `opt.img` | `/dev/mmcblk0p11` | **原版未动（Bit-Exact）** |
| Entry 9 (`09_p09.bin`) | `pcache.list` | `/dev/mmcblk0p12` | **原版未动（Bit-Exact）** |
| Entry 10 (`10_p10.bin`) | `snapshot.img` | `/dev/mmcblk0p9` | **原版未动（Bit-Exact）** |

Entry 7 RootFS 中被更新的文件（全部保留原 inode 号、权限位及 `security.SMACK64` 标签）：

1. `/usr/bin/di-camera-app`（32 KiB 扩展 RX 代码洞 `0x4d2000..0x4da000`，仅用 5,340 B）
2. `/usr/lib/libuser-spec.so`（扩展 Key `0x229` / `0x22a` / `0x22b` / `0x22c` + 手动 ISO 25600）
3. `/usr/lib/libmmfcore.so`（Full-Range/VUI 元数据写入 + 216k+ 样本表事务性动态扩容）
4. `/usr/lib/libmmfmodules.so`（Log/HLG HEVC 编码参数：`Cb/Cr -4`, `Init QP -6`, `DBLK +6/+6`）
5. `/usr/lib/libmmutil_movie.so.0`（27 处全格式码率提升 +50%，Pro 档 100 Mbps 封顶）
6. `/usr/share/hevc/enc_m4.bin`（硬件编码器 `rc_min_qp = 4`）
7. `/usr/bin/nx1-pixel-map.sh`（新增引导式像素映射与出厂校准备份/恢复脚本，`0755`，`SMACK64=_`）
8. `/usr/share/locale/zh_CN/LC_MESSAGES/di-camera-app.mo` & `en`（完整中/英文菜单及弹窗文案）
9. `/etc/version.info`（版本号升级为 `1.42`）

---

## 本地离线复现与验收流程

构建需要你自行准备三星官方 NX1 v1.41 原版固件提取出的基线文件，并在 Linux 或 Windows + WSL (`Ubuntu-24.04`) 环境中安装：

- `arm-linux-gnueabihf-as` / `arm-linux-gnueabihf-ld` / `arm-linux-gnueabihf-objcopy`
- `e2fsprogs` (`debugfs`, `e2fsck`)
- `qemu-arm`（用于加载 NX1 原厂 `libfirmware-upgrade.so` 进行 6 项升级器入场校验）
- Python 3.10+ 与 `unicorn`（用于 ARMv7 仿真单元测试）

```bash
# 1. 构建 R78 RTOS 与用户态补丁镜像并输出 r78-build-manifest.json
python 1.42/build/build_r30.py <NX1_SOURCE_ROOT> image --out-dir <OUT_DIR>

# 2. 注入 RootFS、重打包 SLP 并通过 QEMU 原厂升级器 6/6 校验
python 1.42/build/build_r30.py <NX1_SOURCE_ROOT> package --out-dir <OUT_DIR>
```

构建完成后，脚本会生成 `package-r78-proof.json` 并验证以下 6 项 QEMU 入场检查全部为 `true`：
`fw_get_fw_info_rc == 0`、`fw_check_crc_rc == 0`、`fw_check_img_rc == 0`、`fw_get_version == "1.42"`、全部 10 个 SLP 分区 CRC32 校验通过、以及 `e2fsck` 零告警且 SMACK64 属性完整。
