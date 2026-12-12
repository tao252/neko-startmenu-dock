"""DockService 状态机测试（不需要真实的开始菜单 / 客户端）。

做法：把 ``dock/winapi.py`` 里的探测函数替换成脚本化的假值，
然后逐个验证施工单第 9 节里能离线验证的行为：

- 场景 A：菜单打开 -> 把面板贴到菜单右缘右侧（左 648 / 顶 310 / 底 1040）；
- 场景 B：菜单关闭 + 前台是客户端 -> 保留原位，状态 interact；
- 菜单关闭 + 前台是别的东西 -> 隐藏，last_action=hidden_menu_closed；
- 客户端没开 -> 只更新状态，不做任何窗口操作，last_action=client_missing；
- 全屏前台 -> 暂停；
- hidden 模式 -> 隐藏；
- 用户拖动时让路（不调用 SetWindowPos）；
- enable_detach 打开时，拖回贴边附近 + 松手 -> 自动合回 docked；
- 非法参数不抛异常。

运行：

    python startmenu_dock/tests/test_service.py
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_DOCK_DIR = os.path.join(os.path.dirname(_HERE), "dock")


def _load(name: str, filename: str):
    """按路径加载 dock/ 里的模块（绕开 startmenu_dock/__init__.py 的 SDK 导入）。

    用包内全名 ``smd_dock_pkg.<name>``，这样模块里的 ``from . import winapi``
    之类的相对导入才能正确解析到同一个已加载的实例。
    """
    module_name = f"smd_dock_pkg.{name}"
    spec = importlib.util.spec_from_file_location(module_name, os.path.join(_DOCK_DIR, filename))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    with open(os.path.join(_DOCK_DIR, filename), "rb") as fh:
        exec(compile(fh.read().decode("utf-8"), filename, "exec"), module.__dict__)
    return module


_dock_pkg = type(sys)("smd_dock_pkg")
_dock_pkg.__path__ = [_DOCK_DIR]
sys.modules["smd_dock_pkg"] = _dock_pkg

winapi = _load("winapi", "winapi.py")
geometry = _load("geometry", "geometry.py")
startmenu = _load("startmenu", "startmenu.py")
service = _load("service", "service.py")

CLIENT_HWND = 0x1234
MENU_HWND = 0x5678
MONITOR = (0, 0, 1920, 1080)
WORK = (0, 0, 1920, 1040)


class FakeWin32:
    """可编程的假 Win32：只实现 service 用到的那几个函数。"""

    def __init__(self) -> None:
        self.client_rect = (1129, 73, 1619, 993)   # 实测初始位置 490×920
        self.client_visible = True
        self.client_minimized = False
        self.client_exists = True
        self.menu_open = False
        self.foreground = 0
        self.foreground_exe = ""
        self.fullscreen = False
        self.client_count = 1
        self.moves: list[tuple[int, tuple[int, int, int, int], bool]] = []
        self.hides: list[int] = []
        self.shows: list[int] = []

    # --- 供 service 调用的接口 ---
    def enable_dpi_awareness(self) -> bool:
        return True

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd) and (hwnd != CLIENT_HWND or self.client_exists)

    def get_rect(self, hwnd: int):
        if hwnd == CLIENT_HWND and self.client_exists:
            return self.client_rect
        if hwnd == MENU_HWND:
            return (0, 0, 1920, 1040)
        return None

    def is_visible(self, hwnd: int) -> bool:
        return hwnd == CLIENT_HWND and self.client_visible and self.client_exists

    def is_minimized(self, hwnd: int) -> bool:
        return hwnd == CLIENT_HWND and self.client_minimized

    def set_rect(self, hwnd: int, rect, show: bool = False, no_zorder: bool = True) -> bool:
        self.moves.append((hwnd, rect, show))
        if hwnd == CLIENT_HWND:
            self.client_rect = rect
            if show:
                self.client_visible = True
        return True

    def show_no_activate(self, hwnd: int) -> None:
        self.shows.append(hwnd)
        if hwnd == CLIENT_HWND:
            self.client_visible = True
            self.client_minimized = False

    def hide(self, hwnd: int) -> None:
        self.hides.append(hwnd)
        if hwnd == CLIENT_HWND:
            self.client_visible = False

    def foreground_window(self) -> int:
        return self.foreground

    def process_image_name(self, hwnd: int) -> str:
        if hwnd == CLIENT_HWND:
            return "N.E.K.O.exe"
        if hwnd == MENU_HWND:
            return "StartMenuExperienceHost.exe"
        return self.foreground_exe

    def window_text(self, hwnd: int) -> str:
        return "启动" if hwnd == MENU_HWND else ""

    def monitor_bounds(self, hwnd: int):
        return MONITOR

    def monitor_work_area(self, hwnd: int):
        return WORK

    def is_primary_monitor(self, hwnd: int) -> bool:
        return True

    def find_client_window(self, match: str = "N.E.K.O", target_process: str = "",
                           target_title: str = "") -> int:
        # v0.2.0：service 会带壳窗口的两个关键字参数调用；这里按旧口径忽略它们，
        # 只有 shell 关闭时才会走到这条路。
        return CLIENT_HWND if self.client_exists else 0

    def count_client_windows(self, match: str = "N.E.K.O") -> int:
        return self.client_count if self.client_exists else 0

    def is_fullscreen_window(self, hwnd: int) -> bool:
        return self.fullscreen


BASE_SETTINGS = {
    "enabled": True,
    "mode": "docked",
    "client_match": "N.E.K.O",
    "gap_px": 0,
    # v1.5：菜单真实宽度 648、磁贴占满，面板左缘贴菜单右缘 648。
    "menu_width_px": 648,
    "menu_height_px": 730,
    "menu_top_px": 310,
    "tiles_right_px": 648,
    "enable_detach": False,
    "align": "top",
    "height_mode": "match",
    "fixed_height": 720,
    "poll_ms": 120,
    "detach_threshold_px": 24,
    "hide_with_menu": True,
    "restore_on_shutdown": True,
    "debug_log": False,
}


class ServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeWin32()
        self._saved = {}
        for name in (
            "enable_dpi_awareness",
            "is_window",
            "get_rect",
            "is_visible",
            "is_minimized",
            "set_rect",
            "show_no_activate",
            "hide",
            "foreground_window",
            "process_image_name",
            "window_text",
            "monitor_bounds",
            "monitor_work_area",
            "is_primary_monitor",
            "find_client_window",
            "count_client_windows",
            "is_fullscreen_window",
        ):
            self._saved[name] = getattr(service.win32, name)
            setattr(service.win32, name, getattr(self.fake, name))

        self.states: list[dict] = []
        self.svc = service.DockService(
            settings=dict(BASE_SETTINGS),
            on_state=lambda state: self.states.append(state.to_dict()),
            logger=logging.getLogger("smd.test"),
        )
        # 手工初始化，不启线程：直接调 _tick()
        self.svc._state.running = True
        self.svc._acquire_client(force=True)
        self.svc._remember_original_rect()

    def tearDown(self) -> None:
        for name, original in self._saved.items():
            setattr(service.win32, name, original)

    # -- 工具 -----------------------------------------------------------
    def tick(self, times: int = 1) -> dict:
        for _ in range(times):
            self.svc._tick()
        return self.svc.snapshot()

    def open_menu(self, foreground_is_client: bool = False) -> None:
        self.fake.menu_open = True
        self.fake.foreground = CLIENT_HWND if foreground_is_client else MENU_HWND
        self.fake.foreground_exe = "N.E.K.O.exe" if foreground_is_client else "StartMenuExperienceHost.exe"
        # find_start_menu 走的是 startmenu 模块，直接替换它的返回值
        service.find_start_menu = lambda settings=None: startmenu.StartMenuInfo(
            hwnd=MENU_HWND, rect=(0, 310, 648, 1040), visible=True
        )
        service.is_open = lambda info: info is not None and info.visible

    def close_menu(self, foreground: str) -> None:
        service.find_start_menu = lambda settings=None: None
        service.is_open = lambda info: False
        if foreground == "client":
            self.fake.foreground = CLIENT_HWND
            self.fake.foreground_exe = "N.E.K.O.exe"
        elif foreground == "desktop":
            self.fake.foreground = 999
            self.fake.foreground_exe = "explorer.exe"
        else:
            self.fake.foreground = 999
            self.fake.foreground_exe = foreground


class ScenarioATest(ServiceTestCase):
    def test_menu_open_docks_to_right_of_tiles(self):
        self.open_menu()
        snap = self.tick(times=3)   # 去抖需要连续两轮
        self.assertTrue(snap["start_menu_found"])
        self.assertTrue(snap["start_menu_visible"])
        self.assertTrue(snap["client_found"])
        self.assertEqual(snap["phase"], "docked")
        self.assertTrue(self.fake.moves, "应当至少移动一次窗口")
        hwnd, rect, show = self.fake.moves[-1]
        self.assertEqual(hwnd, CLIENT_HWND)
        self.assertTrue(show)
        left, top, right, bottom = rect
        self.assertEqual(left, 648)
        self.assertEqual(top, 310)
        # 客户端当前宽 490（见 FakeWin32.client_rect）：面板贴在菜单右缘外侧，宽度原样保留。
        self.assertEqual(right, 648 + 490)
        self.assertEqual(bottom, 1040)

    def test_no_move_when_already_docked(self):
        self.open_menu()
        self.tick(times=3)
        moves_after_first = len(self.fake.moves)
        self.tick(times=5)
        self.assertEqual(len(self.fake.moves), moves_after_first, "已在目标位时不应再调用 SetWindowPos")


class ScenarioBTest(ServiceTestCase):
    def test_click_panel_keeps_it_in_place(self):
        """菜单开着时点面板：菜单收起，前台变客户端 -> 面板留在原位，状态 interact。"""
        self.open_menu()
        self.tick(times=3)
        self.assertFalse(self.fake.hides)

        self.close_menu("client")
        snap = self.tick(times=3)
        self.assertEqual(snap["phase"], "interact")
        self.assertTrue(self.fake.client_visible, "点在面板上时不能把面板藏起来")
        self.assertFalse(self.fake.hides)

    def test_menu_closed_with_other_foreground_hides(self):
        self.open_menu()
        self.tick(times=3)
        self.close_menu("desktop")
        snap = self.tick(times=3)
        self.assertEqual(snap["last_action"], service.ACTION_HIDDEN_MENU_CLOSED)
        self.assertEqual(snap["phase"], "hidden")
        self.assertTrue(self.fake.hides)

    def test_hide_with_menu_disabled_keeps_panel(self):
        self.svc.apply_settings({"hide_with_menu": False})
        self.open_menu()
        self.tick(times=3)
        self.close_menu("desktop")
        self.tick(times=3)
        self.assertTrue(self.fake.client_visible)
        self.assertFalse(self.fake.hides)


class ClientMissingTest(ServiceTestCase):
    def test_no_client_only_updates_state(self):
        self.fake.client_exists = False
        snap = self.tick(times=3)
        self.assertFalse(snap["client_found"])
        self.assertEqual(snap["last_action"], service.ACTION_CLIENT_MISSING)
        self.assertEqual(self.fake.moves, [])
        self.assertEqual(self.fake.hides, [])

    def test_client_restart_is_rediscovered(self):
        """客户端重启：HWND 失效后要能重新找到窗口（施工单场景 E）。"""
        self.open_menu()
        self.tick(times=3)
        self.fake.client_exists = False
        self.tick()
        self.assertFalse(self.svc.snapshot()["client_found"])
        self.fake.client_exists = True
        # 绕过 300ms 扫描节流
        self.svc._last_scan_at = 0.0
        snap = self.tick()
        self.assertTrue(snap["client_found"])


class FullscreenTest(ServiceTestCase):
    def test_fullscreen_pauses_everything(self):
        self.open_menu()
        self.fake.fullscreen = True
        self.fake.foreground = 777
        self.fake.foreground_exe = "game.exe"
        snap = self.tick(times=3)
        self.assertEqual(snap["last_action"], service.ACTION_FULLSCREEN_PAUSE)
        self.assertEqual(snap["phase"], "paused")
        self.assertEqual(self.fake.moves, [])
        self.assertEqual(self.fake.hides, [])


class HiddenModeTest(ServiceTestCase):
    def test_hidden_mode_hides_panel(self):
        self.open_menu()
        self.tick(times=3)
        self.svc.set_mode("hidden")
        self.assertTrue(self.fake.hides, "hidden 模式应当把面板藏起来")
        snap = self.svc.snapshot()
        self.assertEqual(snap["mode"], "hidden")
        self.assertEqual(snap["phase"], "hidden")


class DragTest(ServiceTestCase):
    def test_user_drag_is_not_fought(self):
        """用户正在拖：这一轮绝不 SetWindowPos。"""
        self.open_menu()
        self.tick(times=3)
        base_moves = len(self.fake.moves)

        # 用户把面板拖到别处，并且它在最前面
        self.fake.client_rect = (900, 200, 1400, 1120)
        self.fake.foreground = CLIENT_HWND
        self.fake.foreground_exe = "N.E.K.O.exe"
        self.svc._prev_rect = (1129, 73, 1619, 993)
        self.tick()
        self.assertEqual(len(self.fake.moves), base_moves, "用户拖动时插件不应抢窗口")

    def test_snap_back_when_detach_enabled(self):
        self.svc.apply_settings({"enable_detach": True})
        self.svc.set_mode("detached")
        self.open_menu()
        self.tick(times=3)

        # 拖到贴边附近（差 2px）并松手
        self.fake.client_rect = (642, 312, 1132, 1042)
        self.fake.foreground = CLIENT_HWND
        self.fake.foreground_exe = "N.E.K.O.exe"
        snap = self.tick(times=4)
        self.assertEqual(snap["mode"], "docked")
        self.assertEqual(snap["last_action"], service.ACTION_SNAPPED_BACK)

    def test_detached_far_away_is_left_alone(self):
        self.svc.apply_settings({"enable_detach": True})
        self.svc.set_mode("detached")
        self.open_menu()
        self.tick(times=3)

        self.fake.client_rect = (200, 200, 700, 900)
        self.fake.foreground = 999
        self.fake.foreground_exe = "explorer.exe"
        # 先让矩形稳定
        self.tick(times=4)
        snap = self.svc.snapshot()
        self.assertEqual(snap["mode"], "detached")
        self.assertEqual(self.fake.client_rect, (200, 200, 700, 900))


class RobustnessTest(ServiceTestCase):
    def test_invalid_mode_raises_value_error(self):
        with self.assertRaises(ValueError):
            self.svc.set_mode("bogus")

    def test_close_from_plugin_restores_position(self):
        self.open_menu()
        self.tick(times=3)
        self.assertNotEqual(self.fake.client_rect, (1129, 73, 1619, 993))
        self.svc._restore_original()
        self.assertEqual(self.fake.client_rect, (1129, 73, 1619, 993))


if __name__ == "__main__":
    unittest.main(verbosity=2)
