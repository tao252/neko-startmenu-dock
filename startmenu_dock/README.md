# 开始菜单猫娘坞（startmenu_dock）

把 N.E.K.O. 客户端「对话框 + 设置」那个面板窗口停靠到 **Windows 10 开始菜单磁贴右侧的空白区**，
和开始菜单合成一块：按 Win 弹出菜单时它一起出现，菜单收起时一起消失；
点面板（菜单按系统行为收起）后面板留在原位，可以接着聊天。

> 只支持 **Windows 10**（实测 19045 / 1920×1080）。
> Win11 的开始菜单是另一套实现、可拖动大小，本版本不处理（代码里 `supports_win11 = False`）。

---

## 它到底做了什么

只有一件事：读窗口坐标、把**客户端自己的窗口**挪到开始菜单右边。

- 不修改开始菜单（不动大小、位置、注册表，不注入 explorer）；
- 不装全局键鼠钩子，不做输入注入，不模拟按键；
- 不改客户端程序文件，不装第三方包（只用标准库 `ctypes` / `threading` / `logging`）；
- 所有移动都带 `SWP_NOACTIVATE | SWP_NOZORDER`，永远不会把开始菜单或客户端抢到前台。

关掉插件时会把窗口放回接管前的位置（`restore_on_shutdown = true`）。

---

## 行为

| 场景 | 表现 |
| --- | --- |
| 按 Win 打开开始菜单 | 面板贴着菜单右缘（默认 左 648 / 顶 310 / 底 1040），与菜单同高零缝 |
| 点面板 / 在面板里打字 | 菜单按系统行为收起，**面板留在原位**，状态 `interact` |
| 菜单关闭、前台是别的程序 | 面板隐藏（`hide_with_menu`），状态 `hidden` |
| 再按 Win | 面板回到同一位置 |
| 前排除非全屏应用 | 全屏游戏/全屏视频时暂停，不动也不显示 |
| 锁屏 / UAC | 不做任何窗口操作 |
| 客户端重启 | HWND 失效后自动重新查找（最多每 300ms 一次） |
| 用户拖动面板 | 让路，不和用户抢窗口 |
| 开启 `enable_detach` | 拖离目标 > 阈值进入独立态；拖回阈值内松手自动合回 |

默认 **不提供「拆成独立窗口」**（`enable_detach = false`），面板永远跟着菜单走。

---

## 为什么是"驱动客户端窗口"而不是自建窗口

1. 用户要的是整个猫娘客户端，自建窗口画不出来 Live2D / 聊天 / 语音；
2. 插件面板（hosted-tsx）渲染在宿主窗口内部，不能脱离宿主变成桌面窗口；
3. 客户端后端没有 tkinter / Qt，自建原生窗口要手写 `CreateWindowEx` + 消息循环，复杂度高。

开始菜单的窗口是**满屏透明层**（`GetWindowRect` 返回 `[0,0,1920,1040]`，`EnumWindows` 也枚举不到），
真实面板只画在左侧 648×730 那块（磁贴占满整块宽度，内部没有空白区）。所以：

- **判定开关**靠 `GetForegroundWindow()` 的进程名是不是 `StartMenuExperienceHost.exe`；
- **面板几何**只能来自配置（`menu_width_px` / `menu_height_px` / `menu_top_px` / `tiles_right_px`）；
- 磁贴列数变了菜单会变宽，面板里放「校准」区手动填。

---

## 目录

```
startmenu_dock/
├── plugin.toml          # 插件清单（id、入口类、面板、配置）
├── config.schema.json   # 配置项定义
├── __init__.py          # 插件类：生命周期 + 6 个入口 + dashboard 上下文
├── dock/
│   ├── winapi.py        # Win32 ctypes 封装（只读窗口 + 受控移动）
│   ├── startmenu.py     # 找 Win10 开始菜单
│   ├── geometry.py      # 位置计算（纯函数，可单测）
│   └── service.py       # 后台线程 + 状态机
├── ui/panel.tsx         # hosted-tsx 设置面板
├── i18n/zh-CN.json      # 中文文案
├── i18n/en.json         # 英文文案
├── tests/
│   ├── run_all.py              # 一键跑完全部测试
│   ├── test_geometry.py        # 位置计算（31 项）
│   ├── test_service.py         # 状态机（14 项，用假 Win32 驱动）
│   ├── test_manifest.py        # 清单/默认值/i18n/入口（14 项）
│   ├── test_panel_contract.py  # 面板 ↔ 后端契约（5 项）
│   ├── sdk_stub.py             # 无宿主时的最小 SDK 桩（仅测试用）
│   ├── dock_probe.py           # 只读探测：打印开始菜单与客户端窗口
│   └── run_in_client_python.py # 在开发机 Python 里验证 ctypes 通路
├── docs/
│   └── quickstart.tsx   # 面板里的快速上手引导
└── tools/
    └── package_plugin.py # 打包前清理 + 打 zip
```

---

## 本机安装（不打包也能用）

1. **优先使用官方包 `dist/startmenu_dock-0.2.0.neko-plugin`**，在 N.E.K.O. 插件管理器里直接导入。
   只有需要文件夹安装时才使用 `dist/startmenu_dock.zip`：解压后把里面的 `startmenu_dock/` 复制到
   `%LOCALAPPDATA%\n.e.k.o\plugins\`。不要把整个源码仓库或 20 MB 的源码压缩包复制进去——
   里面的 `tests/`、`tools/`、`capture/` 会被加载器/杀软一起扫描，明显拖慢启动。
2. 如果确实要用文件夹方式，只复制运行时文件：`plugin.toml`、`config.schema.json`、
   `__init__.py`、`dock/`、`ui/`、`i18n/`、`docs/`，不要带 `tests/`、`tools/`、`__pycache__/`、`*.log`。
3. 重启客户端，或在插件管理器里刷新本地插件列表。
4. 启用「开始菜单猫娘坞」，打开它的面板，按 Win 看效果。

> 官方 `.neko-plugin` 会携带 `plugin.meta.json`；文件夹方式加载可以不带它。

### 启动性能（10 秒预算）

N.E.K.O. 只给插件约 10 秒完成启动握手。本版本把 `startup()` 改成：

1. 只读宿主已注入的内存配置快照，立刻返回 `Ok`；
2. `config.dump()`、文件日志、runner/服务启动全部移到独立后台线程；
3. 模块级 `modload.log` 探针默认关闭，只有设置 `NEKO_DOCK_TRACE=1` 才写盘。

因此坞晚几秒出现没关系，但插件进程不会再因为同步等待配置或 WebView2 而被判启动超时。

---

## 测试

不依赖宿主 SDK、不需要客户端在运行：

```powershell
python startmenu_dock/tests/run_all.py
```

只读探测当前窗口形态（不移动任何窗口）：

```powershell
python startmenu_dock/tests/dock_probe.py
python startmenu_dock/tests/dock_probe.py --watch 60   # 观察 60 秒，只在变化时打印
```

> ⚠ 不要用 `projectneko_server.exe` 跑这些脚本：它是服务端启动器，会把整套客户端服务拉起来。

---

## 打包与上传

官方安装包用 N.E.K.O. 自带的 CLI 构建（在 N.E.K.O. 源码根目录执行）：

```powershell
uv run neko-plugin build "<path>\startmenu_dock" -o "<path>\dist\startmenu_dock-0.2.0.neko-plugin"
```

如果要在 Windows 上尽量跳过首次加载时的 isolated scan，就在目标客户端使用的同一 Python
大.小版本和架构上构建；Linux 上生成的 `plugin.meta.json` 带有 Linux 构建环境，Windows 首次
加载仍可能重扫并缓存metadata。

文件夹安装的回退包仍可用原脚本生成：

```powershell
python startmenu_dock/tools/package_plugin.py            # 生成 dist/startmenu_dock.zip
python startmenu_dock/tools/package_plugin.py --check    # 只做清理检查，不打包
```

脚本会：

- 删除 `__pycache__`、`data/`、`*.log`、`plugin.meta.json`（构建时生成，不要提交）；
- 校验 `plugin.toml` 的 `id` 与文件夹名一致、`entry` 指向真实类、`ui/panel.tsx` 存在，
  以及 `config.schema.json` 与 `plugin.toml` 字段一致；
- 跑一遍全部测试（`--no-tests` 可跳过）；
- 打成 zip，**解压后第一层就是 `startmenu_dock/`**，不多套目录；
- `tests/`、`tools/`、`_dbg*` 等开发用文件不会进包（当前产物 15 个文件、约 79 KB）；
- 打包脚本会拒绝超过 32 个文件、1 MB 或单文件超过 512 KB 的运行时包，防止误把源码/捕获文件打进去。

上传：Steam 客户端 → 库 → Project N.E.K.O. → 创意工坊 → 新建物品 → 类型选「插件」，
标题/简介写清楚只支持 Win10 并说明"只调整本客户端窗口、不改系统"。
（客户端内工坊入口的具体按钮位置请在实机上确认一次，这里不写死。）

---

## 配置项

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 总开关 |
| `mode` | `docked` | `docked` / `detached` / `hidden` |
| `client_match` | `N.E.K.O` | 进程名匹配（兜底用标题关键字） |
| `gap_px` | `0` | 磁贴区与面板之间的空隙 |
| `menu_width_px` | `648` | 开始菜单面板宽度（2026-12-09 实测；磁贴列数变了要改） |
| `menu_height_px` | `730` | 开始菜单面板高度 |
| `menu_top_px` | `310` | 开始菜单顶边（相对显示器顶边） |
| `tiles_right_px` | `648` | 面板左边缘（= 菜单右缘），往左会盖住磁贴 |
| `enable_detach` | `false` | 是否允许拖出成独立窗口 |
| `align` | `top` | `top` / `bottom` / `stretch`（居中） |
| `height_mode` | `match` | `match` 保持窗口原高度，`fixed` 用 `fixed_height` |
| `fixed_height` | `720` | `height_mode=fixed` 时生效 |
| `poll_ms` | `120` | 轮询间隔 |
| `detach_threshold_px` | `24` | 吸附阈值 |
| `hide_with_menu` | `true` | 菜单关闭且前台不是客户端时隐藏 |
| `restore_on_shutdown` | `true` | 关插件时还原位置 |
| `debug_log` | `false` | 记录每次状态变化 |
| `host.python` | `""` | 独立坞 runner 使用的 python.exe；留空自动查找 |
| `host.runner_dir` | `""` | 独立坞 runner 目录；留空用 `%LOCALAPPDATA%\NekoDockHost\runner` |

状态字段（`DockState.to_dict()`）：`mode`、`running`、`start_menu_found`、`client_found`、
`start_menu_visible`、`client_rect`、`target_rect`、`last_action`、`last_error`、`ticks`，
外加 `phase` / `client_hwnd` / `menu_rect` / `foreground_exe` / `detach_allowed` / `client_count` 方便排查。

`last_action` 取值：`idle` / `docked_move` / `shown` / `hidden_menu_closed` /
`detached_by_user` / `snapped_back` / `degraded` / `off_monitor` / `fullscreen_pause` / `client_missing`。

---

## 已知限制

- **只支持 Win10**；Win11 不处理。
- 开始菜单宽度靠配置 + 手动校准，**自动量宽（截图差分）还没实现**。
- `height_mode=match` 时若窗口比菜单区域高（如 490×920 vs 730），会收到区域高度，
  否则顶边 310 / 底边 1040 无法同时成立。
- 多显示器：开始菜单只在主屏，副屏上的客户端不做移动（状态 `off_monitor`）。
- 多开客户端：只接管第一个找到的面板，其余不动。

---

## 明确不做什么

- 不改开始菜单窗口的大小、位置、注册表；
- 不装全局键鼠钩子，不做输入注入；
- 不注入 explorer.exe；
- 不修改客户端程序文件。
