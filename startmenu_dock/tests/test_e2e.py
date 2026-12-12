"""端到端自检：插件实例 + DockService + 假 Win32，跑一遍完整用户流程。

不启动真实线程、不动真实窗口，验证「按 Win → 贴合 → 点面板 → 保留 → 关菜单 → 隐藏」
这条主链路在真实插件类上也是通的。

    python startmenu_dock/tests/test_e2e.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_DIR = os.path.dirname(_HERE)
_ROOT = os.path.dirname(_PLUGIN_DIR)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# 安装 SDK 桩（startmenu_dock/tests 不是包，按路径加载）
_spec = importlib.util.spec_from_file_location("smd_sdk_stub_e2e", os.path.join(_HERE, "sdk_stub.py"))
_stub = importlib.util.module_from_spec(_spec)
sys.modules["smd_sdk_stub_e2e"] = _stub
_spec.loader.exec_module(_stub)

import startmenu_dock as plugin_pkg  # noqa: E402
from startmenu_dock.dock import service as service_mod  # noqa: E402
from startmenu_dock.dock import startmenu as startmenu_mod  # noqa: E402

CLIENT_HWND = 0x4242
MENU_HWND = 0x7777
MONITOR = (0, 0, 1920, 1080)
WORK = (0, 0, 1920, 1040)


class FakeBackend:
    def __init__(self) -> None:
        self.client_rect = (1129, 73, 1619, 993)
        self.visible = True
        self.menu_open = False
        self.foreground = 0
        self.moves: list[tuple] = []
        self.hides = 0

    # winapi 接口
    def enable_dpi_awareness(self):
        return True

    def is_window(self, hwnd):
        return bool(hwnd)

    def get_rect(self, hwnd):
        if hwnd == CLIENT_HWND:
            return self.client_rect
        if hwnd == MENU_HWND:
            return (0, 0, 1920, 1040)
        return None

    def is_visible(self, hwnd):
        return hwnd == CLIENT_HWND and self.visible

    def is_minimized(self, hwnd):
        return False

    def set_rect(self, hwnd, rect, show=False, no_zorder=True):
        self.moves.append((hwnd, rect, show))
        self.client_rect = rect
        if show:
            self.visible = True
        return True

    def show_no_activate(self, hwnd):
        if hwnd == CLIENT_HWND:
            self.visible = True

    def hide(self, hwnd):
        self.hides += 1
        if hwnd == CLIENT_HWND:
            self.visible = False

    def foreground_window(self):
        return self.foreground

    def process_image_name(self, hwnd):
        if hwnd == CLIENT_HWND:
            return "N.E.K.O.exe"
        if hwnd == MENU_HWND:
            return "StartMenuExperienceHost.exe"
        return "explorer.exe"

    def window_text(self, hwnd):
        return "启动" if hwnd == MENU_HWND else ""

    def monitor_bounds(self, hwnd):
        return MONITOR

    def monitor_work_area(self, hwnd):
        return WORK

    def is_primary_monitor(self, hwnd):
        return True

    def find_client_window(self, match="N.E.K.O"):
        return CLIENT_HWND

    def count_client_windows(self, match="N.E.K.O"):
        return 1

    def is_fullscreen_window(self, hwnd):
        return False


WINDOW_API = [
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
]


class FakeConfig:
    def __init__(self) -> None:
        self.updated: list[dict] = []

    async def dump(self, **_kwargs):
        return {}

    async def update(self, payload, **_kwargs):
        self.updated.append(payload)
        return True


class FakeUi:
    @staticmethod
    def t(key, default=None, **_kwargs):
        return default if default is not None else key


class PluginFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.saved = {}
        for name in WINDOW_API:
            self.saved[("winapi", name)] = getattr(service_mod.win32, name)
            setattr(service_mod.win32, name, getattr(self.backend, name))
        self.saved[("startmenu", "find_start_menu")] = startmenu_mod.find_start_menu
        self.saved[("service", "find_start_menu")] = service_mod.find_start_menu
        self.saved[("service", "is_open")] = service_mod.is_open

        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

        self.plugin = plugin_pkg.StartMenuDockPlugin(None)
        self.plugin.i18n = FakeUi()
        self.plugin.config = FakeConfig()
        self.plugin._settings = dict(plugin_pkg.DEFAULT_SETTINGS)

    def tearDown(self) -> None:
        for (module_name, attr), original in self.saved.items():
            module = service_mod if module_name in ("winapi", "service") else startmenu_mod
            setattr(module, attr, original)
        self.loop.close()

    # -- 工具 -----------------------------------------------------------
    def open_menu(self, foreground_is_client: bool = False) -> None:
        self.backend.menu_open = True
        self.backend.foreground = CLIENT_HWND if foreground_is_client else MENU_HWND
        # service 里是 `from .startmenu import find_start_menu`，必须替换 service 模块上的名字
        info = startmenu_mod.StartMenuInfo(
            hwnd=MENU_HWND, rect=(0, 310, 648, 1040), visible=True
        )
        service_mod.find_start_menu = lambda settings=None: info
        service_mod.is_open = lambda value: value is not None and value.visible

    def close_menu(self, foreground: str) -> None:
        service_mod.find_start_menu = lambda settings=None: None
        service_mod.is_open = lambda value: False
        if foreground == "client":
            self.backend.foreground = CLIENT_HWND
        else:
            self.backend.foreground = 999

    def ticks(self, times: int) -> dict:
        for _ in range(times):
            self.plugin._service._tick()
        return self.plugin._snapshot()

    # -- 流程 -----------------------------------------------------------
    def test_full_flow(self):
        snap = self.loop.run_until_complete(self.plugin.startup())
        self.assertIsInstance(snap, _stub.Ok)
        self.loop.run_until_complete(self._wait_for_boot())
        self.assertIsNotNone(self.plugin._service, "startup 后服务应当已启动")

        # 1) 按 Win：贴合到磁贴右侧
        self.open_menu()
        snap = self.ticks(3)
        self.assertEqual(snap["phase"], "docked")
        self.assertEqual(self.backend.client_rect, (648, 310, 1138, 1040))
        self.assertEqual(snap["target_rect"]["left"], 648)

        # 2) 点面板：菜单收起，但面板留着
        self.close_menu("client")
        snap = self.ticks(3)
        self.assertEqual(snap["phase"], "interact")
        self.assertTrue(self.backend.visible)

        # 3) 再按 Win：面板重新贴合
        self.open_menu()
        self.ticks(3)
        self.assertEqual(self.plugin._snapshot()["phase"], "docked")

        # 4) 关菜单、前台是桌面：隐藏
        before_hides = self.backend.hides
        self.close_menu("desktop")
        snap = self.ticks(3)
        self.assertEqual(snap["last_action"], "hidden_menu_closed")
        self.assertGreater(self.backend.hides, before_hides)
        self.assertFalse(self.backend.visible)

        # 5) 用入口把模式切成 hidden 再切回 docked
        result = self.loop.run_until_complete(self.plugin.dock_set_mode(mode="hidden"))
        self.assertIsInstance(result, _stub.Ok)
        result = self.loop.run_until_complete(self.plugin.dock_set_mode(mode="docked"))
        self.assertIsInstance(result, _stub.Ok)

        # 6) 面板上下文可读
        context = self.loop.run_until_complete(self.plugin.get_dock_ui_context())
        self.assertIn("settings", context)
        self.assertEqual(context["settings"]["menu_width_px"], 648)

        # 7) 关插件：还原到接管前的位置
        result = self.loop.run_until_complete(self.plugin.shutdown())
        self.assertIsInstance(result, _stub.Ok)
        self.assertEqual(self.backend.client_rect, (1129, 73, 1619, 993))
        self.assertIsNone(self.plugin._service)

    def test_save_settings_applies_live(self):
        self.loop.run_until_complete(self.plugin.startup())
        self.loop.run_until_complete(self._wait_for_boot())
        result = self.loop.run_until_complete(
            self.plugin.dock_save_settings(gap_px=20, align="bottom")
        )
        self.assertIsInstance(result, _stub.Ok)
        self.assertTrue(self.plugin.config.updated)
        # 热更新后，服务里的设置也跟着变
        self.assertEqual(self.plugin._service._settings["gap_px"], 20)
        self.assertEqual(self.plugin._service._settings["align"], "bottom")

        self.open_menu()
        self.ticks(3)
        self.assertEqual(self.backend.client_rect[0], 668)   # 648 + 20
        self.assertEqual(self.backend.client_rect[3], 1040)  # bottom 对齐
        self.loop.run_until_complete(self.plugin.shutdown())

    def _wait_for_boot(self) -> object:
        async def _wait() -> None:
            thread = self.plugin._boot_thread
            if thread is not None:
                await asyncio.to_thread(thread.join, 3.0)
            for _ in range(200):
                if self.plugin._service is not None or self.plugin._child_alive():
                    return
                await asyncio.sleep(0.01)
            raise AssertionError("后台停靠服务未及时启动")

        return _wait()


if __name__ == "__main__":
    unittest.main(verbosity=2)
