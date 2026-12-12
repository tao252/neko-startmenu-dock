"""在**客户端自带 Python** 里验证本插件能否正常加载与运行（只读探测）。

⚠ 重要：不要用 ``projectneko_server.exe`` 去跑这个文件！
那是一个**服务端启动器**，用 ``-c`` / 传脚本路径都会把整套客户端服务拉起来
（会占用 48911/48912/48915/48916 端口并写日志），不是 Python 解释器。

客户端自带的解释器是 ``resources/bin/python311.dll``，没有独立的 python.exe。
所以本脚本只能在**开发机自己的 Python**（同样只依赖 ctypes + 标准库）里跑，
它验证的东西与客户端内一致：模块能否 import、ctypes 原型是否正确、
能否枚举到窗口、能否算出目标矩形。

用法（仓库根目录）::

    python startmenu_dock/tests/run_in_client_python.py
"""

from __future__ import annotations

import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_DOCK = os.path.join(os.path.dirname(_HERE), "dock")


def load_pkg():
    pkg = type(sys)("smd_probe_pkg")
    pkg.__path__ = [_DOCK]
    sys.modules["smd_probe_pkg"] = pkg
    mods = {}
    for name in ("winapi", "geometry", "startmenu", "service"):
        full = f"smd_probe_pkg.{name}"
        spec = importlib.util.spec_from_file_location(full, os.path.join(_DOCK, name + ".py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[full] = module
        with open(os.path.join(_DOCK, name + ".py"), "rb") as fh:
            exec(compile(fh.read().decode("utf-8"), name + ".py", "exec"), module.__dict__)
        mods[name] = module
    return mods


def main() -> int:
    print("python:", sys.version.replace("\n", " "))
    print("platform:", sys.platform, "bits:", 64 if sys.maxsize > 2**32 else 32)

    mods = load_pkg()
    win32 = mods["winapi"]
    geometry = mods["geometry"]

    print("enable_dpi_awareness:", win32.enable_dpi_awareness())
    fg = win32.foreground_window()
    info = win32.inspect(fg)
    print("foreground:", info.to_dict() if info else None)
    print("work_area:", win32.monitor_work_area(fg), "bounds:", win32.monitor_bounds(fg))
    print("dpi_scale:", win32.dpi_scale(fg))

    clients = win32.list_client_windows("N.E.K.O")
    print(f"client candidates: {len(clients)}")
    for item in clients:
        print("  ", item.to_dict())
    picked = win32.find_client_window("N.E.K.O")
    print("picked hwnd:", picked)

    if picked:
        info = win32.inspect(picked)
        local = dict(geometry.DEFAULT_SETTINGS_SNAPSHOT)
        local["client_height"] = info.height
        monitor = win32.monitor_bounds(picked)
        work = win32.monitor_work_area(picked)
        menu = geometry.resolve_menu_rect(monitor, local)
        target = geometry.compute_target_rect(
            geometry.ScreenContext(monitor, work, menu), (info.width, info.height), local
        )
        print("menu rect:", menu)
        print("target rect:", target)

    service_mod = mods["service"]
    svc = service_mod.DockService({"mode": "docked"})
    svc._safe_tick()
    print("service tick ok, phase =", svc.snapshot()["phase"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
