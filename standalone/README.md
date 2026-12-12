# 猫娘坞 · 独立宿主

把 N.E.K.O. 的对话页贴到 Win10 开始菜单右侧，与菜单同高同宽、零缝隙。
按 Win 出来，点进去就能聊；官方那个紫色对话窗全程隐藏，桌宠完全不动。

这个目录是**不依赖客户端插件系统**的版本：客户端当前这版插件运行时拉子进程会超时
（连自带的 `web_search` 都起不来），所以核心逻辑由系统 Python 直接跑。

> v0.2.0 起默认走 **A 路线（Edge 壳窗口）**：宿主用 `msedge.exe --app` 拉起一个
> 648×730 的窗口加载 `http://127.0.0.1:<MAIN 端口>/chat`，把它当停靠目标，
> 同时把客户端自带的对话窗藏掉。不想用壳窗口就把 `config.json` 里的
> `shell.enabled` 改成 `false`，回到"挪官方面板"的旧方式。

## 用法

1. 先开 Steam、启动 Project N.E.K.O.（客户端没起来时壳窗口不会拉，日志会说"暂不启动"）。
2. 双击 `启动猫娘坞.bat`。第一次会初始化 Edge 独立 profile，慢 3~5 秒。
3. 按 Win —— 648×730 的对话窗口贴在菜单右缘（菜单 0..648，面板 648..1296）。
4. 点它就能聊天；焦点切到别的程序面板自动收起，再按 Win 又出来。
5. 双击 `停止猫娘坞.bat` 退出：会关掉壳窗口、恢复官方对话窗、把窗口放回接管前的位置。

## 目录

| 路径 | 作用 |
| --- | --- |
| `neko_dock.py` | 宿主入口：读配置、注入壳窗口启动器、起停靠服务、等停止标记 |
| `config.json` | 行为参数，和插件版的 `[startmenu_dock]` 一一对应（含 `shell` 段） |
| `../shell/launcher.py` | Edge `--app` 壳窗口启动器（探测浏览器、拼参数、等窗口、管进程） |
| `../shell/skins/startmenu/` | 换皮扩展：`manifest.json` + `skin.css` + `hide-chrome.js` |
| `run/dock.pid` | 当前进程号 |
| `run/state.json` | 实时状态快照（含 `shell_active` / `shell_hwnd` / `shell_url`） |
| `run/console.log` | 用 python.exe 前台跑时的控制台输出 |
| `logs/dock.log` | 滚动日志，1 MB × 3 |

调参：`NEKO_DOCK_CONFIG=<另一份 config.json>` 可以临时换配置，不动 `standalone/config.json`。

## 常用配置

- `shell.enabled`：是否用 Edge 壳窗口当面板（默认 `true`）。关掉就回到"挪官方面板"。
- `shell.browser`：`auto` / `msedge` / `chrome`。探测顺序：注册表 `App Paths` →
  `%ProgramFiles(x86)%` → `%ProgramFiles%`。
- `shell.page`：对话页路径，默认 `/chat`。端口从 `%APPDATA%\n.e.k.o\port_config.json`
  的 `MAIN_SERVER_PORT` 读，读不到才回落 48911。
- `shell.window_size`：壳窗口尺寸，默认 `[648, 730]`（与菜单同宽同高）。
- `shell.restart_max`：壳起不来时最多重试几次，用完就回退官方对话窗（`mode=fallback_official`）。
- `shell.hide_official_chat`：壳工作时把客户端自带的对话窗藏掉（每 2 秒最多一次）。
- `tiles_right_px`：面板左边缘贴这里，默认 648。**加了磁贴列就改大**。
- `menu_width_px` / `menu_height_px` / `menu_top_px`：开始菜单面板几何，默认 648 / 730 / 310。
- `hide_with_menu`：焦点离开时是否隐藏面板，默认 `true`。
- `poll_ms`：轮询间隔，默认 120 ms。机器慢可以调到 200。
- `debug_log`：默认 `true`，先在日志里看清每次移动的原因，稳了再关。

## 实测备忘（2026-12-10，本机 Edge 158）

- **Edge 是单实例**：已经有 Edge 在跑时，新起的 `msedge.exe` 只是"转交命令行"的启动器，
  会立刻以 code 0 退出，真正的窗口挂在早已存在的浏览器进程里。所以归属判断靠命令行里的
  `--user-data-dir=<我们的 profile>`，不能只看 `Popen` 的进程。本机读命令行走 WMI
  （PowerShell 冷启动约 4 秒，所以是"一次整批抓 + 缓存"，别每轮抓）。
- 壳窗口标题在页面没起来时是 `127.0.0.1`，起来了才变成页面 `<title>`；日志里会区分。
- 关壳时只结束"命令行里带我们 profile"的那组 Edge 进程，用户自己的 Edge 一根手指都不碰。

## 注意

- 只支持 Windows 10。Win11 的开始菜单是另一套实现，本版本不处理。
- 不注入 explorer、不装键鼠钩子、不写注册表；窗口移动全部带 `SWP_NOACTIVATE`。
- 客户端重启后窗口句柄会变，宿主会自己重新找，不用重启坞。
- 壳窗口页面的登录态/发图能力还没在真客户端上验收（客户端当前没开），见施工单 §18 待办。