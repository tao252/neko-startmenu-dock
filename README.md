# N.E.K.O. 开始菜单坞（Start Menu Dock）

把《Project N.E.K.O.（猫娘计划）》的对话面板停靠到 Windows 10 开始菜单内部、磁贴右侧：按 Win 键跟着菜单一起出现，点面板后留在原位继续聊，不再来回切窗口。

> **非官方方案。** 这是外挂式实现（隐藏官方窗口 + 第二个 WebView2 宿主 + 探测开始菜单矩形），不修改游戏文件、不注入进程、不钩键盘。游戏更新后可能失效。

---

## 现在的状态

坞本体是能用的，但有两道坎没跨过去。**接手前请先读「已知问题」，里面是这次踩过的全部坑，能省你好几天。**

- ✅ 坞独立运行稳定：宿主 4 秒就绪，面板精确落在 `(648,310)-(1296,1040)`
- ✅ 官方对话窗自动隐藏；点面板不会被误判成「切走了」而缩回
- ✅ 不再出现「官方窗口 + 宿主 + Edge 壳」三份页面并存
- ❌ 游戏插件自动拉起失败：游戏给插件 10 秒硬超时，这台机器冷启动不够用
- ⚠️ 开始菜单显隐判定仍有抖动，偶尔延迟 1～3 秒

---

## 它怎么工作

三层，各管一件事，互相之间只用文件、进程和 TCP 通信：

| 层 | 代码位置 | 职责 |
|---|---|---|
| 游戏插件 | `startmenu_dock/` | 挂在游戏插件进程里：游戏启动后拉起坞、提供设置面板（`ui/panel.tsx`）、读写配置 |
| 独立坞 runner | `standalone/neko_dock.py` | 独立 Python 进程：轮询开始菜单矩形、算面板几何、控制宿主显隐。**不依赖插件，可单独跑** |
| WebView2 宿主 | `host/*.cs` → `NekoDockHost.exe` | 无边框置顶窗口 + WebView2 加载 `http://127.0.0.1:48911/chat`，通过 stdin/stdout 的 JSON 行协议通信 |

兜底：`shell/launcher.py` 是 Edge `--app` 壳，只在宿主起不来时才用（很重，别当主方案）。

数据流：`neko_dock.py` 每 `poll_ms` 毫秒探一次开始菜单 → 算出面板该在哪 → 给宿主发 `show/hide/move` → 宿主操作窗口。宿主有变化反向发事件（`ready`、`nav_done`、`exited`）。

---

## 编译

不需要 .NET SDK，用系统自带的 .NET Framework 4.8 编译器：

```powershell
.\build.ps1
```

它会先写 `standalone\run\stop.flag` 停掉正在跑的宿主，再用 `csc.exe` 编译 `host\*.cs`，产物输出到 `dist\`，最后把 `NekoDockHost.exe` 和三个 WebView2 DLL 拷到 `%LOCALAPPDATA%\NekoDockHost\bin\`。

前提：目标机器装了 **WebView2 Runtime**（Win10/11 一般自带）。

---

## 安装

### 1. 插件（两条路，建议先看「已知问题」第 1 条）

把 `dist\startmenu_dock.zip` 解压到**两个**目录，缺一不可——游戏实际从后者加载，但扫描器和面板读前者：

```
%LOCALAPPDATA%\N.E.K.O\plugins\startmenu_dock\
%LOCALAPPDATA%\N.E.K.O\.neko-plugin-installations\plugins\startmenu_dock\
```

插件目录里只放运行时文件，**不要把 `tests/`、`tools/`、`capture/` 拷进去**——杀软会实时扫描，把本来就在超时边缘的冷启动再拖慢一两秒。

### 2. 不装插件也能用（推荐先用这条验效果）

```powershell
# 起坞
Start-Process "$env:LOCALAPPDATA\Python\bin\python.exe" `
  -ArgumentList 'neko_dock.py' `
  -WorkingDirectory "$env:LOCALAPPDATA\NekoDockHost\runner" -WindowStyle Hidden

# 停坞：写一个停止标记，6～8 秒后自己退
New-Item "$env:LOCALAPPDATA\NekoDockHost\runner\run\stop.flag" -Force
```

或者直接跑 `standalone\启动猫娘坞.bat` / `停止猫娘坞.bat`。

### 3. 想要「游戏一开坞就来」

用一个每分钟醒一次的计划任务调 `pythonw.exe`（不是 `pwsh`，否则每轮会弹黑框）：

```
动作：C:\Users\<你>\AppData\Local\Python\bin\pythonw.exe
参数：<仓库>\watch\neko_watch.py
```

看门狗逻辑：游戏进程在跑 + 坞不在跑 → 拉起坞；坞卡死 60 秒 → 强杀重拉。**无常驻进程**，每分钟醒一次就退出。

注意 `watch/neko_watch.py` 顶部的 `ROOT` 硬编码为 `%LOCALAPPDATA%\NekoDockHost`，如果你的 runner 部署在别处，改那几行常量。

---

## 配置

`standalone/config.json`（运行时是 `%LOCALAPPDATA%\NekoDockHost\runner\config.json`），关键项：

| 字段 | 含义 |
|---|---|
| `menu_width_px` / `menu_height_px` / `menu_top_px` | 开始菜单矩形，单位像素。默认 648×730 @ top 310，是 1080p + 磁贴右边界 648px 实测值，**换分辨率必须重测** |
| `poll_ms` | 轮询间隔，默认 120ms。调小更跟手但更吃 CPU（4 核机器别低于 100） |
| `hide_with_menu` | 菜单收起时是否跟着隐藏面板 |
| `shell.enabled` / `host.enabled` | Edge 壳 / WebView2 宿主开关。正常只留宿主 |
| `client_match` | 官方窗口的进程名匹配串，默认 `N.E.K.O` |

---

## 已知问题

按踩坑顺序排，每条都附了根因和验证方式。

### 1. 游戏给插件 10 秒硬超时，这台机器不够用

**现象**：主日志 `failed to autostart ... err=start_plugin failed`，插件自己的日志停在更早的位置，连 `Created plugins namespace` 都不出现。

**根因**：不是代码报错。实测加了个「模块被 import 就写一行」的探针，结果是空的——子进程连模块都没加载到，卡在前面的 SDK 初始化和配置加载阶段。而**官方内置的 `web_search` 在同一时刻也是 `startup timed out after 10.0s`**，说明是这台机器的插件子进程冷启动整体超过 10 秒，不是某个插件的问题。

**怎么办**：
- 短期：别指望插件 autostart，用第 2 条独立跑坞（功能完全一样，只是少了游戏联动）
- 中期：给游戏提 issue，请求把插件启动超时做成可配置，或允许插件声明 `slow_start = true`
- 长期：把插件做成**纯壳**——0 第三方依赖、不 import dock、只发一个信号就退，把重活全交给独立进程（当前版本的 `__init__.py` 已经在这个方向上，但救不了 SDK 自身的初始化耗时）

### 2. WebView2 窗口一隐藏就被 Chromium 判「遮挡」，然后装死

**现象**：面板藏起来几十秒后再打开，显示「服务器已断开」，然后十几秒重连重绘。

**根因**：Chromium 检测到窗口被遮挡会冻结渲染进程的定时器，WebSocket 心跳跟着停摆。

**修法**（`host/BrowserHost.cs` 的 `CoreWebView2EnvironmentOptions`）：

```
--disable-features=Translate,CalculateNativeWinOcclusion
--disable-background-timer-throttling
--disable-renderer-backgrounding
--disable-backgrounding-occluded-windows
```

注意第一个参数是**合并串**，写成一个 `--disable-features=A,B`，拆成两个同名参数后者会覆盖前者。

### 3. 宿主重启不能阻塞停靠线程

`restart()` 里如果同步等 ready，整个轮询线程就卡住了，表现为「按 Win 几秒没反应」。

**修法**：`restart()` 末尾只负责拉进程（`return self.start(wait_ready=False)`），ready 交给下一轮 `_host_tick` 轮询。

### 4. ready 超时别急着判失败，否则会出现三份页面

**现象**：两只猫、CPU 打满、还在放歌、点一下缩回。

**根因**：`READY_WAIT` 只给了 6 秒，而 WebView2 冷启动实测要 13～26 秒 → 判失败 → 回退 Edge 壳（加载完整 `/chat`，带完整 Live2D，最重）。结果官方窗口 + WebView2 宿主 + Edge 壳三份并存。

**修法**：`_host_tick` 的失败分支里先看 `host.is_alive()`，进程还活着就返回 True 继续等，别置 `_host_failed`。

### 5. 判「前台是不是客户端」得认宿主进程名

**现象**：点一下面板，开始菜单连带面板一起缩回。

**根因**：面板窗口属于 `NekoDockHost.exe`（WebView2 的渲染进程是 `msedgewebview2.exe`），只认 `N.E.K.O.exe` 就会判定「前台切走了」立刻隐藏。

**修法**：`_foreground_is_client()` 里把 `nekodockhost.exe`、`msedgewebview2.exe` 一并算作客户端。

### 6. 别用 WMI 查进程（会卡死整条链路）

**现象**：每次运行弹 `pwsh` 黑框闪烁；计划任务 `Last Result` 恒为 `0x80070020`。

**根因**：不是 VBS 没生效，是脚本自己卡住了。`Get-CimInstance Win32_Process` 在这台机器上会挂十几分钟，计划任务因此认为「上一实例还在跑」，后续每分钟触发全部撞车。

**修法**：改成读 `run\dock.pid` + kernel32 的 `CreateToolhelp32Snapshot` 核对进程名，全程不碰 WMI、不起子进程；启动器从 `pwsh` 换成 `pythonw.exe`（天生无控制台）。实测 `Last Result = 0`、无残留、无窗口。

### 7. 别用 PrintWindow 抓宿主窗口做验收

`PW_RENDERFULLCONTENT` 抓 WebView2 只能得到纯白图，验证界面必须靠真实截图或让窗口显示出来。

### 8. 别从源码目录直接跑宿主 exe

会报 `0x8000FFFF`——源码目录带 Low 完整性标签。必须编译后拷到 `%LOCALAPPDATA%` 之类可写目录再运行，`build.ps1` 已经自动处理。

### 9. 想彻底解决抖动，得换思路

当前方案靠轮询 `StartMenuExperienceHost.exe` 的矩形来判断显隐，天生有延迟和误判。可选方向：

- `SetWinEventHook` 监听菜单窗口的 `EVENT_OBJECT_SHOW/HIDE`（更准，但需要消息循环，且要处理 UWP 进程边界）
- 直接做成常驻浮窗，不跟随菜单（牺牲「契合感」换稳定性）
- 等游戏官方支持插件自定义窗口（如果有的话）

作者最后没走这条路，因为 4 核机器上轮询本身就已经在吃 CPU 了。

---

## 目录说明

```
build.ps1              编译宿主并部署到 %LOCALAPPDATA%\NekoDockHost\bin
host/                  C# 宿主源码（BrowserHost / DockForm / JsonPipe / Switcher ...）
vendor/webview2/       WebView2 托管 DLL（编译用）
dist/                  编译产物：NekoDockHost.exe、三个 DLL、startmenu_dock.zip
startmenu_dock/        游戏插件（Python）
  dock/                Win32 探测、几何计算、停靠服务、宿主客户端
  ui/panel.tsx         设置面板
  tests/               14 个用例，含启动握手专项
standalone/            独立坞 runner，可脱离游戏插件单跑
watch/neko_watch.py    看门狗：每分钟醒一次，游戏在跑就确保坞在跑
shell/                 Edge --app 兜底壳 + 皮肤
tools/                 调试脚本（窗口枚举、几何探针、TSX lint 等）
```

运行时数据不在仓库里，都在 `%LOCALAPPDATA%\NekoDockHost\`（`runner\`、`bin\`、`logs\`、`run\`）。

---

## 测试

```powershell
# 插件用例（用宿主外的 Python 跑，纯逻辑不碰 SDK 的部分）
python startmenu_dock\tests\run_all.py

# 启动握手专项
python startmenu_dock\tests\test_startup_fast.py
```

已知：`test_shutdown_during_dock_import_leaves_no_service` 在慢机器上偶发失败（卡在 `load_started.wait(timeout=0.5)`），是本机太慢导致的时序问题，不是逻辑 bug。

---

## 许可

MIT，见 `LICENSE`。随意改、随意发，不用问。

如果你真把它做成能用的东西了，欢迎回来提 PR 或者开个 issue 说一声——至少证明这些坑没白踩。