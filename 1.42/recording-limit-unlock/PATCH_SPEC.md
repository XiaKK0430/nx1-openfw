# 录制时长解除与 `libmmfcore.so` 动态扩容补丁规格

本规格书列出 v1.42 (R78) 中解除 29:59 录影上限所涉及的全部二进制修补点与内存生命周期保证，对应代码位于 [`../video-auto-iso/build_video_controls.py`](../video-auto-iso/build_video_controls.py)。

---

## 1. `di-camera-app`（4 处应用层修补）

所有偏移以 `di-camera-app` 的加载基址 `VA = file_offset + 0x8000` 计：

| 虚拟地址（VA） | 文件偏移 | 原指令字节（LE） | 修补指令 | 作用 |
|---|---|---|---|---|
| `0x001140C8` | `0x10C0C8` | `03 70 a0 a1` (`movge r7, r3`) | `00 f0 20 e3` (`nop`) | 移除 `min(remain_sec, 1799)` 钳位 |
| `0x001140D0` | `0x10C0D0` | `2f 00 00 0a` (`beq ...`) | `b 0x00114194` | 将真实单文件可录秒数保留至 `UI_0x259` OSD |
| `0x001141B8` | `0x10C1B8` | `07 10 a0 e1` (`mov r1, r7`) | `bl set_camcorder_time_limit` | 向下层录像服务传入 `0x7fffffff` 无限时长上限 |
| `0x0024AC44` | `0x242C44` | `cf 09 00 e3` (`mov r0, #...`) | `b 0x0024AC78` | 跳过 29:59 淡出自动停录；保留 `MAX_SIZE` 与高温保护分支 |

> **注**：`UI_0x259`（单文件可录秒数）与 `UI_0x258`（整卡可录秒数）在 exFAT 下保持真实值对齐（`> 1799` 且不会错误溢出为 `0x7fffffff`），已由 `../video-auto-iso/test_video_controls.py` 中 Unicorn 仿真断言验证。

---

## 2. `libmmfcore.so`（事务性 MP4 样本表扩容）

原版 `libmmfcore.so` 在 `cMP4Writer` 中预分配的样本表在连续录影超过 ~216,000 样本后会耗尽。补丁在 RX 段尾部无冲突零区 **`0x4FB60..0x4FCFC`**（完全独立于 S-Log VUI 色彩补丁所在的 `0x4F944..0x4FB5C`）注入扩容与清理代码：

| 偏移 | 原指令字节（LE） | 修补目标 | 作用 |
|---|---|---|---|
| `PH[1]` (`0x54`) | `orig_ph1_end` (`filesz/memsz`) | `cave_end`（`<= 0x4FCFC`） | 扩展 RX `PT_LOAD` 覆盖动态扩容代码洞 |
| `0x023764` | `fa 3f 83 e2` | `b mp4_grow_samples` | 样本满时按 `+72,000` 条目事务性 `malloc` / `realloc` 扩展 |
| `0x023B78` | `00 60 96 e5` | `b mp4_close_cleanup_hook` | 在 `cMP4Writer::Close()` 安全释放堆扩展样本表 |
| `0x024288` | `1e ff 2f e1` | `b mp4_dtor_d1_cleanup` | 在 `~cMP4Writer`（D1 析构）释放残留扩展样本表 |
| `0x0242D0` | `bc ba ff eb` | `bl mp4_dtor_d0_cleanup` | 在 `~cMP4Writer`（D0 删除析构）释放残留扩展样本表 |

修补完成后自动按 `SHA1(zeroed build-id)` 刷新 GNU Build-ID（偏移 `0x104`），确保动态链接器与系统缓存严格识别新库版本（R78 最终封装的 `libmmfcore.so` SHA-256：`053bd14ff01dced8742eb59c5a48f007410aae68d9f239ad0ae5625ac01d26f5`）。
