# 视频自动 ISO（800–25600）与 Movie P 平滑自动曝光（v1.42 R78）

本模块为 Samsung NX1 提供完整的视频自动 ISO 上限调节（800–25600）、手动视频 ISO 25600 扩展、全入口 ISO 上下限联动约束，以及针对 Log 拍摄优化的 Movie P 平滑自动曝光策略。

---

## 核心功能

### 1. 独立视频自动 ISO 上限菜单（`0x22a`）
- 在视频菜单提供 **自动 ISO 范围（Movie Auto ISO Range，Key `0x22a`）**，支持 **1/3 EV 步进**，覆盖 **ISO 800 ~ ISO 25600**（索引 `0..15`，默认索引 `9 = ISO 6400`）：
  `800 / 1000 / 1250 / 1600 / 2000 / 2500 / 3200 / 4000 / 5000 / 6400 / 8000 / 10000 / 12800 / 16000 / 20000 / 25600`
- 独立持久化存储（断电不丢失），与静态拍照自动 ISO 完全隔离，并实时通过 `MCB 0x116b` 同步至 A7 RTOS 自动曝光引擎。

### 2. 视频手动 ISO 扩展至 25600
- 视频模式下的手动 ISO 菜单（1 EV 与 1/3 EV 两套档位）与机身物理拨轮最高可设定至 **ISO 25600**。

### 3. 全入口视频 ISO 上下限一致联动
- 在进入视频待机、切换伽玛曲线、更改自动 ISO 上限、操作 ISO 快捷键/菜单或转动物理拨轮时，统一将当前视频 ISO 合法约束在 **`[当前 Log 最低起步 ISO .. 自动 ISO 上限]`** 区间内（S-Log2/3 起步 800、HLG 起步 200），同时保留 `Auto` 模式与静态拍照界面 100% 独立不受影响。

### 4. Log 视频 P 档平滑自动曝光与 Anti-Flicker（抗频闪）旁路
- **ISO 优先曝光策略与光圈滞回**：优先在设定的自动 ISO 区间内调节感光度并维持光圈稳定（`+0.25 EV` 滞回窗口、保留最大缩至 `f/8.0` 保护）。
- **平滑光圈过渡与入镜快速收敛**：录制中按 `±0.25 EV` 平滑调整曝光，进入视频待机首帧快速完成目标曝光收敛。
- **Anti-Flicker（抗频闪）快门量化旁路**：在 Log 模式下旁路 Anti-Flicker（抗频闪）快门阶跃限制，保障曝光连续平滑。

---

## 源码文件清单

| 文件 | 作用 |
|---|---|
| [`build_video_controls.py`](build_video_controls.py) | 视频控制组件构建器（`libuser-spec.so` `0x22a` + 手动 ISO 25600 + 录影时长解除 + `libmmfcore.so` 扩容） |
| [`iso_floor_userland.S`](iso_floor_userland.S) | 用户态视频 ISO 下限（Log 800 / HLG 200）汇编实现 |
| [`preflight.py`](preflight.py) | 基线 ELF 符号与偏移预检脚本 |
| [`test_video_controls.py`](test_video_controls.py) | Unicorn ARMv7 仿真测试套件 |

> 注：视频待机/拨轮/快捷键完整联动汇编位于 [`../pixel-mapping/r71_app_cave.S`](../pixel-mapping/r71_app_cave.S)（`r76_*` 符号组），由 [`../build/build_r30.py`](../build/build_r30.py) 统一构建。
