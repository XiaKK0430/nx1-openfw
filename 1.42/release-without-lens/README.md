# 无镜头释放快门（Release w/o Lens）（v1.42 R78）

三星原厂 NX1 v1.41 固件默认禁止在未检测到电子触点镜头时释放快门（仅在工厂 DEV 模式下隐藏了 `sys_param nolens` 开关），导致转接老镜头、电影手动镜头、天文望远镜或倒接微距环时必须反复粘贴触点胶带或借助外置脚本。

**NX1-OpenFW v1.42 (R78)** 直接将三星原生隐藏的硬件配置项 **`0x9d0`（APP PREF Domain 0, Offset `0x3071`）** 挂载至机身 **自定义（Custom）菜单**，让你像专业旗舰机身一样随时开关，且断电重启后永久记忆。

---

## 使用方式

- **菜单路径**：`MENU → 自定义（齿轮图标）→ 无镜头释放快门（位于“电子快门 / E-Shutter”正上方）`
- **选项**：`关（Off）` / `开（On）`
- **覆盖范围**：同步支持 **LCD、EVF 与 HDMI 外接监视器** 下的全部拍摄模式（Smart Auto、P/A/S/M、Custom、视频待机等共 12 组 Custom 菜单表）。
- **原生兼容性**：直接复用三星原厂 `UI_Set_Value` / `pref_save(0)` 持久化机制及静态拍照、视频录制、A7 RTOS 全部原生门控，**零副作用**；与机内 **像素映射** 联动时，像素映射脚本也会自动记录并还原你当前的开关状态。

---

## 技术实现概要

- **核心汇编位置**：实现于 [`../pixel-mapping/r71_app_cave.S`](../pixel-mapping/r71_app_cave.S)（与像素映射共享 `di-camera-app` 的 32 KiB 扩展 RX 代码洞 `0x4d2000..0x4da000`）。
- **构建与注入**：由 [`../build/build_r30.py`](../build/build_r30.py) 中的 `build_di_camera_app_r71()` 校验全部 30 个 Custom 菜单槽位前镜像并自动链接。
- **详细菜单槽位与 Hook 地址**：参见 [`MENU_HOOKS.md`](MENU_HOOKS.md)。
