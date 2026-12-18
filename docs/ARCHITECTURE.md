# NX1-OpenFW 系统架构与安全设计说明

本文档说明 Samsung NX1（DRIMe V 平台）的多核软件架构、SLP 固件打包格式，以及 **NX1-OpenFW (`v1.42 · R78` → `v1.43 · r128`)** 所遵循的工程约束与离线安全门控体系。

---

## 1. DRIMe V 三核异构架构

Samsung NX1 由三套协同工作的处理器子系统组成，各自承担清晰职责：

| 处理器子系统 | 运行环境 | 固件载体 | NX1-OpenFW 改造范围 |
| :--- | :--- | :--- | :--- |
| **ARM Cortex-A9** | Tizen Linux 3.5.0 | `SLP Entry 7` (`rootfs.img`, LZOP 压缩 ext4) | **v1.42**：`di-camera-app`、`libuser-spec.so`、`libmmfcore.so`、`libmmfmodules.so`、`libmmutil_movie.so.0`、`usr_share_locale.squash`、`/usr/bin/nx1-pixel-map.sh`<br>**v1.43 新增**：`/usr/bin/nx1-bias-daemon`、3 个零内核分区修改内核模块（`nx1_uhs2_unlock.ko` / `nx1_exfat_fast.ko` / `nx1_burst_ext.ko`）、`LD_PRELOAD` 写入加速库 `libnx1_burst_qd2.so`、`udev noop` 规则、全区简体中文单指令解锁 |
| **ARM Cortex-A7** | T-Kernel RTOS | `SLP Entry 6` (`rom.bin`, 11.75 MiB 裸机影像) | **v1.42**：硬件 Tone Curve / CC 矩阵 / Sony-EI & HLG 曝光控制 / OOC+WB1+AWB / 降噪标定 / LSC 旁路 / Log 锐度 LUT / 切模式防闪白 / CAF & PAF 补偿<br>**v1.43 新增**：2D 暗场偏置硬件原地扣除引擎（`0x80153200..0x80154bff` + 邮箱 `0x80154c00`）、Plan A 26 处连拍池与 1-pass RAW 预览内联补丁、`r118b–r121` JPG 后端交接与日志流水线优化 |
| **ARM Cortex-M4** | HEVC 硬件编码码控固件 | RootFS 内 `/usr/share/hevc/enc_m4.bin` | `rc_min_qp: 6 → 4`（配对 Log/HLG `Cb/Cr QP Offset = -4` 防止 `QP_c < 0` 下溢） |

A9 Linux 与 A7 RTOS 之间通过 **MCB（邮箱控制总线，例如 `0x116b` 消息）** 与 DDR3 共享邮箱（`0x80154c00`）同步拍摄模式、Log 档位、自动 ISO 上限、锐度及 2D 底噪偏置校准状态；A9 端编码框架（`mmf`）负责驱动 M4 硬件 HEVC 编码器，拍照存储链路通过 `/dev/blk_burst` + `libnx1_burst_qd2.so` + 三个内核模块协同高速落盘。

---

## 2. SLP 10 分区容器与不可变分区底线

NX1 官方升级包 `NX1.bin` 采用三星 `SLP\0` 容器格式（含 10 个条目，每条带取反 CRC32 校验）：

| Entry | 逻辑名称 | 目标存储设备 | NX1-OpenFW 修改策略 |
| :---: | :--- | :--- | :--- |
| 1 | `vImage` | 临时升级内核（写入 `uImage` 槽） | **严格不可变**（SHA-256 / CRC / 偏移逐字节锁死） |
| 2 | `bootloader.bin` | `/dev/mmcblk0boot0` | **严格不可变** |
| 3 | `uImage` | `/dev/mmcblk0p6`（主 Linux 内核） | **严格不可变**（v1.43 全部内核扩展均以 RootFS 动态加载 `.ko` 实现） |
| 4 | `rImage` | `/dev/mmcblk0p13`（独立恢复 Linux） | **严格不可变** |
| 5 | `devicem4.bin` | `/dev/mmcblk0boot1`（早期设备初始化 M4） | **严格不可变** |
| **6** | **`rom.bin`** | **`/dev/mmcblk0p7`（A7 RTOS）** | **受 4 道安全门控与 Unicorn/QEMU 回归保护的补丁目标** |
| **7** | **`rootfs.img`** | **`/dev/mmcblk0p10`（LZOP ext4 RootFS）** | **原位块替换 + SMACK64/权限/inode 完整保留 + `e2fsck=0`** |
| 8 | `opt.img` | `/dev/mmcblk0p11` | **严格不可变** |
| 9 | `pcache.list` | `/dev/mmcblk0p12` | **严格不可变** |
| **10** | **`snapshot.img`** | **`/dev/mmcblk0p9`** | **v1.42**：保持基线有效快照；**v1.43**：仅将首块 `S1SUSPEND` 签名置无效以保证刷机后首次干净冷启动加载新服务与内核模块（其余 599 块原样保留） |

> 保持 Entry 1–5 逐字节不变的意义在于：**即使未来发生用户态或 RTOS 层面的异常，底层 Bootloader、早期 M4 初始化与独立 `rImage` 恢复内核也完全不受破坏**。

---

## 3. RTOS 4 道离线安全门控（Safety Gates）

在 `1.42/build/build_r30.py` 与 `1.42/build/test_r30.py` 中，每一次 RTOS 构建都必须强制通过全部 4 道安全门控，任何一项违背即中止构建：

1. **Safety Gate 1（Cave 白名单 + RomInfo/SYSCONF/DEVCONF 锁定）**：
   - 所有新增代码洞必须严格落在白名单区间 `(0x8000a3ac..0x80011000)` 或 `(0x80011504..0x80011600)`；
   - T-Kernel 引导配置区 `0x80011000..0x80011503`（`RomInfo` / `SYSCONF` / `DEVCONF`）必须与原厂 RTOS 逐字节一致。
2. **Safety Gate 2（全二进制静态邻域引用扫描）**：
   - 对原厂 RTOS 全镜像扫描 32 位字常量，确保任何新代码洞前后 ±16 字节范围内不存在未知静态地址引用。
3. **Safety Gate 3（`_sbrk` 启动堆与 `printf` BSS 防撞保护）**：
   - 严禁任何新代码或字面量池引用 `_sbrk` 堆区间（`0x81dc2f40..0x81dc6f40`）或 `printf` BSS（`0x813c905c..0x813c90c0`）；
   - 仅使用经验证的 20 字节死 CRT 零区 `0x813c9048..0x813c905b` 存放黑电平滤波器状态，并在 Unicorn 写监视钩子中实测零越界写入。
4. **Safety Gate 4（控制流无条件终结器与分支/字面量审计）**：
   - 每个新启用的零填充代码洞，其前序非零指令必须是无条件 ARM 控制流终结器（`b`、`bx lr`、`pop {..., pc}`、`ldr pc, [sp], #4`），杜绝误踩条件分支 NOP 穿透区或数据表（避免死机）；且全镜像零 `b/bl`/PC 相对 `ldr/adr`/静态引用落入该区间。

---

## 4. Userland ELF 扩展与 RootFS 无损封装

- **`di-camera-app` 32 KiB 独立 RX 段扩展（R71–R78）**：在文件偏移 `0x4ca000` 插入 `+0x8000` 字节对齐的 RX 空间（`VA 0x4d2000..0x4da000`），同步平移后续 `PT_LOAD[1]`（RW）与 `PT_DYNAMIC` 及节表文件偏移，使**原厂所有指令与数据虚拟地址 100% 保持不变**，并重新计算刷新 GNU Build-ID。
- **RootFS 封装**：在 WSL Linux 环境下使用 `e2fsprogs` (`debugfs`) 原位写入目标 ELF 与脚本，严格保留 `SMACK64="_"` 扩展属性与 Unix 权限位，仅对变更的 LZOP 压缩块重新封装（R78 仅变更 148 个块），不破坏其他任何系统文件。
- **QEMU 实机升级器 6 项准入验证**：调用 NX1 原厂 `libfirmware-upgrade.so` 在 `qemu-arm` 中对最终 `NX1.bin` 执行 6 项真实校验：
  1. `native_fw_validate_passed`: 原厂固件头与结构验证通过
  2. `native_crc_all_entries`: 全部 10 个 SLP 分区 CRC 校验通过
  3. `ui_body_rule_passed`: UI 机身升级准入规则通过
  4. `actual_ui_function_executed`: 实际升级检查函数执行通过
  5. `wrong_project_rejected`: 错误机型拒绝测试通过
  6. `downgrade_rejected`: 非法降级保护测试通过
