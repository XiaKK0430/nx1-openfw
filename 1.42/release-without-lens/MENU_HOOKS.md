# 无镜头释放快门（`0x9d0`）菜单重定位与 Hook 技术规格

本文件记录 `di-camera-app` 中“无镜头释放快门（Release w/o Lens）”开关的精确内存布局、持久化字段与 Hook 入口，便于后续维护与审计。

---

## 1. 原生系统偏好键绑定

| 属性 | 值 |
|---|---|
| 三星原生 DEV UI ID | `0x000009d0` |
| 持久化存储位置 | APP PREF Domain `0`，Offset `0x3071`（`0` = Off / `1` = On） |
| 持久化接口 | `pref_save(0)`（PLT `0x000db8b4`） |
| 文案键（`.mo`） | `Release w/o Lens`（`无镜头释放快门`）、`Release w/o Lens Help` |
| 子选项文案复用 | `STR_STOCK_OFF` (`0x00492d68`)、`STR_STOCK_ON` (`0x00497bf0`) |

---

## 2. 12 组 Custom 菜单数组重定位（LCD/EVF × 6 + HDMI × 6）

`r71_post_ctor`（挂载于原菜单构造尾 `0x0039b6f0`）在启动时将全部 12 组原厂 Custom 菜单复制到扩展 `.bss` 区域（`0x0065c4c0..0x0065dc10`），并在每组表的 **电子快门（E-Shutter, ID `0x133`）正上方** 动态插入 `0x9d0` 行，同时原子改写指向它们的全部 **30 个父菜单槽位**（LCD/EVF 15 个 + HDMI 15 个）：

| 视图 | 原数组 VA | 原行数 → 新行数 | 重定位 `.bss` VA | 更新的父槽位 VA |
|---|---|---|---|---|
| LCD/EVF Custom SM | `0x5D78D8` | `14 → 15` | `0x65C4C0` | `0x513C28`, `0x513CB8` |
| LCD/EVF Custom PA | `0x5D7AD0` | `14 → 15` | `0x65C6E0` | `0x513B98` |
| LCD/EVF Custom AUTO | `0x5D7CC8` | `9 → 10` | `0x65C900` | `0x513B08` |
| LCD/EVF Custom PRO1 | `0x5D7E0C` | `10 → 11` | `0x65CA70` | `0x513D48`, `0x5140A8`, `0x514138`, `0x5141C8`, `0x5142E8`, `0x514408`, `0x514498`, `0x514528` |
| LCD/EVF Custom PRO4 | `0x5D7F74` | `10 → 11` | `0x65CC00` | `0x514258` |
| LCD/EVF Custom PRO6 | `0x5D80DC` | `10 → 11` | `0x65CD90` | `0x514378`, `0x5145B8` |
| HDMI Custom SM | `0x602554` | `14 → 15` | `0x65D340` | `0x5205D0`, `0x520660` |
| HDMI Custom PA | `0x60274C` | `14 → 15` | `0x65D560` | `0x520540` |
| HDMI Custom AUTO | `0x602944` | `9 → 10` | `0x65D780` | `0x5204B0` |
| HDMI Custom PRO1 | `0x602A88` | `10 → 11` | `0x65D8F0` | `0x51FE80`, `0x51FFA0`, `0x520030`, `0x5200C0`, `0x5201E0`, `0x520300`, `0x520390`, `0x520420` |
| HDMI Custom PRO4 | `0x602BF0` | `10 → 11` | `0x65DA80` | `0x520270` |
| HDMI Custom PRO6 | `0x602D58` | `10 → 11` | `0x65DC10` | `0x51FF10`, `0x520150` |

---

## 3. 核心控制流 Hook 列表

全部位于 [`../pixel-mapping/r71_app_cave.S`](../pixel-mapping/r71_app_cave.S)：

| Hook 点 VA | 原函数 | 跳转目标符号 | 功能说明 |
|---|---|---|---|
| `0x0039B6F0` | 菜单构造尾 | `r71_post_ctor` | 复制 12 组 Custom 表、在 `0x133` 前插入 `0x9d0` 行并重绑父指针 |
| `0x00225C34` | `UI_Get_Default_Enable_Flag` | `r71_get_default_enable` | 对 `0x9d0` 返回默认可启用掩码 |
| `0x00225B54` | `UI_Get_Enable_Flag` | `r71_get_enable` | 放行 `0x9d0` 在非录影状态下的交互启用状态 |
| `0x0031060C` | Depth1 `handle_navi_ok` | `r71_setup_ok_hook` | 将 `0x9d0` 确认键路由到原生二级子菜单展开路径（`0x310db8`） |
| `0x0036891C` | `GUI_Set_System_Value` | `r71_gui_set_sys_hook` | 拦截 `type==5, subtype==2, item==0x9d0`，调用 `UI_Set_Value(0x9d0, val)` 并立即 `pref_save(0)` 落盘 |
