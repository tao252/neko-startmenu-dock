"""保持停靠试验：把「人类 Terminal」面板搬到指定矩形，保持 N 秒后还原。

用法：
    python dock_hold.py --hold 90
    python dock_hold.py --hold 0 --no-restore     # 一直保持，不还原

只做 SetWindowPos，不注入、不钩子、不改客户端配置。
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowPos.restype = wt.BOOL
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD

EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def rect_of(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def title_of(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def pid_of(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def image_name(pid):
    # 用 QueryFullProcessImageNameW，避免依赖 psutil
    h = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.split("\\")[-1]
        return ""
    finally:
        kernel32.CloseHandle(h)


def list_windows():
    out = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        t = title_of(hwnd)
        if not t:
            return True
        exe = image_name(pid_of(hwnd))
        if not exe.lower().startswith("n.e.k.o"):
            return True
        out.append((hwnd, t, rect_of(hwnd)))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return out


def move(hwnd, rect):
    x1, y1, x2, y2 = rect
    ok = user32.SetWindowPos(hwnd, None, x1, y1, x2 - x1, y2 - y1,
                             SWP_NOZORDER | SWP_NOACTIVATE)
    return bool(ok), ctypes.get_last_error()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rect", default="648,310,1138,1040")
    ap.add_argument("--hold", type=int, default=90)
    ap.add_argument("--no-restore", action="store_true")
    a = ap.parse_args()
    target = tuple(int(x) for x in a.rect.split(","))

    wins = list_windows()
    print("可见窗口：", flush=True)
    for hwnd, t, r in wins:
        print(f"  hwnd={hwnd} {t[:40]!r} rect={r}", flush=True)

    cand = [w for w in wins if "terminal" in w[1].lower() and w[2][2] - w[2][0] < 800]
    if not cand:
        print("没找到面板窗口", flush=True)
        return
    hwnd, title, before = max(cand, key=lambda w: (w[2][2] - w[2][0]) * (w[2][3] - w[2][1]))
    print(f"目标 hwnd={hwnd} {title!r} 原始 rect={before}", flush=True)

    ok, err = move(hwnd, target)
    print(f"移动 ok={ok} err={err} 现在 rect={rect_of(hwnd)}", flush=True)

    if a.hold > 0:
        step = 2
        for i in range(0, a.hold, step):
            time.sleep(step)
            print(f"  +{i + step:3d}s rect={rect_of(hwnd)}", flush=True)

    if not a.no_restore:
        move(hwnd, before)
        print(f"还原后 rect={rect_of(hwnd)}", flush=True)


if __name__ == "__main__":
    main()
