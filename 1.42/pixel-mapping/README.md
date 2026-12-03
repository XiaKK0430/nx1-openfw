# 机内像素映射（VFPN & DEFECT 坏点校准）与出厂恢复（v1.42 R78）

随着 CMOS 传感器长期使用与环境温度变化，NX1 可能出现新增坏点（热噪/亮像素）或高 ISO 垂直条纹（VFPN）。三星官方原版固件仅在维修厂 **Service Manual Section 8-8** 通过专用工程脚本调用 `dfmsd` 执行该校准，普通用户无法在机内触发。

**NX1-OpenFW v1.42 (R78)** 在机身原生 **设置（Setup）菜单** 中完整集成了安全的引导式 **像素映射（Pixel Mapping）** 及一键 **恢复出厂映射（Restore Pixel Map）**，全程**无需拆机、无需 SD 卡工程脚本、不重置任何个人相机参数**。

---

## 机内菜单入口与操作流程

菜单路径：**MENU → 设置（扳手图标）→ 传感器清洁 下方 → 像素映射（Pixel Mapping）**（LCD、EVF 与 HDMI 输出菜单均同步支持）：

### 1. 执行像素映射（开始像素映射 / Start Pixel Mapping）
1. **准备**：确保电量 **≥ 50%**；**取下镜头并盖紧原厂机身盖**（建议在阴凉暗处操作，确保 CMOS 完全无漏光）。
2. 选择 **开始像素映射**，系统弹出原生双键确认框（默认高亮“否”防误触）。
3. 确认“是”后：
   - 机身屏蔽按键输入并暂停自动休眠计时器，弹出原厂旋转等待提示框（`正在执行像素映射，请勿关机...`）。
   - 后台独立 `pthread` 线程调用 `/usr/bin/nx1-pixel-map.sh` 执行官方标准校准流程（约 **3–6 分钟**）。
   - 完成后自动解除按键屏蔽并弹出成功/失败提示框；**重启相机后新校准数据生效**。

### 2. 一键恢复出厂校准（恢复像素映射 / Restore Pixel Map）
- 首次执行像素映射前，脚本会自动把你机身原厂的 3 个传感器校准分区做成**不可变出厂备份**，保存在 `/opt/share/dfms/nx1_pm_backup/factory/`（该目录被三星 `/usr/sbin/restore_files.sh` 明确列为固件升级保留区，刷机不丢失）。
- 随时可在 **像素映射 → 恢复像素映射** 中一键还原回首次校准前的原厂状态（恢复过程中先在 tmpfs 快照当前数据，若写入异常自动回滚）。

---

## 6 重数据安全防护机制（`nx1-pixel-map.sh`）

1. **互斥文件锁**：`/tmp/nx1_pixel_map.lock` 杜绝并发重复执行。
2. **绝不调用 `system_reset`**：与维修厂整机初始化不同，本脚本零触碰用户自定义按键、Wi-Fi、菜单偏好与日期设置。
3. **写前校验 3 分区完整备份**：通过原厂 `prefman` 读取并严格校验字节长度与 `33003300` 魔数头后，才允许启动 `dfmsd`：
   - `adj_vfpn`（ID `8`）：精确 `24,064` 字节
   - `adj_dpc`（ID `10`）：精确 `5,246,976` 字节
   - `adj_dpc2`（ID `11`）：精确 `1,049,600` 字节
4. **不可变首次出厂副本**：首次运行时永久写入 `/opt/share/dfms/nx1_pm_backup/factory/` 并二次回读校验；若备份校验失败则立即中止，零写入 eMMC。
5. **官方标准命令序列（零 SD 卡依赖）**：通过 `dfmsd --card /tmp/nx1_pixel_map.adj` 依次执行：
   - `control osd off`（抑制工程网格 OSD 残留）
   - `sys_param nolens on` / `sys_param display_save off`（结束后自动恢复用户原有的“无镜头释放快门”设置）
   - `vfpn adjust`（垂直固定模式噪声校准）
   - `defect_pixel adjust 30000 150000 1000000`（三档曝光时间坏点检测与映射）
   - `osd clear all`（立即清理 RTOS IPCC 工厂 OSD）
6. **严格双项 `resp : OK` 判定与故障自动回滚**：实时解析本次新增的 `/opt/share/dfms/dfms.log` 日志片段，**只有同时确认 `vfpn adjust` 与 `defect_pixel adjust` 均返回 `resp : OK`** 才视为成功；任何 NG、超时（默认 600 秒）或意外中断均在 `trap cleanup` 中自动回写运行前备份并 `sync`。

---

## 实现架构与关键偏移

- **扩展 RX 代码洞**：`build_r30.py` 将 `di-camera-app` 的 `PT_LOAD[0]`（RX 段）在文件偏移 `0x4ca000` 处扩展 `+0x8000`（32 KiB，VA `0x4d2000..0x4da000`），同时后移 `PT_LOAD[1]` 与 `PT_DYNAMIC` 文件偏移并保持所有既有虚拟地址 100% 不变；`.bss` 扩展至 `0x65e200` 存放重定位后的 29 行 Setup 菜单（LCD/EVF `0x5d8388` 共 26 个父槽位、HDMI `0x603004` 共 26 个父槽位）。
- **无冲突 UI ID**：
  - `0x320` (`ID_PM_PARENT`)：一级展开行“像素映射”
  - `0x321` (`ID_PM_START`)：二级动作项“开始像素映射”
  - `0x322` (`ID_PM_RESTORE`)：二级动作项“恢复像素映射”
- **线程安全回主循环（GLib `g_idle_add`）**：后台校准线程绝不直接操作 UI，结束后通过 `g_idle_add(r71_pm_finish_idle)` 回到主线程关闭等待框、解除按键屏蔽、恢复电源计时器并弹出最终结果提示。

---

## 源码文件清单

| 文件 | 作用 |
|---|---|
| [`nx1-pixel-map.sh`](nx1-pixel-map.sh) | 安装于 `/usr/bin/nx1-pixel-map.sh`（`0755`, `SMACK64=_`）的像素映射与出厂恢复执行脚本 |
| [`r71_app_cave.S`](r71_app_cave.S) | 32 KiB 扩展 RX 代码洞汇编：承载像素映射 UI/线程/弹窗、`无镜头释放快门`（12 组 Custom 菜单）及 R76 视频待机 ISO 钳位 |
