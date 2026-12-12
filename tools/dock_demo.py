"""搬运试验：把客户端的面板窗口挪到"开始菜单右侧"，观察会不会被拽回去。

用法：
    python tools/dock_demo.py --dry            # 只打印找到的窗口，不动
    python tools/dock_demo.py --move           # 搬过去，5 秒后还原

设计：
- 目标窗口：进程为 N.E.K.O.exe、标题含 "Terminal" 的可见窗口；
  找不到就退回到面积最大的可见 N.E.K.O 窗口。
- 目标矩形：默认 [648, 310, 1138, 1040]，即从实测的开始菜单右边缘（648）起，
  宽 490、高 730；可用 --rect 覆盖。
- 全程记录原矩形，最后一定还原；只用 SWP_NOACTIVATE，不抢焦点。
"""

from __future__ import annotations

import argparse
import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_NOOWNERZORDER = 0x0200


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


def rect_of(hwnd):
    r = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return [r.left, r.top, r.right, r.bottom]


def find_candidates():
    out = []

    def cb(hwnd, _):
        e = exe_of(hwnd)
        if "N.E.K.O" not in e.upper():
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        r = rect_of(hwnd)
        if not r:
            return True
        w, h = r[2] - r[0], r[3] - r[1]
        if w < 150 or h < 150:
            return True
        out.append({
            "hwnd": hwnd,
            "title": _text(user32.GetWindowTextW, hwnd),
            "class": _text(user32.GetClassNameW, hwnd, 256),
            "rect": r,
            "area": w * h,
        })
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def pick(cands):
    term = [c for c in cands if "terminal" in c["title"].lower()]
    if term:
        return max(term, key=lambda c: c["area"])
    return max(cands, key=lambda c: c["area"]) if cands else None


def move(hwnd, rect):
    user32.SetWindowPos(
        hwnd, 0, rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1],
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--move", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--rect", default="648,310,1138,1040")
    ap.add_argument("--hold", type=float, default=5.0)
    args = ap.parse_args()

    cands = find_candidates()
    print("N.E.K.O 可见窗口：")
    for c in cands:
        print(f'  hwnd={c["hwnd"]} {c["class"]:<22} {c["title"][:30]:<32} rect={c["rect"]} area={c["area"]}')

    target = pick(cands)
    if not target:
        print("没有找到可搬的窗口，客户端可能没开。")
        return 1

    print(f'\n选中：hwnd={target["hwnd"]} title={target["title"]!r} rect={target["rect"]}')
    if args.dry or not args.move:
        print("dry-run，未移动。加 --move 才会真的搬。")
        return 0

    tgt = [int(x) for x in args.rect.split(",")]
    orig = list(target["rect"])
    print(f"移动 -> {tgt}")
    move(target["hwnd"], tgt)
    time.sleep(0.5)
    after = rect_of(target["hwnd"])
    print("移动后立即：", after)

    time.sleep(args.hold)
    later = rect_of(target["hwnd"])
    print("等待后：", later, "（若与上面不同，说明客户端自己改回去了）")

    print("还原 ->", orig)
    move(target["hwnd"], orig)
    time.sleep(0.3)
    print("还原后：", rect_of(target["hwnd"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
