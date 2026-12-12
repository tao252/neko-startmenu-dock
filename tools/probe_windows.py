"""只读窗口探测：确认 Win10 开始菜单与 N.E.K.O. 客户端窗口能否被抓到。

用法：
    python tools/probe_windows.py

只读，不移动、不改任何窗口。输出分三块：
1. 所有 Windows.UI.Core.CoreWindow 窗口（开始菜单候选）
2. 所有进程名含 N.E.K.O / neko 的顶层窗口
3. 当前前台窗口与屏幕信息
"""

from __future__ import annotations

import ctypes
import json
import sys
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_text(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def exe_name(hwnd: int) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        if not ok:
            return ""
        return buf.value.rsplit("\\", 1)[-1]
    finally:
        kernel32.CloseHandle(h)


def rect(hwnd: int):
    r = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return [r.left, r.top, r.right, r.bottom]


def visible(hwnd: int) -> bool:
    return bool(user32.IsWindowVisible(hwnd))


def monitor_info(hwnd: int):
    hmon = user32.MonitorFromWindow(hwnd, 2)
    if not hmon:
        return None
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return None
    return {
        "monitor": [mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom],
        "work": [mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom],
    }


def main() -> int:
    rows = []

    def cb(hwnd, _lparam):
        rows.append(
            {
                "hwnd": hwnd,
                "class": class_name(hwnd),
                "title": window_text(hwnd),
                "exe": exe_name(hwnd),
                "rect": rect(hwnd),
                "visible": visible(hwnd),
                "minimized": bool(user32.IsIconic(hwnd)),
            }
        )
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)

    core = [r for r in rows if r["class"] == "Windows.UI.Core.CoreWindow"]
    neko = [
        r
        for r in rows
        if ("N.E.K.O" in (r["exe"] or "").upper()) or ("NEKO" in (r["exe"] or "").upper())
        or ("N.E.K.O" in (r["title"] or "").upper()) or ("猫娘" in (r["title"] or ""))
    ]
    fg = user32.GetForegroundWindow()
    fg_row = next((r for r in rows if r["hwnd"] == fg), None)

    report = {
        "python": sys.version.split()[0],
        "screen_of_foreground": monitor_info(fg) if fg else None,
        "foreground": fg_row,
        "core_corewindow": core,
        "neko_windows": neko,
        "visible_big_windows": [
            r
            for r in rows
            if r["visible"] and r["rect"] and (r["rect"][2] - r["rect"][0]) >= 300 and (r["rect"][3] - r["rect"][1]) >= 300
        ][:15],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
