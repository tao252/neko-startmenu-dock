"""后台全量窗口采样：找出"按 Win 之后新出现的那个窗口"。

用法：
    python tools/watch_windows.py --seconds 300

每 0.2 秒枚举一次所有顶层窗口，只在窗口新增/消失/矩形/可见性/标题变化时写一行，
写到 tools/watch_log.jsonl。只读，不移动任何窗口。

为什么要全量：本机实测 StartMenuExperienceHost.exe 名下没有顶层窗口，
说明开始菜单被别的窗口托管，靠"猜类名"抓不到，只能靠开/关前后 diff。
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

# 纯噪音窗口：桌面壳、输入法，留着会淹没真正的信号
NOISE_CLASSES = {"Progman", "WorkerW", "MSCTFIME UI", "IME", "Base_PowerMessageWindow",
                 "GDI+ Window", "Default IME", "Electron_NotifyIconHostWindow"}


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _text(fn, hwnd, n=512):
    buf = ctypes.create_unicode_buffer(n)
    fn(hwnd, buf, n)
    return buf.value


def class_name(hwnd):
    return _text(user32.GetClassNameW, hwnd, 256)


def title(hwnd):
    return _text(user32.GetWindowTextW, hwnd)


def exe_name(hwnd):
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


def snapshot():
    cur = {}

    def cb(hwnd, _):
        c = class_name(hwnd)
        if c in NOISE_CLASSES:
            return True
        r = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w = r.right - r.left
        h = r.bottom - r.top
        if w <= 0 or h <= 0:
            return True
        cur[hwnd] = {
            "hwnd": hwnd,
            "class": c,
            "title": title(hwnd),
            "exe": exe_name(hwnd),
            "rect": [r.left, r.top, r.right, r.bottom],
            "visible": bool(user32.IsWindowVisible(hwnd)),
        }
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return cur


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--interval", type=float, default=0.15)
    args = ap.parse_args()

    log = Path(__file__).with_name("watch_log.jsonl")
    log.write_text("", encoding="utf-8")
    print(f"sampling for {args.seconds}s -> {log}", flush=True)

    t0 = time.time()
    state: dict[int, dict] = {}
    events = 0
    with log.open("a", encoding="utf-8", buffering=1) as fh:
        while time.time() - t0 < args.seconds:
            t = round(time.time() - t0, 2)
            cur = snapshot()

            for hwnd, w in cur.items():
                old = state.get(hwnd)
                if old is None:
                    fh.write(json.dumps({"t": t, "event": "new", **w}, ensure_ascii=False) + "\n")
                    events += 1
                elif (old["rect"], old["visible"], old["title"]) != (w["rect"], w["visible"], w["title"]):
                    fh.write(json.dumps({"t": t, "event": "update", **w}, ensure_ascii=False) + "\n")
                    events += 1

            for hwnd, old in state.items():
                if hwnd not in cur:
                    fh.write(json.dumps({"t": t, "event": "gone", "hwnd": hwnd,
                                         "class": old["class"], "title": old["title"],
                                         "exe": old["exe"], "rect": old["rect"]},
                                        ensure_ascii=False) + "\n")
                    events += 1

            state = cur
            time.sleep(args.interval)

    print(f"done, events={events}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
