"""Win32 底层封装：只做 Win32 调用与窗口枚举，不写业务判断。

为什么用 ctypes 而不是 pywin32：
本机客户端自带的 Python 运行时里有 ``win32api.pyd``、``pywintypes311.dll``，
但**没有** ``win32gui.pyd`` / ``win32con.py``；``tkinter`` 也缺包目录。
所以这里只用标准库 ctypes + user32.dll，零第三方依赖，最不容易被安全软件误伤。

硬性约束（写进验收）：
- 不安装任何全局键盘/鼠标钩子（WH_KEYBOARD_LL / WH_MOUSE_LL），也不要
  输 入 注入（SendInput），避免杀软报"键鼠监听"。
- 不注入 explorer.exe、不修改开始菜单窗口大小和位置、不改注册表。
- 所有 SetWindowPos 都带 SWP_NOACTIVATE，防止抢焦点把开始菜单顶掉。

本模块只回答"窗口现在是什么样、能做成什么样"，不回答"该不该动"。
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# --- 常量 -----------------------------------------------------------------
SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
SW_RESTORE = 9

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080
SWP_NOOWNERZORDER = 0x0200

GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
# 标准窗口样式位（去标题栏用）
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000

MONITOR_DEFAULTTONEAREST = 0x00000002

# DPI 感知模式（Windows 10 1703+ 才有 SetProcessDpiAwarenessContext）
DPI_AWARENESS_CONTEXT_UNAWARE = -1
DPI_AWARENESS_CONTEXT_SYSTEM_AWARE = -2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = -3
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 工具窗口（桌宠小窗/托盘菜单一类）不该被当成"启动器/加载窗"以外的候选时排除
MAX_TITLE_LEN = 512
MAX_PATH_LEN = 1024


if IS_WINDOWS:  # pragma: no cover - 非 Windows 上无法运行，只需能导入

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    # --- 函数原型 ---------------------------------------------------------
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL

    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetClientRect.restype = wintypes.BOOL

    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL

    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL

    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    # 64 位进程里窗口样式是 32 位，用 LONG 足够；保留 GetWindowLongPtrW 兜底
    if ctypes.sizeof(ctypes.c_void_p) == 8 and hasattr(user32, "GetWindowLongPtrW"):
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t

    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int

    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE

    user32.MonitorFromPoint.argtypes = [POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE

    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL

    # SetThreadDpiAwarenessContext 只在 1703+ 有；缺失时用 getattr 判断
    if hasattr(user32, "SetProcessDpiAwarenessContext"):
        user32.SetProcessDpiAwarenessContext.argtypes = [wintypes.HANDLE]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE

    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL


# --- 基础操作 -------------------------------------------------------------
def enable_dpi_awareness() -> bool:
    """尽早调用一次（插件进程启动时），否则 125% 缩放下坐标会整体偏移。

    调 ``SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)``；
    已经设置过（或老系统没有这个 API）时返回 False，不抛异常。
    必须在任何窗口查询之前调用才有效。
    """
    if not IS_WINDOWS:
        return False
    setter = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if setter is None:
        log.debug("当前系统没有 SetProcessDpiAwarenessContext，跳过 DPI 感知设置")
        return False
    try:
        ok = bool(setter(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)))
        if not ok:
            log.debug("SetProcessDpiAwarenessContext 失败 err=%s（通常是已设置过）", ctypes.get_last_error())
        return ok
    except Exception:  # noqa: BLE001 - DPI 设置失败不该让插件崩
        log.debug("SetProcessDpiAwarenessContext 调用异常", exc_info=True)
        return False


def is_window(hwnd: int) -> bool:
    """句柄是否仍指向一个存在的窗口（客户端重启后旧 HWND 会失效）。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(user32.IsWindow(wintypes.HWND(hwnd)))
    except Exception:  # noqa: BLE001
        return False


def get_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """返回 (left, top, right, bottom)；窗口失效返回 None。"""
    if not IS_WINDOWS or not hwnd:
        return None
    try:
        rect = RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            log.debug("GetWindowRect(%s) 失败 err=%s", hwnd, ctypes.get_last_error())
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:  # noqa: BLE001
        log.debug("GetWindowRect(%s) 异常", hwnd, exc_info=True)
        return None


def is_visible(hwnd: int) -> bool:
    """窗口可见性。

    开始菜单的"正在关闭动画"阶段 IsWindowVisible 仍为 True，
    所以上层要配合去抖（连续两轮一致）一起判断。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(user32.IsWindowVisible(wintypes.HWND(hwnd)))
    except Exception:  # noqa: BLE001
        return False


def is_minimized(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(user32.IsIconic(wintypes.HWND(hwnd)))
    except Exception:  # noqa: BLE001
        return False


def set_rect(
    hwnd: int,
    rect: tuple[int, int, int, int],
    show: bool = False,
    no_zorder: bool = True,
) -> bool:
    """把窗口移到 rect，不抢焦点。

    ``SetWindowPos(hwnd, 0, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE |
    SWP_NOOWNERZORDER | (SWP_SHOWWINDOW if show else 0))``

    移动前若窗口处于最小化（IsIconic），先 ``ShowWindow(SW_RESTORE)``，
    否则 SetWindowPos 不会生效 —— 这是最常见的"位置不动"原因。
    """
    if not IS_WINDOWS or not hwnd or not is_window(hwnd):
        return False

    left, top, right, bottom = (int(v) for v in rect)
    width = max(1, right - left)
    height = max(1, bottom - top)

    try:
        if user32.IsIconic(wintypes.HWND(hwnd)):
            user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)

        flags = SWP_NOACTIVATE | SWP_NOOWNERZORDER
        if no_zorder:
            flags |= SWP_NOZORDER
        if show:
            flags |= SWP_SHOWWINDOW

        ok = bool(
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                None,
                left,
                top,
                width,
                height,
                flags,
            )
        )
        if not ok:
            log.debug("SetWindowPos(%s) 失败 err=%s", hwnd, ctypes.get_last_error())
        return ok
    except Exception:  # noqa: BLE001
        log.debug("SetWindowPos(%s) 异常", hwnd, exc_info=True)
        return False


def show_no_activate(hwnd: int) -> None:
    """ShowWindow(hwnd, SW_SHOWNOACTIVATE)。"""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOWNOACTIVATE)
    except Exception:  # noqa: BLE001
        log.debug("ShowWindow(SW_SHOWNOACTIVATE) 异常", exc_info=True)


def hide(hwnd: int) -> None:
    """ShowWindow(hwnd, SW_HIDE)。"""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32.ShowWindow(wintypes.HWND(hwnd), SW_HIDE)
    except Exception:  # noqa: BLE001
        log.debug("ShowWindow(SW_HIDE) 异常", exc_info=True)


def strip_caption(hwnd: int, keep_resizable: bool = False) -> bool:
    """去掉窗口标题栏/边框，让壳窗口看起来是"面板"而不是"另一个窗口"。

    为什么要手动去边框（实测 2026-12-10）：Edge ``--app`` 窗口自带
    ``WS_CAPTION``（最小化/最大化/关闭按钮 + 32px 高的白条），贴在开始菜单旁边
    时一眼就能看出是"另开的浏览器窗口"，这正是用户说的"割裂感"。

    做法：``GetWindowLong(GWL_STYLE)`` 摘掉 ``WS_CAPTION``（连带最小化/最大化/
    系统菜单），再 ``SetWindowPos(SWP_FRAMECHANGED)`` 让系统重算非客户区。
    纯 Win32 样式位操作，不注入、不钩子。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        style = int(user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_STYLE)) & 0xFFFFFFFF
        new_style = style & ~(WS_CAPTION | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)
        if not keep_resizable:
            new_style &= ~WS_THICKFRAME
        if new_style == style:
            return True
        user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_STYLE, new_style)
        user32.SetWindowPos(
            wintypes.HWND(hwnd), None, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return True
    except Exception:  # noqa: BLE001
        log.debug("去标题栏失败 hwnd=%s", hwnd, exc_info=True)
        return False


def set_topmost(hwnd: int, on: bool = True) -> bool:
    """把窗口钉成置顶（``HWND_TOPMOST``）/ 取消置顶。

    为什么需要：开始菜单一打开就是置顶的，如果我们的面板只是普通窗口，
    前台那个最大化的程序（QQ/浏览器/豆包）会把它整块盖住——用户按 Win 之后
    左边是菜单、右边空一片，等于没做。壳窗口自己钉置顶，菜单收起时随隐藏逻辑收掉。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        insert_after = wintypes.HWND(-1 if on else -2)   # HWND_TOPMOST / HWND_NOTOPMOST
        return bool(user32.SetWindowPos(
            wintypes.HWND(hwnd), insert_after, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        ))
    except Exception:  # noqa: BLE001
        log.debug("设置置顶失败 hwnd=%s", hwnd, exc_info=True)
        return False


def window_text(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(MAX_TITLE_LEN)
        length = user32.GetWindowTextW(wintypes.HWND(hwnd), buf, MAX_TITLE_LEN)
        return buf.value[:length] if length > 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def class_name(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(MAX_TITLE_LEN)
        user32.GetClassNameW(wintypes.HWND(hwnd), buf, MAX_TITLE_LEN)
        return buf.value
    except Exception:  # noqa: BLE001
        return ""


def process_id(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    try:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:  # noqa: BLE001
        return 0


def foreground_window() -> int:
    """当前前台窗口 HWND；没有则 0。

    开始菜单打开时它一定成为前台窗口（开始菜单自身枚举不到，但这条路稳定）。
    """
    if not IS_WINDOWS:
        return 0
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:  # noqa: BLE001
        return 0


def process_image_name(hwnd: int) -> str:
    """窗口所属进程的可执行文件名（保留原大小写），失败返回空串。

    ``GetWindowThreadProcessId`` -> ``OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)``
    -> ``QueryFullProcessImageNameW`` -> 取 basename -> ``CloseHandle``。
    权限不足（提权进程的窗口）时直接返回空串，不抛异常。
    """
    if not IS_WINDOWS or not hwnd:
        return ""
    handle = None
    try:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        buf = ctypes.create_unicode_buffer(MAX_PATH_LEN)
        size = wintypes.DWORD(MAX_PATH_LEN)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value)
    except Exception:  # noqa: BLE001
        return ""
    finally:
        if handle:
            try:
                kernel32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass


def ex_style(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    try:
        return int(user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)) & 0xFFFFFFFF
    except Exception:  # noqa: BLE001
        return 0


def has_ex_style(hwnd: int, style: int) -> bool:
    return bool(ex_style(hwnd) & style)


def enum_top_windows() -> list[int]:
    """枚举所有顶层窗口 HWND。

    EnumWindows 回调里只存句柄，不做任何重活，否则遍历几十个窗口时会拖慢 explorer。
    """
    if not IS_WINDOWS:
        return []
    handles: list[int] = []

    def _callback(hwnd, _lparam):  # noqa: ANN001 - ctypes 回调
        handles.append(int(hwnd))
        return True

    try:
        callback = WNDENUMPROC(_callback)
        user32.EnumWindows(callback, 0)
    except Exception:  # noqa: BLE001
        log.debug("EnumWindows 异常", exc_info=True)
    return handles


def _monitor_info_from_handle(handle: int) -> MONITORINFO | None:
    if not handle:
        return None
    try:
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(wintypes.HANDLE(handle), ctypes.byref(info)):
            return None
        return info
    except Exception:  # noqa: BLE001
        return None


def monitor_bounds(hwnd: int) -> tuple[int, int, int, int]:
    """当前窗口所在显示器的**整块**区域 rcMonitor。"""
    if not IS_WINDOWS:
        return (0, 0, 1920, 1080)
    shape = None
    try:
        handle = user32.MonitorFromWindow(wintypes.HWND(hwnd or 0), MONITOR_DEFAULTTONEAREST)
        shape = _monitor_info_from_handle(handle)
    except Exception:  # noqa: BLE001
        shape = None
    if shape is None:
        return (0, 0, 1920, 1080)
    r = shape.rcMonitor
    return (r.left, r.top, r.right, r.bottom)


def monitor_work_area(hwnd: int) -> tuple[int, int, int, int]:
    """当前窗口所在显示器的可用工作区（已扣掉任务栏）。

    任务栏在左/上时 ``rcWork.left/top`` 不为 0，用它可以避免窗口盖住任务栏。
    """
    if not IS_WINDOWS:
        return (0, 0, 1920, 1040)
    shape = None
    try:
        handle = user32.MonitorFromWindow(wintypes.HWND(hwnd or 0), MONITOR_DEFAULTTONEAREST)
        shape = _monitor_info_from_handle(handle)
    except Exception:  # noqa: BLE001
        shape = None
    if shape is None:
        return (0, 0, 1920, 1040)
    r = shape.rcWork
    return (r.left, r.top, r.right, r.bottom)


def is_primary_monitor(hwnd: int) -> bool:
    """窗口所在显示器是不是主屏（开始菜单只画在主屏上）。"""
    if not IS_WINDOWS:
        return True
    try:
        handle = user32.MonitorFromWindow(wintypes.HWND(hwnd or 0), MONITOR_DEFAULTTONEAREST)
        shape = _monitor_info_from_handle(handle)
        if shape is None:
            return True
        # MONITORINFOF_PRIMARY = 1
        return bool(shape.dwFlags & 1)
    except Exception:  # noqa: BLE001
        return True


def dpi_scale(hwnd: int) -> float:
    """窗口所在显示器的缩放比例（1.0 / 1.25 / 1.5 ...）。

    只用于面板展示与日志；几何计算全部在物理像素下完成，不依赖它。
    """
    if not IS_WINDOWS:
        return 1.0
    try:  # Windows 10 1607+
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.GetDpiForMonitor.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        ]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
        handle = user32.MonitorFromWindow(wintypes.HWND(hwnd or 0), MONITOR_DEFAULTTONEAREST)
        dpi_x = wintypes.UINT(96)
        dpi_y = wintypes.UINT(96)
        shcore.GetDpiForMonitor(handle, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        if dpi_x.value > 0:
            return round(dpi_x.value / 96.0, 4)
    except Exception:  # noqa: BLE001
        pass
    return 1.0


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    exe: str
    rect: tuple[int, int, int, int] | None
    visible: bool
    minimized: bool

    @property
    def width(self) -> int:
        return 0 if self.rect is None else max(0, self.rect[2] - self.rect[0])

    @property
    def height(self) -> int:
        return 0 if self.rect is None else max(0, self.rect[3] - self.rect[1])

    @property
    def area(self) -> int:
        return self.width * self.height

    def to_dict(self) -> dict[str, object]:
        return {
            "hwnd": self.hwnd,
            "title": self.title,
            "class": self.class_name,
            "exe": self.exe,
            "rect": list(self.rect) if self.rect else None,
            "visible": self.visible,
            "minimized": self.minimized,
        }


def inspect(hwnd: int) -> WindowInfo | None:
    """一次拿到窗口的全部可见信息（调试 / 面板展示用）。"""
    if not IS_WINDOWS or not hwnd or not is_window(hwnd):
        return None
    rect = get_rect(hwnd)
    return WindowInfo(
        hwnd=int(hwnd),
        title=window_text(hwnd),
        class_name=class_name(hwnd),
        exe=process_image_name(hwnd),
        rect=rect,
        visible=is_visible(hwnd),
        minimized=is_minimized(hwnd),
    )


# --- 业务级查找 -----------------------------------------------------------
# 施工单 7.1 的判定口径，集中在这里，避免 service 里散落魔法数。
MIN_AREA = (300, 300)              # 小于 300×300 的一律不要（桌宠小窗 192×330、加载窗）
FULLSCREEN_LIMIT = (1200, 1100)    # 大于这个视为全屏窗口，不接管
EXCLUDE_TITLE_KEYWORDS = ("loading", "toast", "退出", "exit", "splash")
CLIENT_TITLE_HINT = "terminal"
# v0.2.0：壳窗口（Edge --app）里这些标题一定不是对话页，直接排除
SHELL_SKIP_TITLES = ("新标签页", "new tab", "设置", "settings", "extensions", "about:")


def _client_candidates(match: str) -> list[WindowInfo]:
    """按进程名（或标题兜底）收集可能的客户端窗口。"""
    needle = (match or "N.E.K.O").strip().lower()
    candidates: list[WindowInfo] = []
    for hwnd in enum_top_windows():
        info = inspect(hwnd)
        if info is None:
            continue
        exe = info.exe.lower()
        title = info.title.lower()
        # 进程可执行名以 N.E.K.O 开头（默认），或用户配置的匹配名出现在 exe / 标题里
        if not (
            exe.startswith("n.e.k.o")
            or (needle and needle in exe)
            or (needle and needle in title)
        ):
            continue
        candidates.append(info)
    return candidates


def list_client_windows(match: str = "N.E.K.O") -> list[WindowInfo]:
    """列出所有像"猫娘客户端"的窗口（含隐藏的），调试用。"""
    return _client_candidates(match)


def _is_client_candidate(info: WindowInfo) -> bool:
    """施工单 7.1 的排除规则：可见、面积够、不是工具窗、标题不是 loading/toast。"""
    if not info.visible or info.rect is None:
        return False
    width, height = info.width, info.height
    if width < MIN_AREA[0] or height < MIN_AREA[1]:
        return False
    if has_ex_style(info.hwnd, WS_EX_TOOLWINDOW):
        return False
    title = info.title.lower()
    if any(keyword in title for keyword in EXCLUDE_TITLE_KEYWORDS):
        return False
    return True


def is_window_visible(hwnd: int) -> bool:
    """``IsWindowVisible`` 的别名（v0.2.0：service 维持隐藏官方对话窗时用）。"""
    return is_visible(hwnd)


def is_system_dark() -> bool:
    """系统是否深色主题（``AppsUseLightTheme`` = 0）。

    v0.3.0：WebView2 宿主的主题跟随用它（施工单 v2 §8）。读的是 HKCU 的
    用户界面设置，不是"改注册表"——只读，红线允许。
    """
    if not IS_WINDOWS:
        return False
    try:
        import winreg  # noqa: WPS433 - 只有 Windows 才有
        path = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except (OSError, ValueError, ImportError, TypeError):
        return False


def find_window_any_class(hwnd: int) -> bool:
    """窗口是否还在（``IsWindow`` 的别名，给宿主分支做快速校验）。"""
    return is_window(hwnd)


def windows_of_process(pid: int) -> list[int]:
    """某进程的所有顶层窗口句柄（v0.3.0：清理宿主的旧隐藏窗口用）。"""
    if not IS_WINDOWS or not pid:
        return []
    found: list[int] = []
    for hwnd in enum_top_windows():
        try:
            if int(process_id(hwnd)) == int(pid):
                found.append(int(hwnd))
        except Exception:  # noqa: BLE001
            continue
    return found


def window_text_matches(hwnd: int, hints: tuple[str, ...]) -> bool:
    """窗口标题是否包含任一提示词（用于按"包含 N.E.K.O"识别壳窗口）。"""
    text = window_text(hwnd).lower()
    return any(h.lower() in text for h in hints if h)


def _match_shell_window(
    info: WindowInfo,
    target_process: str,
    target_title: str,
    title_contains: bool,
) -> bool:
    """壳窗口（Edge ``--app``）判定：进程名 + 标题。

    - 进程名：``target_process`` 只写 ``msedge`` 也行，写成 ``msedge.exe`` 也行；
    - 标题：``--app`` 窗口标题等于页面 ``<title>``（``N.E.K.O. Chat``），
      部分 Edge 版本会追加 `` - Microsoft Edge``，所以默认按"包含"匹配；
    - 明显是浏览器设置页/新标签页的窗口直接排除。
    """
    exe = info.exe.lower()
    process = (target_process or "").strip().lower()
    if process:
        stem = process[:-4] if process.endswith(".exe") else process
        if not exe.startswith(stem):
            return False
    title = (target_title or "").strip().lower()
    if title:
        text = info.title.strip().lower()
        if title_contains:
            if title not in text:
                return False
        elif text != title:
            return False
    lower_title = info.title.lower()
    if any(skip in lower_title for skip in SHELL_SKIP_TITLES):
        return False
    return True


def find_client_window_with_title(
    target_process: str,
    target_title: str,
    title_contains: bool = True,
) -> tuple[int, str]:
    """按进程名 + 标题找壳窗口，返回 ``(hwnd, 标题)``；找不到返回 ``(0, "")``。

    给"维持隐藏官方对话窗"用：找到之后每轮比对标题是否还是同一个，
    壳窗口换了对象（用户重开）时上层能立刻知道。
    """
    process = (target_process or "").strip()
    title = (target_title or "").strip()
    if not process and not title:
        return (0, "")
    pool = [
        info
        for info in _all_windows()
        if _match_shell_window(info, process, title, title_contains)
    ]
    if not pool:
        return (0, "")
    best = max(pool, key=lambda item: (item.area, item.visible))
    if best.width < MIN_AREA[0] or best.height < MIN_AREA[1]:
        return (0, "")
    return (int(best.hwnd), best.title)


def _all_windows() -> list[WindowInfo]:
    """枚举所有顶层窗口（含隐藏的），壳窗口"被最小化/被藏"时也要能找到。"""
    pool: list[WindowInfo] = []
    for hwnd in enum_top_windows():
        info = inspect(hwnd)
        if info is not None:
            pool.append(info)
    return pool


def client_owned_by_external_process(match: str = "N.E.K.O") -> Optional[bool]:
    """官方客户端窗口是否属于**当前进程以外**的进程（施工单 v2 §6）。

    返回三种取值：
    - ``True``：找到了别的进程的客户端窗口；
    - ``False``：找到了客户端窗口，但全都是本进程自己的；
    - ``None``：没找到 / 判断不出来（调用方应当放行，不要误伤）。

    以前没有这个判断：用户手动 ``python neko_dock.py`` 调试时，本进程名同样会被
    ``client_match`` 命中，结果把**自己的**窗口当成官方对话窗藏掉。
    """
    if not IS_WINDOWS:
        return None
    me = os.getpid()
    seen = False
    for info in _all_windows():
        exe = info.exe.lower()
        if not exe.startswith((match or "n.e.k.o").lower()):
            continue
        seen = True
        try:
            if int(process_id(info.hwnd)) == me:
                continue
        except Exception:  # noqa: BLE001
            return None          # 拿不到属主就别下结论
        return True
    return False if seen else None


def find_client_window(
    match: str = "N.E.K.O",
    target_process: str = "",
    target_title: str = "",
) -> int:
    """找到停靠目标窗口。

    v0.2.0 A 路线：给了 ``target_process`` / ``target_title`` 就按壳窗口规则匹配
    （见 :func:`_match_shell_window`）；**都不给时完全沿用旧逻辑**（下面的
    施工单 7.1 判定），保证既有测试与官方面板模式不被破坏。

    旧逻辑判定顺序（施工单 7.1，不要只靠标题，标题会随语言变）：
    1. 进程可执行名以 ``N.E.K.O`` 开头，且窗口可见、面积 ≥ 300×300、
       不是工具窗口、标题不含 loading/toast/退出；
    2. **优先**取标题含 ``terminal`` 的窗口里面积最大的；
    3. 没有 Terminal 时，退回到"面积在 300×300 到 1200×1100 之间"的最大者（排除全屏）；
    4. 桌宠小窗宽度 < 300，在第 1 步就被排除了；
    5. 找不到返回 0。

    注意：全屏终端（1920×1040）也算"标题含 terminal"，但它超出 1200×1100，
    所以在第 2 步另加一条上限，确保只挑到 490×920 那块面板。
    """
    if target_process or target_title:
        hwnd, _title = find_client_window_with_title(
            target_process, target_title, title_contains=True
        )
        return hwnd

    pool = [info for info in _client_candidates(match) if _is_client_candidate(info)]
    if not pool:
        return 0

    terminals = [
        info
        for info in pool
        if CLIENT_TITLE_HINT in info.title.lower()
        and info.width <= FULLSCREEN_LIMIT[0] * 2
        and info.height <= FULLSCREEN_LIMIT[1] * 2
    ]
    if terminals:
        return int(max(terminals, key=lambda item: item.area).hwnd)

    bounded = [
        info
        for info in pool
        if MIN_AREA[0] <= info.width <= FULLSCREEN_LIMIT[0]
        and MIN_AREA[1] <= info.height <= FULLSCREEN_LIMIT[1]
    ]
    if bounded:
        return int(max(bounded, key=lambda item: item.area).hwnd)

    return 0


def count_client_windows(match: str = "N.E.K.O") -> int:
    """有多少个"像客户端面板"的窗口（多开时提示用）。

    桌宠全屏层（1919×1079）和小圆球（88×88）都不算：
    只统计落在 MIN_AREA~FULLSCREEN_LIMIT 之间的那个尺寸段。
    """
    return len(
        [
            info
            for info in _client_candidates(match)
            if _is_client_candidate(info)
            and info.width <= FULLSCREEN_LIMIT[0]
            and info.height <= FULLSCREEN_LIMIT[1]
        ]
    )


def is_fullscreen_window(hwnd: int) -> bool:
    """窗口是否铺满整块显示器（全屏游戏 / 全屏视频）。

    只比较窗口矩形与显示器矩形，不判断是否可见，由调用方决定用途。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    rect = get_rect(hwnd)
    if rect is None:
        return False
    try:
        monitor = monitor_bounds(hwnd)
    except Exception:  # noqa: BLE001
        return False
    m_left, m_top, m_right, m_bottom = monitor
    left, top, right, bottom = rect
    tolerance = 2
    return (
        left <= m_left + tolerance
        and top <= m_top + tolerance
        and right >= m_right - tolerance
        and bottom >= m_bottom - tolerance
    )
