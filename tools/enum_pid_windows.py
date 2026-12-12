"""按进程 PID 枚举顶层窗口（含隐藏窗口），用于定位开始菜单等系统 UI。

用法：
    python tools/enum_pid_windows.py StartMenuExperienceHost SearchApp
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
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _text(fn, hwnd, n=512):
    buf = ctypes.create_unicode_buffer(n)
    fn(hwnd, buf, n)
    return buf.value


def exe_of_pid(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.rsplit("\\", 1)[-1]
    finally:
        kernel32.CloseHandle(h)


def target_pids(names: list[str]) -> dict[int, str]:
    pids: dict[int, str] = {}

    def cb(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            exe = exe_of_pid(pid.value)
            if exe.lower().removesuffix(".exe") in [n.lower() for n in names]:
                pids[pid.value] = exe
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return pids


def main() -> int:
    args = sys.argv[1:] or ["StartMenuExperienceHost"]
    names = [a for a in args if not a.isdigit()]
    pids: dict[int, str] = target_pids(names) if names else {}
    for a in args:
        if a.isdigit():
            pids[int(a)] = ""
    print("matched pids:", pids)

    rows = []
    target = set(pids)

    def cb(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in target:
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            rows.append({
                "pid": pid.value,
                "hwnd": hwnd,
                "class": _text(user32.GetClassNameW, hwnd, 256),
                "title": _text(user32.GetWindowTextW, hwnd),
                "visible": bool(user32.IsWindowVisible(hwnd)),
                "iconic": bool(user32.IsIconic(hwnd)),
                "rect": [r.left, r.top, r.right, r.bottom],
            })
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
