"""针对性扫描：在开始菜单打开时，把它真正的窗口找出来。

假设：Win10 开始菜单可能是某个进程的**子窗口**（EnumWindows 只列顶层，
所以之前全量采样也没抓到）。这里同时枚举顶层窗口和所有子窗口，
只保留"看起来像开始菜单"的候选：靠屏幕左缘、宽度 400-1400、高度 > 400。

用法：
    python tools/startmenu_scan.py --seconds 90

结果写 tools/startmenu_log.jsonl，只记变化。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import time
from ctypes import wintypes
from pathlib import Path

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


def exe_of(hwnd):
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
        if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.rsplit("\\", 1)[-1]
    finally:
        kernel32.CloseHandle(h)


def collect():
    cands = []
    seen = set()

    def visit(hwnd):
        if hwnd in seen:
            return
        seen.add(hwnd)
        r = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return
        w, h = r.right - r.left, r.bottom - r.top
        if w >= 400 and h >= 400 and r.left <= 350 and w <= 1500:
            cands.append({
                "hwnd": hwnd,
                "parent": user32.GetParent(hwnd),
                "class": _text(user32.GetClassNameW, hwnd, 256),
                "title": _text(user32.GetWindowTextW, hwnd),
                "exe": exe_of(hwnd),
                "visible": bool(user32.IsWindowVisible(hwnd)),
                "rect": [r.left, r.top, r.right, r.bottom],
            })

    def cb(hwnd, _):
        visit(hwnd)
        return True

    # 顶层
    user32.EnumWindows(WNDENUMPROC(cb), 0)
    # 所有子窗口（对桌面窗口枚举子窗口会遍历整棵树）
    child_cb = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(
        lambda hwnd, _: (visit(hwnd), True)[1]
    )
    user32.EnumChildWindows(user32.GetDesktopWindow(), child_cb, 0)

    fg = user32.GetForegroundWindow()
    return {
        "cands": cands,
        "foreground": {
            "hwnd": fg,
            "class": _text(user32.GetClassNameW, fg, 256),
            "title": _text(user32.GetWindowTextW, fg),
            "exe": exe_of(fg),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=90)
    ap.add_argument("--interval", type=float, default=0.3)
    args = ap.parse_args()

    log = Path(__file__).with_name("startmenu_log.jsonl")
    log.write_text("", encoding="utf-8")
    print(f"scanning for {args.seconds}s -> {log}", flush=True)

    t0 = time.time()
    last = None
    with log.open("a", encoding="utf-8", buffering=1) as fh:
        while time.time() - t0 < args.seconds:
            cur = collect()
            if cur != last:
                fh.write(json.dumps({"t": round(time.time() - t0, 2), **cur},
                                    ensure_ascii=False) + "\n")
                last = cur
            time.sleep(args.interval)

    print("done", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
