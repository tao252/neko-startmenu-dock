"""前台窗口监控：直接读 GetForegroundWindow 的矩形。

为什么用这个：开始菜单窗口在 EnumWindows 里根本枚举不到（实测），
但点开时它会成为前台窗口，而 GetWindowRect 对任何 HWND 都能用，
哪怕它不在枚举结果里。所以这条路能拿到开始菜单的真实矩形。

用法：
    python tools/focus_monitor.py --seconds 300

变化时写 tools/focus_log.jsonl。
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


def fg_info():
    fg = user32.GetForegroundWindow()
    r = RECT()
    user32.GetWindowRect(fg, ctypes.byref(r))
    return {
        "hwnd": fg,
        "exe": exe_of(fg),
        "class": _text(user32.GetClassNameW, fg, 256),
        "title": _text(user32.GetWindowTextW, fg),
        "visible": bool(user32.IsWindowVisible(fg)),
        "rect": [r.left, r.top, r.right, r.bottom],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--interval", type=float, default=0.2)
    args = ap.parse_args()

    log = Path(__file__).with_name("focus_log.jsonl")
    log.write_text("", encoding="utf-8")
    print(f"monitoring foreground for {args.seconds}s -> {log}", flush=True)

    t0 = time.time()
    last = None
    with log.open("a", encoding="utf-8", buffering=1) as fh:
        while time.time() - t0 < args.seconds:
            cur = fg_info()
            if cur != last:
                fh.write(json.dumps({"t": round(time.time() - t0, 2), **cur},
                                    ensure_ascii=False) + "\n")
                last = cur
            time.sleep(args.interval)
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
