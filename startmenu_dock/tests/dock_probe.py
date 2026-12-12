"""M2 探测脚本：只读地打印当前开始菜单与客户端窗口，验证 winapi 封装是否正确。

不移动、不隐藏、不改任何窗口，只调用只读 API。

用法::

    # 跑在客户端自带的 Python 里（最接近插件真实环境）
    & "H:\\7788\\steamapps\\common\\n.e.k.o\\resources\\bin\\projectneko_server.exe" -c "..."

    # 或者开发机的普通 python（通常也可以，仅 ctypes）
    python startmenu_dock/tests/dock_probe.py
    python startmenu_dock/tests/dock_probe.py --watch 60   # 连续观察 60 秒，打印变化

输出内容：
1. DPI 感知是否设置成功、当前屏幕/工作区；
2. 当前前台窗口（开始菜单打开时会显示 StartMenuExperienceHost.exe）；
3. 所有 N.E.K.O 相关窗口，以及 find_client_window 最终选中哪一个；
4. 若选中了面板，打印按当前默认配置算出的目标矩形。

交付前保留这个脚本是有意的：插件上传前用它再确认一次现场窗口形态，
而 ``winapi.py`` 里不塞 ``if __name__ == "__main__"``。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_DOCK_DIR = os.path.join(os.path.dirname(_HERE), "dock")


def _load(name: str, filename: str):
    """按文件路径加载 dock/ 下的模块，避免触发 startmenu_dock/__init__.py 的 SDK 导入。"""
    spec = importlib.util.spec_from_file_location(name, os.path.join(_DOCK_DIR, filename))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with open(os.path.join(_DOCK_DIR, filename), "rb") as fh:
        exec(compile(fh.read().decode("utf-8"), filename, "exec"), module.__dict__)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description="只读探测开始菜单与客户端窗口")
    parser.add_argument("--watch", type=float, default=0.0, help="连续观察秒数，变化时才打印")
    parser.add_argument("--interval", type=float, default=0.2, help="轮询间隔秒")
    args = parser.parse_args()

    win32 = _load("smd_winapi", "winapi.py")
    geometry = _load("smd_geometry", "geometry.py")

    print("=" * 70)
    print("DPI 感知设置:", win32.enable_dpi_awareness())
    fg = win32.foreground_window()
    print("前台窗口:", win32.inspect(fg))
    work = win32.monitor_work_area(fg)
    bounds = win32.monitor_bounds(fg)
    print("工作区:", work, "显示器:", bounds, "主屏:", win32.is_primary_monitor(fg))
    if fg:
        print("缩放:", win32.dpi_scale(fg))

    settings = dict(geometry.DEFAULT_SETTINGS_SNAPSHOT)
    print()
    print("-" * 70)
    print("N.E.K.O 相关窗口（含隐藏）:")
    clients = win32.list_client_windows("N.E.K.O")
    for info in sorted(clients, key=lambda item: item.area, reverse=True):
        print(
            f"  hwnd={info.hwnd:<10} exe={info.exe:<14} "
            f"{info.width}x{info.height} visible={info.visible} "
            f"tool={win32.has_ex_style(info.hwnd, win32.WS_EX_TOOLWINDOW)} "
            f"title={info.title[:40]!r}"
        )
    picked = win32.find_client_window("N.E.K.O")
    print(f"选中 hwnd={picked}  （候选数={win32.count_client_windows('N.E.K.O')}）")

    if picked:
        info = win32.inspect(picked)
        print("选中窗口:", info.to_dict() if info else None)
        work = win32.monitor_work_area(picked)
        monitor = win32.monitor_bounds(picked)
        menu = geometry.resolve_menu_rect(monitor, settings)
        screen = geometry.ScreenContext(monitor=monitor, work_area=work, start_menu=menu)
        if info and info.rect:
            local = dict(settings)
            local["client_height"] = info.height
            target = geometry.compute_target_rect(
                screen, (info.width, info.height), local
            )
            print("按默认配置的目标矩形:", target, "->", geometry.rect_to_dict(target))

    if args.watch <= 0:
        return 0

    print()
    print("-" * 70)
    print(f"观察 {args.watch:.0f} 秒（只打印变化）...")
    last = None
    deadline = time.time() + args.watch
    while time.time() < deadline:
        fg = win32.foreground_window()
        snapshot = (
            fg,
            win32.process_image_name(fg),
            win32.window_text(fg),
            win32.get_rect(fg),
            win32.is_visible(fg),
            win32.find_client_window("N.E.K.O"),
        )
        if snapshot != last:
            print(f"  fg={fg} exe={snapshot[1]!r} title={snapshot[2]!r} rect={snapshot[3]} "
                  f"visible={snapshot[4]} client={snapshot[5]}")
            last = snapshot
        time.sleep(args.interval)
    print("观察结束。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
