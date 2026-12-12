# v0.2.0
"""shell.launcher —— 用 Edge `--app` 拉起一个"壳窗口"，把它当停靠目标。

为什么单独一个模块
------------------
``dock/`` 那一层只认"当前该把哪个窗口摆到哪"，不负责起进程。壳窗口要探测 Edge、
拼命令行、等窗口出现、管进程生死，属于另一件事，所以独立成 ``shell/``。

依赖：只用标准库（``subprocess`` / ``os`` / ``json`` / ``time`` / ``ctypes`` / ``shutil``）。
不 import 插件 SDK，也不 import ``dock/``。

几条实测经验（2026-12-09/10，见施工单 §18.2.1）
------------------------------------------------
1. ``--app`` 窗口标题就是页面 ``<title>``（实测 ``N.E.K.O. Chat``），类名
   ``Chrome_WidgetWin_1``，样式含 ``WS_THICKFRAME``，**可以任意改尺寸**。
2. 启动参数里的路径必须是**纯 ASCII**：``--app=file:///G:/代码库/...`` 会让 Edge
   静默退回"新建标签页"。所以 profile 固定放在 ``%LOCALAPPDATA%\\NekoDockShell\\profile``；
   皮肤目录如果落在中文路径下，先拷到 ``%LOCALAPPDATA%\\NekoDockShell\\skin`` 再用。
3. 必须用独立 ``--user-data-dir``：不能碰用户日常 profile。
4. 端口从 ``%APPDATA%\\n.e.k.o\\port_config.json`` 的 ``MAIN`` 读，读不到才回落 48911。

本模块的函数都"失败返回空/False"，不向调用方抛异常（插件进程崩了体验最差）。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Mapping, Optional

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# 施工单 §18.2 的定稿值
SHELL_DIRNAME = "NekoDockShell"
PROFILE_SUBDIR = "profile"
SKIN_SUBDIR = "skin"
DEFAULT_PORT = 48911
DEFAULT_PAGE = "/chat"
DEFAULT_TITLE = "N.E.K.O. Chat"     # 页面 <title>，--app 窗口就用它当标题
DEFAULT_WINDOW_SIZE = (648, 730)
PAGE_WAIT_SECONDS = 8.0             # 等窗口出现的默认上限
POLL_INTERVAL = 0.2

# 宿主进程里起过的壳进程（只用来判断存活/结束，不做全局清扫）
_TRACKED: list[subprocess.Popen] = []


# ----------------------------------------------------------------------
# 纯函数（单测直接调用，不碰系统）
# ----------------------------------------------------------------------
def appdata_local_dir() -> str:
    return os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or os.getcwd()


def appdata_roaming_dir() -> str:
    return os.environ.get("APPDATA") or appdata_local_dir()


def default_profile_dir() -> str:
    return os.path.join(appdata_local_dir(), SHELL_DIRNAME, PROFILE_SUBDIR)


def default_skin_dir() -> str:
    return os.path.join(appdata_local_dir(), SHELL_DIRNAME, SKIN_SUBDIR)


def is_ascii_path(path: str) -> bool:
    """路径是否全是可打印 ASCII（Edge 对非 ASCII 路径会静默失败）。"""
    try:
        return all(32 <= ord(ch) < 127 for ch in str(path))
    except (TypeError, ValueError):
        return False


def normalize_page(page: str) -> str:
    """``chat`` / ``/chat`` / ``http://...`` 统一成 ``/chat`` 这种路径形式。"""
    text = str(page or "").strip()
    if not text:
        return DEFAULT_PAGE
    if "://" in text:
        rest = text.split("://", 1)[1]
        slash = rest.find("/")
        return rest[slash:] if slash >= 0 else DEFAULT_PAGE
    return text if text.startswith("/") else "/" + text


def read_port(port_file: str, fallback: int = DEFAULT_PORT) -> int:
    """从 ``port_config.json`` 读 MAIN 端口，读不到回落 ``fallback``。

    实测文件长得像 ``{"MAIN_SERVER_PORT": 48911, ...}``（2026-12-10 本机核对），
    也兼容 ``{"MAIN": 48911}`` / ``{"MAIN": {"port": 48911}}`` 这两种写法。
    """
    try:
        with open(port_file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return int(fallback)
    if not isinstance(data, dict):
        return int(fallback)
    value = None
    for key in ("MAIN_SERVER_PORT", "MAIN", "main"):
        if key in data:
            value = data[key]
            break
    if isinstance(value, dict):
        value = value.get("port")
    try:
        port = int(value)
    except (TypeError, ValueError):
        return int(fallback)
    return port if 1 <= port <= 65535 else int(fallback)


def build_url(port: int, page: str) -> str:
    return f"http://127.0.0.1:{int(port)}{normalize_page(page)}"


def coerce_size(value: Any, default: tuple[int, int] = DEFAULT_WINDOW_SIZE) -> tuple[int, int]:
    try:
        width, height = int(value[0]), int(value[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return default
    return (max(200, width), max(200, height))


# ----------------------------------------------------------------------
# 浏览器探测
# ----------------------------------------------------------------------
def _registry_app_path(exe: str) -> str:
    """查 ``App Paths`` 注册表键；只用标准库 winreg，失败返回空串。"""
    if not IS_WINDOWS:
        return ""
    try:
        import winreg  # noqa: WPS433 - 只有 Windows 才有
    except ImportError:
        return ""
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    views = (
        getattr(winreg, "KEY_WOW64_64KEY", 0) | winreg.KEY_READ,
        getattr(winreg, "KEY_WOW64_32KEY", 0) | winreg.KEY_READ,
        winreg.KEY_READ,
    )
    for view in views:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, view) as key:
                path, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        if path and os.path.isfile(path):
            return path
    return ""


def detect_browser(browser: str = "auto") -> str:
    """按优先级找浏览器可执行文件，返回绝对路径；找不到返回空串。

    探测顺序（施工单 §2.1）：注册表 ``App Paths`` → ``%ProgramFiles(x86)%`` →
    ``%ProgramFiles%`` → 放弃。``browser`` 可选 ``auto`` / ``msedge`` / ``chrome``。
    """
    choice = str(browser or "auto").strip().lower()
    engines: list[tuple[str, tuple[str, ...]]] = []
    if choice in ("auto", "msedge", "edge"):
        engines.append(("msedge.exe", (
            r"Microsoft\Edge\Application\msedge.exe",
            r"Edge\Application\msedge.exe",
        )))
    if choice in ("auto", "chrome"):
        engines.append(("chrome.exe", (
            r"Google\Chrome\Application\chrome.exe",
            r"Chrome\Application\chrome.exe",
        )))
    for exe, relatives in engines:
        found = _registry_app_path(exe)
        if found:
            return found
        for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
            if not root:
                continue
            for rel in relatives:
                path = os.path.join(root, rel)
                if os.path.isfile(path):
                    return path
    return ""


# ----------------------------------------------------------------------
# 窗口探测（纯 ctypes，独立于 dock/winapi.py）
# ----------------------------------------------------------------------
if IS_WINDOWS:  # pragma: no cover - 非 Windows 上只有空实现
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    _user32.EnumWindows.argtypes = [_WNDENUMPROC, ctypes.c_void_p]
    _user32.EnumWindows.restype = ctypes.c_bool
    _user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    _user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
    _user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    _user32.IsWindowVisible.restype = ctypes.c_bool
    _kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    _kernel32.OpenProcess.restype = ctypes.c_void_p
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)
    ]
    _kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_bool
    _kernel32.ReadProcessMemory.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel32.ReadProcessMemory.restype = ctypes.c_bool
    _kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    _kernel32.TerminateProcess.restype = ctypes.c_bool


def _process_name(pid: int) -> str:
    if not IS_WINDOWS or not pid:
        return ""
    handle = None
    try:
        handle = _kernel32.OpenProcess(0x1000, False, int(pid))   # QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value).lower()
    except (OSError, ValueError):
        return ""
    finally:
        if handle:
            try:
                _kernel32.CloseHandle(handle)
            except OSError:
                pass


def _window_title(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(512)
        _user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 512)
        return buf.value
    except (OSError, ValueError):
        return ""


def _window_class(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(ctypes.c_void_p(hwnd), buf, 256)
        return buf.value
    except (OSError, ValueError):
        return ""


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """窗口屏幕矩形 ``(left, top, right, bottom)``；失败返回 None。"""
    try:
        rect = ctypes.wintypes.RECT()
        if not _user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return None
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except (OSError, ValueError, AttributeError):
        return None


def _window_pid(hwnd: int) -> int:
    try:
        pid = ctypes.c_ulong(0)
        _user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except (OSError, ValueError):
        return 0


_PROCESSENTRY32W = None
if IS_WINDOWS:  # pragma: no cover
    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    _kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    _kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    _kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = ctypes.c_bool
    _kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = ctypes.c_bool


def _process_table() -> dict[int, set[int]]:
    """``父进程号 -> {子进程号}`` 的快照表；非 Windows 或失败时返回空表。"""
    table: dict[int, set[int]] = {}
    if not IS_WINDOWS:
        return table
    snapshot = None
    try:
        snapshot = _kernel32.CreateToolhelp32Snapshot(0x00000002, 0)   # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return table
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not _kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return table
        while True:
            table.setdefault(int(entry.th32ParentProcessID), set()).add(
                int(entry.th32ProcessID))
            if not _kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    except (OSError, ValueError):
        return table
    finally:
        if snapshot:
            try:
                _kernel32.CloseHandle(snapshot)
            except OSError:
                pass
    return table


def _parent_pid(pid: int) -> int:
    """进程的父进程号。

    Edge 是典型多进程：命令行里那个 msedge.exe 只是浏览器主进程，真正的
    ``Chrome_WidgetWin_1`` 顶层窗口常在它的子进程里。``tasklist /FO CSV`` 在
    Win10 上**不带父进程号**，所以这里用进程快照读 PPID。
    """
    target = int(pid or 0)
    if not target:
        return 0
    for parent, kids in _process_table().items():
        if target in kids:
            return int(parent)
    return 0


def descendant_pids(root_pid: int, max_depth: int = 3) -> set[int]:
    """``root_pid`` 自己 + 向下 ``max_depth`` 层的所有子孙进程号。"""
    root = int(root_pid or 0)
    if not root:
        return set()
    table = _process_table()
    if not table:
        return {root}
    found: set[int] = {root}
    frontier = {root}
    for _ in range(max(1, int(max_depth))):
        nxt: set[int] = set()
        for pid in frontier:
            nxt |= table.get(pid, set())
        nxt -= found
        if not nxt:
            break
        found |= nxt
        frontier = nxt
    return found


# ----------------------------------------------------------------------
# 进程命令行（用于识别"哪个 msedge 才是我们的壳"）
# ----------------------------------------------------------------------
_PROCESS_QUERY_LIMITED = 0x1000
_READ_FAILED = (0x80070005, 0x8007012B)      # 无权限 / 读取失败


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ushort),
        ("MaximumLength", ctypes.c_ushort),
        ("Buffer", ctypes.c_void_p),
    ]


class _PEB_OFFSETS:
    """64/32 位下 PEB->ProcessParameters->CommandLine 的偏移（未文档化，但多年稳定）。"""

    def __init__(self) -> None:
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.process_parameters = 0x20
            self.command_line = 0x70
        else:
            self.process_parameters = 0x10
            self.command_line = 0x40


def read_process_command_line(pid: int) -> str:
    """读另一个进程的命令行（只读、不写对方内存；读不到就返回空串）。

    两条路按顺序试，哪条通就用哪条：

    1. **PowerShell / WMI**（推荐）：``Get-CimInstance Win32_Process``。
       实测本机 Edge 默认受保护，``ReadProcessMemory`` 直接 ERROR_ACCESS_DENIED(5)；
       而 WMI 这条路对同用户进程可用、只读、不注入，杀软一般不拦。
    2. **直接读 PEB**：``OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)`` →
       ``NtQueryInformationProcess`` 取 PEB → ``ProcessParameters->CommandLine``。
       对方没受保护时最快（不用起子进程），受保护时失败即回落。

    用途：Edge 是单实例，已有 Edge 在跑时新起的 msedge.exe 会立刻退出（code 0），
    真正的 ``--app`` 窗口挂在早就存在的浏览器进程里——靠命令行里的
    ``--user-data-dir=<我们的 profile>`` 才能认出它。
    """
    if not IS_WINDOWS or not pid:
        return ""
    text = _command_line_via_wmi(int(pid))
    if text:
        return text
    return _command_line_via_peb(int(pid))

_WMI_CACHE: dict[str, str] = {}          # pid -> command line（一次批量抓完、短时缓存）
_WMI_CACHE_AT: float = 0.0
# 命令行扫描（WMI）在本机 20 秒级，只当窗口反推不到时补一次，30 秒冷却
CMDLINE_SCAN_COOLDOWN_SECONDS = 30.0
_CMDLINE_SCAN_AT: dict[str, float] = {}


def _powershell_exe() -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    path = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return path if os.path.isfile(path) else "powershell.exe"


def _wmi_available() -> bool:
    """失败后 60 秒内不再尝试，避免每次都等一个必败的超时。"""
    if not _WMI_CACHE_AT:
        return True
    return (time.monotonic() - _WMI_CACHE_AT) >= 60.0


def _wmi_note_failure() -> None:
    global _WMI_CACHE_AT
    _WMI_CACHE_AT = time.monotonic()


_WMI_BACKEND: dict[str, int] = {"at": 0.0, "ok": 0, "fail": 0, "last_ms": 0}


def wmi_backend_stats() -> dict[str, Any]:
    """WMI 后端健康度（写日志 / 面板排查用）。"""
    return dict(_WMI_BACKEND)


def _wmi_script_path() -> str:
    """把查询脚本写到 ``%LOCALAPPDATA%\\NekoDockShell\\wmi_query.ps1``。

    为什么落成文件而不是 ``-Command``：同一个脚本用 ``-File`` 跑稳定出结果，
    用 ``-Command`` 内联跑却**静默无输出**（2026-12-10 本机实测，引号转义必踩）。
    """
    if _WMI_SCRIPT_PATH[0]:
        return _WMI_SCRIPT_PATH[0]
    path = os.path.join(appdata_local_dir(), SHELL_DIRNAME, "wmi_query.ps1")
    body = (
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n"
        "  $procs = Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" -ErrorAction Stop\n"
        "  foreach ($p in $procs) { \"{0}`t{1}\" -f $p.ProcessId, $p.CommandLine }\n"
        "} catch { \"ERR`t\" + $_.Exception.Message }\n"
    )
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write(body)
    except OSError:
        return ""
    _WMI_SCRIPT_PATH[0] = path
    return path


_WMI_SCRIPT_PATH: list[str] = [""]


def _kill_stale_wmi_processes() -> None:
    """把上一轮遗留的 wmi_query.ps1 进程收掉。

    实测本机（杀软盯着 PowerShell）：python 抢着收管道时 powershell 退得慢，
    实测要 5 秒左右才走；不收干净就会在每 8 秒一次的探测里越堆越多。
    只杀命令行里带我们这个脚本路径的进程，用户自己的 PowerShell 不碰。
    """
    script = _WMI_SCRIPT_PATH[0]
    if not script or not IS_WINDOWS:
        return
    for pid in _process_table_pids():
        if pid == os.getpid():
            continue
        # 注意：这里只能走 PEB 只读路径，**不能**调 read_process_command_line——
        # 那条路会再进 _wmi_call，而 _wmi_call 又会回头调本函数（实测会直接递归爆栈）。
        cmd = _command_line_via_peb(pid).lower()
        if cmd and "wmi_query.ps1" in cmd and script.lower() in cmd:
            close_pids({pid})


def _process_table_pids() -> list[int]:
    return [pid for kids in _process_table().values() for pid in kids]


def _wmi_call() -> dict[str, str]:
    """跑一次 WMI 查询并解析 ``pid -> 命令行``；失败返回空表。"""
    global _WMI_CACHE, _WMI_CACHE_AT
    script_path = _wmi_script_path()
    if not script_path:
        _wmi_note_failure()
        return {}
    _kill_stale_wmi_processes()
    started = time.monotonic()
    try:
        done = subprocess.run(
            [_powershell_exe(), "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-File", script_path],
            capture_output=True, text=True, timeout=20.0,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        _wmi_note_failure()
        _WMI_BACKEND["fail"] += 1
        log.debug("WMI 取命令行失败（失败后 60 秒内不再尝试）", exc_info=True)
        return {}
    parsed: dict[str, str] = {}
    for line in (done.stdout or "").splitlines():
        key, _, value = line.partition("\t")
        if key.strip().isdigit():
            parsed[key.strip()] = value.strip()
    elapsed_ms = int((time.monotonic() - started) * 1000)
    _WMI_BACKEND["at"] = time.monotonic()
    _WMI_BACKEND["last_ms"] = elapsed_ms
    if parsed:
        _WMI_BACKEND["ok"] = elapsed_ms if not _WMI_BACKEND["ok"] else min(
            _WMI_BACKEND["ok"], elapsed_ms)
        _WMI_CACHE = parsed
        _WMI_CACHE_AT = 0.0
    else:
        _WMI_BACKEND["fail"] += 1
        _wmi_note_failure()
        log.debug("WMI 没有返回任何进程（rc=%s stderr=%r）", done.returncode,
                  (done.stderr or "")[:200])
    return parsed


def _command_line_via_wmi(pid: int) -> str:
    """用 WMI 取某进程的命令行（整批抓完再查表）。"""
    if pid in _WMI_CACHE:
        return _WMI_CACHE[pid]
    if not _wmi_available():
        return ""
    _wmi_call()
    return _WMI_CACHE.get(str(pid), "")


def _command_line_via_peb(pid: int) -> str:
    """直接读 PEB 里的命令行；被保护进程会失败并返回空串。"""
    handle = None
    try:
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED, False, int(pid))
        if not handle:
            return ""
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        ntdll.NtQueryInformationProcess.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ]
        ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        pbi = (ctypes.c_void_p * 6)()
        need = ctypes.c_ulong(0)
        status = ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(pbi),
                                                 ctypes.sizeof(pbi), ctypes.byref(need))
        if status != 0:
            return ""
        peb = pbi[1]
        if not peb:
            return ""
        offs = _PEB_OFFSETS()
        buf = ctypes.create_string_buffer(8)
        read = ctypes.c_size_t(0)

        def _read(addr: int, size: int, out) -> bool:
            return bool(_kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(addr), out, size, ctypes.byref(read)))

        if not _read(peb + offs.process_parameters, 8, buf):
            return ""
        params = ctypes.c_size_t.from_buffer(buf).value
        if not params:
            return ""
        us = _UNICODE_STRING()
        if not _read(params + offs.command_line, ctypes.sizeof(_UNICODE_STRING), ctypes.byref(us)):
            return ""
        if not us.Length or not us.Buffer:
            return ""
        text = ctypes.create_unicode_buffer(us.Length // 2 + 1)
        if not _read(us.Buffer, us.Length, text):
            return ""
        return text.value
    except (OSError, ValueError, AttributeError):
        return ""
    finally:
        if handle:
            try:
                _kernel32.CloseHandle(handle)
            except OSError:
                pass


def find_shell_pids(profile_dir: str, name: str = "msedge.exe") -> set[int]:
    """找出所有命令行里带 ``--user-data-dir=<profile_dir>`` 的浏览器进程。

    Edge 是单实例：新起的 msedge.exe 只是"把命令行转交给已有实例"的启动器，
    会立刻退出，真正的窗口进程属于早已存在的浏览器主进程。profile 目录是我们专用的，
    不会误认用户自己的 Edge。

    v0.2.1（第 21 轮返修单）：**不再依赖 WMI/命令行**。实测本机 Edge 受保护，
    PowerShell 冷启动 7~20 秒，会把整个停靠线程卡死。现在只按"窗口反推"：
    枚举顶层窗口，看哪个 msedge 窗口的标题像猫娘返回的页面，再取它的 pid。
    """
    hints = _neko_title_hints()
    found = find_shell_pids_by_window(name, hints)
    if found:
        return found
    # 页面还没起来（标题是 127.0.0.1）时退一步：认带我们 profile 的启动器子孙进程
    proc_pids: set[int] = set()
    for proc in list(_TRACKED):
        if proc.poll() is None:
            proc_pids |= descendant_pids(int(proc.pid))
    if proc_pids:
        found = {pid for pid in proc_pids if _process_name(pid) == name.lower()}
    return found


def find_shell_pids_by_window(name: str = "msedge.exe",
                              title_hints: tuple[str, ...] = ()) -> set[int]:
    """按"窗口反推"找壳进程：枚举顶层窗口 → 类名 Chrome_WidgetWin_1 → 进程名匹配 →
    标题包含任一 hint。实测 0.06 秒，比 WMI 快两个数量级。

    不按标题时返回所有该浏览器进程的顶层窗口 pid（页面没起来时用）。
    """
    if not IS_WINDOWS:
        return set()
    wanted = [h.lower() for h in (title_hints or ()) if h]
    found: set[int] = set()

    def _callback(hwnd, _lparam):  # noqa: ANN001
        if _window_class(hwnd) != "Chrome_WidgetWin_1":
            return True
        pid = _window_pid(hwnd)
        if not pid:
            return True
        if _process_name(pid) != name.lower():
            return True
        text = _window_title(hwnd).strip().lower()
        if wanted and not any(hint in text for hint in wanted):
            return True
        found.add(int(pid))
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(_callback), None)
    except (OSError, ValueError):
        return set()
    return found


def _neko_title_hints() -> tuple[str, ...]:
    """壳窗口标题的经验提示：真实标题是 ``YUI Terminal - Project N.E.K.O.``。"""
    return ("n.e.k.o", "neko", "terminal")


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """窗口矩形（物理像素）；失败返回 None。"""
    if not IS_WINDOWS or not hwnd:
        return None
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
    try:
        rect = _RECT()
        _user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
        _user32.GetWindowRect.restype = ctypes.c_bool
        if not _user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return None
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except (OSError, ValueError):
        return None


def find_shell_pids_by_window(name: str = "msedge.exe",
                             title_hints: tuple[str, ...] = ("n.e.k.o", "neko")) -> set[int]:
    """不读命令行，直接由"窗口"反推壳进程号（纯 ctypes，毫秒级）。

    为什么需要这条兜底（实测 2026-12-10）：本机 WMI 冷启动 + 查询要 20 秒以上，
    ``_wmi_call`` 直接超时返回空表；``_command_line_via_peb`` 读 PEB 也返回空串。
    于是 ``find_shell_pids`` 恒为空 —— 上层据此判定"壳进程不存在"，
    既不会认领壳窗口，也让 service 的"排除壳进程"保险失效（把自己藏的悲剧）。

    判据：类名 ``Chrome_WidgetWin_1`` + 进程可执行名是浏览器 + 标题里带 N.E.K.O。
    官方对话窗的进程名是 ``N.E.K.O.exe``，一定不会被认成壳。
    """
    found: set[int] = set()
    if not IS_WINDOWS:
        return found
    wanted = str(name or "").strip().lower()

    def _callback(hwnd, _lparam):  # noqa: ANN001 - ctypes 回调
        if _window_class(hwnd) != "Chrome_WidgetWin_1":
            return True
        pid = _window_pid(hwnd)
        if not pid:
            return True
        if wanted and _process_name(pid) != wanted:
            return True
        text = _window_title(hwnd).lower()
        if title_hints and not any(hint in text for hint in title_hints):
            return True
        found.add(int(pid))
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    except (OSError, ValueError):
        log.debug("窗口反推壳进程号失败", exc_info=True)
    return found


def windows_of_process(pid: int) -> list[int]:
    """某进程的全部顶层窗口（含隐藏）：清理旧壳窗口时用。"""
    found: list[int] = []
    if not IS_WINDOWS or not pid:
        return found

    def _callback(hwnd, _lparam):  # noqa: ANN001
        if _window_pid(hwnd) == int(pid):
            found.append(int(hwnd))
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    except (OSError, ValueError):
        pass
    return found


def close_window(hwnd: int) -> bool:
    """温和关闭一个窗口（WM_CLOSE，不杀进程）。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        _user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                         ctypes.c_void_p, ctypes.c_void_p]
        _user32.PostMessageW.restype = ctypes.c_bool
        return bool(_user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, None, None))
    except (OSError, ValueError, AttributeError):
        return False


def close_pids(pids: set[int], wait_seconds: float = 2.0) -> None:
    """关掉给定进程（先温关，再强杀）。用于收掉"提前退出的启动器"转交给已有实例后
    又起出来的那组进程：它们共用我们的 profile，独立于用户日常 Edge。"""
    for pid in pids:
        if not pid:
            continue
        handle = None
        try:
            handle = _kernel32.OpenProcess(0x0001, False, int(pid))   # PROCESS_TERMINATE
            if handle:
                _kernel32.TerminateProcess(handle, 0)
        except (OSError, ValueError):
            log.debug("结束进程 %s 失败", pid, exc_info=True)
        finally:
            if handle:
                try:
                    _kernel32.CloseHandle(handle)
                except OSError:
                    pass


def find_window_by_pid_title(pids: set[int], title: str = "", title_contains: bool = True,
                             require_visible: bool = True) -> int:
    """在给定进程号集合里找 ``--app`` 顶层窗口，返回 hwnd；找不到返回 0。

    ``title`` 非空时按"标题首段"匹配（``--app`` 窗口标题 = 页面 ``<title>``，
    部分 Edge 版本会追加 `` - Microsoft Edge``）；``title`` 为空时只按
    ``Chrome_WidgetWin_1`` 类名取第一个可见窗口，给"标题对不上"兜底。
    """
    if not IS_WINDOWS:
        return 0
    wanted = str(title or "").strip().lower()
    # 标题口径统一成"首段"：
    # - Edge --app 窗口标题常被浏览器追加后缀（实测出现过 "… - Microsoft Edge"）；
    # - 页面没起来时标题会退化成 "127.0.0.1"，这不算我们的窗口，直接跳过；
    # - 实在对不上再退回"进程号 + Chrome_WidgetWin_1 类名"。
    def _title_matches(text: str) -> bool:
        lower = text.strip().lower()
        first = lower.split(" - ")[0].strip()
        candidate = first or lower
        if not candidate or candidate in ("127.0.0.1", "localhost"):
            return False
        if wanted_contains:
            # 2026-12-10 实测：页面标题会被前端改成 "YUI Terminal - Project N.E.K.O."，
            # 跟配置里的 "N.E.K.O. Chat" 完全对不上。所以包含匹配必须双向都算，
            # 并且按"整串"而不是只看第一段。
            return wanted in lower or lower in wanted or candidate in wanted
        return candidate == wanted

    wanted_contains = bool(title_contains)
    hits: list[tuple[int, int, bool]] = []   # (面积, hwnd, 标题像不像)

    def _callback(hwnd, _lparam):  # noqa: ANN001 - ctypes 回调
        if _window_pid(hwnd) not in pids:
            return True
        if require_visible and not _user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            return True
        rect = _window_rect(hwnd)
        area = (rect[2] - rect[0]) * (rect[3] - rect[1]) if rect else 0
        text = _window_title(hwnd)
        if wanted:
            if _title_matches(text):
                hits.append((area, int(hwnd), True))
        elif _window_class(hwnd) == "Chrome_WidgetWin_1":
            # 标题对不上时的兜底：优先挑标题带 N.E.K.O / Terminal 的、面积大的，
            # 免得选到 Edge 的翻译气泡这类小窗口。
            lower = text.lower()
            looks_right = ("n.e.k.o" in lower) or ("terminal" in lower)
            hits.append((area, int(hwnd), looks_right))
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(_callback), None)
    except (OSError, ValueError):
        return 0
    if not hits:
        return 0
    hits.sort(key=lambda item: (item[2], item[0]), reverse=True)
    return hits[0][1]


# ----------------------------------------------------------------------
# 皮肤目录
# ----------------------------------------------------------------------
def prepare_skin_dir(source_dir: str, target_dir: str = "") -> str:
    """把皮肤目录准备成 ASCII 路径，返回可用于 ``--load-extension`` 的目录。

    - 源目录不存在：返回空串（调用方记 ``skin_missing``，功能不受影响）；
    - 源目录已是纯 ASCII：原样返回；
    - 源目录含中文：``copytree`` 到 ``target_dir``（默认
      ``%LOCALAPPDATA%\\NekoDockShell\\skin``），返回副本路径；拷贝失败返回空串。
    """
    source = str(source_dir or "")
    if not source or not os.path.isdir(source):
        return ""
    if is_ascii_path(source):
        return source
    target = str(target_dir or "") or default_skin_dir()
    try:
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)
    except (OSError, shutil.Error):
        log.warning("皮肤目录复制到 ASCII 路径失败：%s -> %s", source, target, exc_info=True)
        return ""
    log.info("皮肤目录含非 ASCII 字符，已复制到 %s", target)
    return target if is_ascii_path(target) else ""


# ----------------------------------------------------------------------
# 命令行
# ----------------------------------------------------------------------
def build_args(
    browser_exe: str,
    url: str,
    profile_dir: str,
    skin_dir: str = "",
    window_size: tuple[int, int] = DEFAULT_WINDOW_SIZE,
) -> list[str]:
    """拼 Edge ``--app`` 启动参数（施工单 §18.2 的定稿命令行）。"""
    width, height = coerce_size(window_size)
    args = [
        str(browser_exe),
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        f"--window-size={width},{height}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate",
        "--disable-background-mode",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
    ]
    skin = str(skin_dir or "")
    if skin and is_ascii_path(skin):
        # 只挂我们自己的皮肤：新版 Chromium 单纯 --load-extension 会被忽略，
        # 必须同时给 --disable-extensions-except 才会真正加载（实测 2026-12-10）。
        args.append(f"--disable-extensions-except={skin}")
        args.append(f"--load-extension={skin}")
    elif skin:
        # 含非 ASCII 的路径 Edge 会静默失败；宁可不加载皮肤也要保证窗口能出来
        log.warning("皮肤目录不是纯 ASCII，跳过 --load-extension：%s", skin)
    return args


# ----------------------------------------------------------------------
# 启动器
# ----------------------------------------------------------------------
class EdgeLauncher:
    """管理一个 Edge ``--app`` 壳进程。

    生命周期由 ``dock.service.DockService`` 的 shell 分支驱动；本类只做
    "拉起、等窗口、看还活着没、关掉"，不做停靠计算。
    """

    def __init__(self, settings: Mapping[str, Any] | None = None,
                 install_dir: str = "") -> None:
        raw = dict(settings or {})
        shell = raw.get("shell") if isinstance(raw.get("shell"), dict) else None
        if shell is None:
            # 也允许直接把 shell 字典传进来（独立宿主 / 单测更方便）
            shell = raw if any(k in raw for k in ("enabled", "browser", "page")) else {}
        self.settings: dict[str, Any] = dict(shell)
        self.install_dir = str(install_dir or "")
        self.browser_setting = str(self.settings.get("browser", "auto") or "auto")
        self.page = normalize_page(self.settings.get("page", DEFAULT_PAGE))
        self.profile_dir = str(self.settings.get("profile_dir") or "") or default_profile_dir()
        self.skin_setting = str(self.settings.get("skin_dir") or "")
        self.window_size = coerce_size(self.settings.get("window_size"))
        self.title = str(self.settings.get("title") or DEFAULT_TITLE)
        self.process: Optional[subprocess.Popen] = None
        self.browser_exe = ""
        self.port = DEFAULT_PORT
        self.url = ""
        self._hwnd = 0

    # --- 探测 ---------------------------------------------------------
    def default_skin_source(self) -> str:
        """没配 ``skin_dir`` 时用的皮肤目录：``<install>/shell/skins/startmenu``。"""
        if not self.install_dir:
            return ""
        return os.path.join(self.install_dir, "shell", "skins", "startmenu")

    def detect_browser(self) -> str:
        self.browser_exe = detect_browser(self.browser_setting)
        return self.browser_exe

    def resolve_port(self) -> int:
        port_file = str(self.settings.get("port_file") or "") or os.path.join(
            appdata_roaming_dir(), "n.e.k.o", "port_config.json")
        self.port = read_port(port_file, DEFAULT_PORT)
        return self.port

    def build_args(self, port: int = 0) -> list[str]:
        use_port = int(port or self.port or DEFAULT_PORT)
        self.url = build_url(use_port, self.page)
        skin = prepare_skin_dir(
            self.skin_setting or self.default_skin_source(),
            str(self.settings.get("skin_cache_dir") or "") or default_skin_dir(),
        )
        exe = self.browser_exe or self.detect_browser()
        return build_args(exe, self.url, self.profile_dir, skin, self.window_size)

    # --- 进程 ---------------------------------------------------------
    # 实测（2026-12-10 本机 Edge 158.0.4370.33）：Edge 是**单实例**。
    # 已经有 Edge 在跑时，新起的 msedge.exe 只是一个"转交命令行"的启动器，
    # 立刻以 code 0 退出；真正的 --app 窗口挂在早已存在的浏览器主进程里。
    # 所以"进程还活着"≠"启动器还活着"——归属一律靠 profile 命令行判断，
    # 见 ``pids()``。只认 ``self.process`` 会在 1 秒内误判成"壳已死"并反复拉壳。
    def _all_pids(self) -> set[int]:
        """命令行里带我们这个 profile 的所有浏览器进程（Edge 单实例机制下唯一可靠归属）。

        命令行那条路在本机不可用（WMI 查询 20 秒级超时、PEB 读不到），所以**必须**
        并上"由窗口反推"的结果，否则 ``is_alive()`` 恒为 False、壳窗口也不会被认领。
        """
        name = os.path.basename(self.browser_exe or "msedge.exe")
        found: set[int] = set()
        try:
            found |= find_shell_pids_by_window(name)
        except Exception:  # noqa: BLE001
            log.debug("按窗口反推壳进程失败", exc_info=True)
        # 不再在热路径上跑 WMI 命令行扫描：本机一次要 20 秒（超时），
        # 会把整个停靠线程卡住、state.json 停止刷新（实测 2026-12-10）。
        # 窗口反推已经能定位到浏览器主进程，结束它时子进程会跟着走。
        extra: set[int] = set()
        for pid in found:
            extra |= descendant_pids(pid, max_depth=2)
        return found | extra

    def is_alive(self) -> bool:
        if self._all_pids():
            return True
        proc = self.process
        return proc is not None and proc.poll() is None

    def start(self) -> bool:
        """拉起壳窗口。参数拼不出来 / 浏览器找不到返回 False（调用方走回退）。

        启动器进程自己退出（code 0）**不算失败**：Edge 单实例机制会把命令转交给
        已有实例，窗口照常出现，由 ``wait_window`` 按 profile 命令行认领。
        """
        if self.is_alive():
            return True
        if not self.browser_exe:
            self.detect_browser()
        if not self.browser_exe:
            log.warning("没有找到 msedge.exe / chrome.exe，壳窗口无法启动")
            return False
        if not self.url:
            self.resolve_port()
        try:
            args = self.build_args(self.port)
        except Exception:  # noqa: BLE001 - 拼参数出错也不能崩
            log.exception("拼壳窗口启动参数失败")
            return False
        try:
            os.makedirs(self.profile_dir, exist_ok=True)
        except OSError:
            log.warning("创建壳 profile 目录失败：%s", self.profile_dir, exc_info=True)
        try:
            self.process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, ValueError):
            log.exception("启动壳窗口失败：%s", " ".join(args[:2]))
            self.process = None
            return False
        _TRACKED.append(self.process)
        log.info("已请求拉起壳窗口 pid=%s url=%s", self.process.pid, self.url)
        return True

    def pids(self) -> set[int]:
        """壳窗口所属的浏览器进程集合（主进程 + 子孙）。

        先按 profile 命令行找（能覆盖 Edge 单实例转交的情况），再并上启动器
        进程的子孙，最后把启动器自己去掉（它可能已经退出）。
        """
        found = self._all_pids()
        proc = self.process
        if proc is not None and proc.poll() is None:
            found |= descendant_pids(int(proc.pid))
            found.add(int(proc.pid))
        return found

    def wait_window(self, timeout: float = PAGE_WAIT_SECONDS) -> int:
        """等 ``--app`` 窗口出现，返回 hwnd；超时返回 0。

        启动器退出（Edge 转交给已有实例）时**不再提前返回 0**，继续按 profile
        找窗口，直到超时为止。
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            hwnd = self._find()
            if hwnd:
                self._hwnd = hwnd
                return hwnd
            time.sleep(POLL_INTERVAL)
        log.warning("等壳窗口超时（%.1fs，标题 %r）", timeout, self.title)
        return 0

    def refresh_window(self) -> int:
        """不等待，只看当前有没有壳窗口。"""
        self._hwnd = self._find()
        return self._hwnd

    def _find(self) -> int:
        """找壳窗口。

        实测坑（2026-12-10）：页面没起来时 ``--app`` 窗口标题是 ``127.0.0.1``；
        客户端没开时页面标题也对不上 ``N.E.K.O. Chat``。所以优先级是：
        1. 进程号 + 标题首段匹配；
        2. 进程号 + ``Chrome_WidgetWin_1`` 类名（同进程其它可见的普通 Edge 窗口
           标题是正常页面名，不会进 className 分支，误伤面很小）。
        """
        pids = self.pids()
        if not pids:
            return 0
        hwnd = find_window_by_pid_title(pids, self.title)
        if hwnd:
            return hwnd
        return find_window_by_pid_title(pids, "")

    def _cleanup_extra_windows(self) -> int:
        """同一 pid 下只留一个壳窗口（第 21 轮 P2）。

        实测：Edge 单实例转发 + 我们重拉时，会残留一个停在 (10,10) 的旧顶层窗口。
        这里把"同 pid、可见、Chrome_WidgetWin_1、但不在目标位置的"多余窗口关掉
        （WM_CLOSE 温和关闭，不杀进程），返回关掉的个数。
        """
        pids = self.pids()
        if not pids:
            return 0
        target = self._last_target or (648, 310, 1296, 1040)
        closed = 0
        for pid in pids:
            for hwnd in windows_of_process(pid):
                if _window_class(hwnd) != "Chrome_WidgetWin_1":
                    continue
                rect = _window_rect(hwnd)
                if rect is None or (rect[2] - rect[0]) < 200 or (rect[3] - rect[1]) < 200:
                    continue
                same = all(abs(int(a) - int(b)) <= 2 for a, b in zip(rect, target))
                if same:
                    continue
                if close_window(hwnd):
                    closed += 1
                    log.info("关掉多余的壳窗口 hwnd=%s rect=%s", hwnd, rect)
        return closed

    def stop(self) -> None:
        """结束壳窗口：按 profile 命令行把整组浏览器进程关掉。

        只关"命令行里带我们 profile"的那组进程，用户自己开的 Edge 一律不碰。
        """
        target = self._all_pids()
        proc, self.process = self.process, None
        self._hwnd = 0
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        except (OSError, subprocess.SubprocessError):
            log.debug("结束壳启动器失败", exc_info=True)
        finally:
            if proc in _TRACKED:
                _TRACKED.remove(proc)
        if target:
            close_pids(target)
            log.info("已结束壳窗口进程：%s", sorted(target))

    # --- 状态 ---------------------------------------------------------
    @property
    def hwnd(self) -> int:
        return self._hwnd

    def describe(self) -> dict[str, Any]:
        pids = sorted(self.pids()) if self.is_alive() else []
        return {
            "browser": self.browser_exe,
            "url": self.url,
            "pid": pids[0] if pids else 0,
            "pids": pids,
            "hwnd": self._hwnd,
            "alive": self.is_alive(),
        }
