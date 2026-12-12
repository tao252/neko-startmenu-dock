"""v0.2.0 shell 层自动化测试：不启动浏览器、不碰真窗口。

跑法（仓库根）::

    python startmenu_dock/tests/test_shell.py -v
    python startmenu_dock/tests/run_all.py

覆盖施工单 §2.6 的纯逻辑项，另外用假启动器 + 假 winapi 把 DockService 的壳分支
走一遍（不建窗口、不起进程）：

1. build_args 含 --app=、独立 --user-data-dir、--load-extension；
2. 端口从假 port_config.json 读取正确，读不到回落 48911；
3. 浏览器探测按 注册表 > ProgramFiles(x86) > ProgramFiles 的优先级；
4. 回退判定：重启次数达到上限 -> mode == "fallback_official"；
5. 壳存在时把壳当目标，不接管官方对话窗；官方对话窗被 hide()。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))            # 仓库根
_DOCK_DIR = os.path.join(os.path.dirname(_HERE), "dock")
_SHELL_DIR = os.path.join(_ROOT, "shell")


def _load_pkg_module(package: str, package_dir: str, name: str, filename: str):
    """按路径加载模块（绕开 startmenu_dock/__init__.py 的 SDK 导入）。"""
    module_name = f"{package}.{name}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, os.path.join(package_dir, filename))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    with open(os.path.join(package_dir, filename), "rb") as fh:
        exec(compile(fh.read().decode("utf-8"), filename, "exec"), module.__dict__)
    return module


for pkg, path in (("smd_dock_pkg", _DOCK_DIR), ("smd_shell_pkg", _SHELL_DIR)):
    if pkg not in sys.modules:
        holder = type(sys)(pkg)
        holder.__path__ = [path]
        sys.modules[pkg] = holder

winapi = _load_pkg_module("smd_dock_pkg", _DOCK_DIR, "winapi", "winapi.py")
geometry = _load_pkg_module("smd_dock_pkg", _DOCK_DIR, "geometry", "geometry.py")
startmenu = _load_pkg_module("smd_dock_pkg", _DOCK_DIR, "startmenu", "startmenu.py")
service = _load_pkg_module("smd_dock_pkg", _DOCK_DIR, "service", "service.py")
launcher = _load_pkg_module("smd_shell_pkg", _SHELL_DIR, "launcher", "launcher.py")

MENU_HWND = 0x5678
SHELL_HWND = 0x2200
OFFICIAL_HWND = 0x3300
MONITOR = (0, 0, 1920, 1080)
WORK = (0, 0, 1920, 1040)


class FakeLauncher:
    """EdgeLauncher 的同接口替身：记录调用，按脚本返回结果。"""

    def __init__(self, *, alive=False, hwnd=0, start_ok=True, page="chat", port=48911):
        self.alive = alive
        self.hwnd = hwnd
        self.start_ok = start_ok
        self.stopped = 0
        self.starts = 0
        self.page = "/" + page.lstrip("/")
        self.port = port

    def resolve_port(self) -> int:
        return self.port

    def start(self) -> bool:
        self.starts += 1
        self.alive = self.start_ok
        return self.start_ok

    def refresh_window(self) -> int:
        return self.hwnd if self.alive else 0

    def wait_window(self, timeout: float = 8.0) -> int:
        return self.refresh_window()

    def is_alive(self) -> bool:
        return self.alive

    def stop(self) -> None:
        self.stopped += 1
        self.alive = False

    def describe(self):
        return {"browser": "msedge.exe", "url": "http://127.0.0.1:48911/chat",
                "pid": 4321 if self.alive else 0, "hwnd": self.hwnd, "alive": self.alive}


class FakeWin32:
    """只实现 service 壳分支会用到的函数。"""

    def __init__(self) -> None:
        self.client_rect = (1129, 73, 1619, 993)
        self.shell_rect = (100, 100, 748, 830)
        self.client_visible = True
        self.client_minimized = False
        self.client_exists = True
        self.foreground = 0
        self.foreground_exe = ""
        self.fullscreen = False
        self.client_count = 1
        self.moves = []
        self.hides = []
        self.shows = []
        self.official_hwnd = OFFICIAL_HWND

    def enable_dpi_awareness(self):
        return True

    def is_window(self, hwnd):
        return bool(hwnd)

    def get_rect(self, hwnd):
        if hwnd == SHELL_HWND:
            return self.shell_rect
        if hwnd == OFFICIAL_HWND:
            return self.client_rect
        return None

    def is_visible(self, hwnd):
        if hwnd == SHELL_HWND:
            return True
        if hwnd == OFFICIAL_HWND:
            return self.client_visible and self.client_exists
        return False

    def is_window_visible(self, hwnd):
        return self.is_visible(hwnd)

    def is_minimized(self, hwnd):
        return False

    def set_rect(self, hwnd, rect, show=False, no_zorder=True):
        self.moves.append((hwnd, rect, show))
        if hwnd == SHELL_HWND:
            self.shell_rect = rect
        else:
            self.client_rect = rect
        return True

    def show_no_activate(self, hwnd):
        self.shows.append(hwnd)
        if hwnd == OFFICIAL_HWND:
            self.client_visible = True

    def hide(self, hwnd):
        self.hides.append(hwnd)
        if hwnd == OFFICIAL_HWND:
            self.client_visible = False

    def foreground_window(self):
        return self.foreground

    def process_image_name(self, hwnd):
        if hwnd == MENU_HWND:
            return "StartMenuExperienceHost.exe"
        if hwnd == SHELL_HWND:
            return "msedge.exe"
        return self.foreground_exe or "explorer.exe"

    def window_text(self, hwnd):
        return "启动" if hwnd == MENU_HWND else ""

    def monitor_bounds(self, hwnd):
        return MONITOR

    def monitor_work_area(self, hwnd):
        return WORK

    def is_primary_monitor(self, hwnd):
        return True

    def find_client_window(self, match="N.E.K.O", target_process="", target_title=""):
        return self.official_hwnd if self.client_exists else 0

    def count_client_windows(self, match="N.E.K.O"):
        return self.client_count if self.client_exists else 0

    def is_fullscreen_window(self, hwnd):
        return self.fullscreen


BASE_SETTINGS = {
    "enabled": True,
    "mode": "docked",
    "client_match": "N.E.K.O",
    "gap_px": 0,
    "menu_width_px": 648,
    "menu_height_px": 730,
    "menu_top_px": 310,
    "tiles_right_px": 648,
    "enable_detach": False,
    "align": "top",
    "height_mode": "fill",
    "fixed_height": 720,
    "poll_ms": 120,
    "detach_threshold_px": 24,
    "hide_with_menu": True,
    "restore_on_shutdown": True,
    "debug_log": False,
    "shell": {
        "enabled": True,
        "browser": "auto",
        "page": "/chat",
        "profile_dir": "",
        "skin_dir": "",
        "window_size": [648, 730],
        "restart_max": 3,
        "hide_official_chat": True,
    },
}


class LauncherPureTest(unittest.TestCase):
    def test_build_args_contains_required_flags(self):
        args = launcher.build_args(
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "http://127.0.0.1:48911/chat",
            r"C:\Users\pc\AppData\Local\NekoDockShell\profile",
            r"C:\Users\pc\AppData\Local\NekoDockShell\skin",
            (648, 730),
        )
        self.assertIn("--app=http://127.0.0.1:48911/chat", args)
        self.assertIn("--user-data-dir=C:\\Users\\pc\\AppData\\Local\\NekoDockShell\\profile", args)
        self.assertIn("--load-extension=C:\\Users\\pc\\AppData\\Local\\NekoDockShell\\skin", args)
        self.assertIn("--window-size=648,730", args)
        self.assertIn("--no-first-run", args)
        self.assertTrue(args[0].endswith("msedge.exe"))

    def test_build_args_skips_non_ascii_skin(self):
        args = launcher.build_args(
            "msedge.exe", "http://127.0.0.1:1/chat", "C:\\profile",
            "G:\\\u4ee3\u7801\u5e93\\skin", (648, 730),
        )
        self.assertFalse(any(a.startswith("--load-extension") for a in args))

    def test_window_size_falls_back(self):
        args = launcher.build_args("msedge.exe", "http://x/", "C:\\p", "", ("bad", 1))
        self.assertIn("--window-size=648,730", args)

    def test_read_port_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "port_config.json")
            for payload, expected in (
                ({"MAIN_SERVER_PORT": 49003}, 49003),
                ({"MAIN": 49000}, 49000),
                ({"MAIN": {"port": 49001}}, 49001),
                ({"main": "49002"}, 49002),
                ({"MAIN": 0}, 48911),
                ({}, 48911),
                ("not a dict", 48911),
            ):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
                self.assertEqual(launcher.read_port(path, 48911), expected, payload)

    def test_read_port_missing_file(self):
        self.assertEqual(launcher.read_port(os.path.join("Z:\\", "nope.json"), 48911), 48911)

    def test_normalize_page(self):
        self.assertEqual(launcher.normalize_page("chat"), "/chat")
        self.assertEqual(launcher.normalize_page("/chat_full"), "/chat_full")
        self.assertEqual(launcher.normalize_page("http://127.0.0.1:1/web_chat_compact"),
                         "/web_chat_compact")
        self.assertEqual(launcher.normalize_page(""), "/chat")

    def test_browser_priority(self):
        def make(path: str) -> None:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"x")

        with tempfile.TemporaryDirectory() as tmp:
            pf86 = os.path.join(tmp, "PF86")
            pf = os.path.join(tmp, "PF")
            reg = os.path.join(tmp, "REG", "msedge.exe")
            edge86 = os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe")
            edgepf = os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe")
            make(reg)
            make(edge86)
            make(edgepf)
            saved_env = {k: os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles")}
            saved_reg = launcher._registry_app_path
            try:
                os.environ["ProgramFiles(x86)"] = pf86
                os.environ["ProgramFiles"] = pf
                launcher._registry_app_path = lambda exe: reg
                self.assertEqual(launcher.detect_browser("msedge"), reg)

                launcher._registry_app_path = lambda exe: ""
                self.assertEqual(launcher.detect_browser("msedge"), edge86)

                os.remove(edge86)
                self.assertEqual(launcher.detect_browser("msedge"), edgepf)

                os.remove(edgepf)
                self.assertEqual(launcher.detect_browser("msedge"), "")
            finally:
                launcher._registry_app_path = saved_reg
                for key, value in saved_env.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_prepare_skin_dir_non_ascii_copies_to_ascii(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "\u4e2d\u6587", "skin")
            os.makedirs(source)
            with open(os.path.join(source, "manifest.json"), "w", encoding="utf-8") as fh:
                fh.write("{}")
            target = os.path.join(tmp, "ascii_skin")
            self.assertEqual(launcher.prepare_skin_dir(source, target), target)
            self.assertTrue(os.path.isfile(os.path.join(target, "manifest.json")))

    def test_prepare_skin_dir_ascii_returns_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "plain_skin")
            os.makedirs(source)
            self.assertEqual(launcher.prepare_skin_dir(source, os.path.join(tmp, "copy")), source)

    def test_prepare_skin_dir_missing_returns_empty(self):
        self.assertEqual(launcher.prepare_skin_dir("Z:\\definitely\\missing", ""), "")

    def test_launcher_accepts_flat_shell_dict(self):
        inst = launcher.EdgeLauncher({"enabled": True, "browser": "msedge", "page": "chat"})
        self.assertEqual(inst.browser_setting, "msedge")
        self.assertEqual(inst.page, "/chat")
        inst2 = launcher.EdgeLauncher({"shell": {"enabled": False}})
        self.assertFalse(inst2.settings.get("enabled", True))


class ShellServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeWin32()
        self._saved = {}
        for name in (
            "enable_dpi_awareness", "is_window", "get_rect", "is_visible",
            "is_window_visible", "is_minimized", "set_rect", "show_no_activate", "hide",
            "foreground_window", "process_image_name", "window_text", "monitor_bounds",
            "monitor_work_area", "is_primary_monitor", "find_client_window",
            "count_client_windows", "is_fullscreen_window",
        ):
            self._saved[name] = getattr(service.win32, name)
            setattr(service.win32, name, getattr(self.fake, name))

        self._saved_startmenu = (service.find_start_menu, service.is_open)
        service.find_start_menu = lambda settings=None: startmenu.StartMenuInfo(
            hwnd=MENU_HWND, rect=(0, 310, 648, 1040), visible=True)
        service.is_open = lambda info: info is not None and info.visible
        self._saved_page = service.DockService._shell_page_available
        service.DockService._shell_page_available = lambda self_, settings: (True, "")

        self.launcher = FakeLauncher(alive=True, hwnd=SHELL_HWND)
        self.states = []
        self.svc = service.DockService(
            settings=dict(BASE_SETTINGS),
            on_state=lambda state: self.states.append(state.to_dict()),
            logger=logging.getLogger("smd.test.shell"),
        )
        self.svc.set_shell_launcher(self.launcher)
        self.svc._state.running = True

    def tearDown(self) -> None:
        for name, original in self._saved.items():
            setattr(service.win32, name, original)
        service.find_start_menu, service.is_open = self._saved_startmenu
        service.DockService._shell_page_available = self._saved_page

    def tick(self, times: int = 1):
        for _ in range(times):
            self.svc._tick()
        return self.svc.snapshot()

    def test_shell_window_becomes_target(self):
        self.fake.foreground = MENU_HWND
        self.fake.foreground_exe = "StartMenuExperienceHost.exe"
        snap = self.tick(3)
        self.assertTrue(snap["shell_active"])
        self.assertEqual(snap["shell_hwnd"], SHELL_HWND)
        self.assertTrue(snap["client_found"])
        move_hwnds = {hwnd for hwnd, _rect, _show in self.fake.moves}
        self.assertEqual(move_hwnds, {SHELL_HWND})
        rect = self.fake.shell_rect
        self.assertEqual(rect[0], 648)
        self.assertEqual(rect[1], 310)
        self.assertEqual(rect[3], 1040)
        self.assertEqual(rect[2] - rect[0], 648)

    def test_official_chat_hidden(self):
        self.fake.foreground = MENU_HWND
        self.fake.foreground_exe = "StartMenuExperienceHost.exe"
        self.tick(2)
        self.assertIn(OFFICIAL_HWND, self.fake.hides)
        self.assertTrue(self.svc.snapshot()["official_hidden"])

    def test_fallback_after_restart_limit(self):
        self.launcher.alive = False
        self.launcher.hwnd = 0
        self.launcher.start_ok = False
        for _ in range(12):
            self.svc._shell_wait_until = 0.0
            self.svc._shell_next_start_at = 0.0
            self.tick(1)
            if self.svc.snapshot()["mode"] == "fallback_official":
                break
        snap = self.svc.snapshot()
        self.assertEqual(snap["mode"], "fallback_official")
        self.assertEqual(snap["last_error"], "shell_unavailable")
        self.assertEqual(self.launcher.starts, 3)

    def test_restart_attempt(self):
        self.launcher.alive = False
        self.launcher.hwnd = 0
        self.launcher.start_ok = True
        self.svc._shell_wait_until = 0.0
        self.svc._shell_next_start_at = 0.0
        self.tick(1)
        self.assertGreaterEqual(self.launcher.starts, 1)
        self.assertNotEqual(self.svc.snapshot()["mode"], "fallback_official")

    def test_stop_restores_official_and_stops_shell(self):
        self.fake.foreground = MENU_HWND
        self.fake.foreground_exe = "StartMenuExperienceHost.exe"
        self.tick(2)
        self.svc.stop(restore=False)
        self.assertEqual(self.launcher.stopped, 1)
        self.assertIn(OFFICIAL_HWND, self.fake.shows)

    def test_shell_disabled_keeps_old_behaviour(self):
        settings = dict(BASE_SETTINGS)
        settings["shell"] = dict(BASE_SETTINGS["shell"], enabled=False)
        svc = service.DockService(settings=settings, logger=logging.getLogger("smd.test.shell2"))
        self.assertFalse(svc._shell_enabled)
        self.assertIsNone(svc._shell)


class ShellRegressionTest(ShellServiceTestCase):
    """2026-12-10 实测踩到的两个坑，补成回归用例。"""

    def test_hide_official_never_hides_shell_window(self):
        """壳窗口不能被"维持隐藏官方对话窗"误藏（假后端让两者是同一个 hwnd）。"""
        self.fake.official_hwnd = SHELL_HWND
        self.fake.foreground = MENU_HWND
        self.fake.foreground_exe = "StartMenuExperienceHost.exe"
        self.tick(4)
        self.assertNotIn(SHELL_HWND, self.fake.hides)
        self.assertFalse(self.svc.snapshot()["official_hidden"])

    def test_first_sight_docks_immediately_without_menu(self):
        """菜单没开（用鼠标点开始菜单时常见）也要先把壳摆到位。"""
        service_startmenu = service.find_start_menu
        try:
            service.find_start_menu = lambda settings=None: None
            service.is_open = lambda info: False
            snap = self.tick(1)
        finally:
            service.find_start_menu = service_startmenu
        rect = self.fake.shell_rect
        self.assertEqual((rect[0], rect[1]), (648, 310), "首个 tick 就该贴到菜单右缘")
        self.assertTrue(snap["shell_active"])

    def test_user_close_waits_for_next_menu(self):
        """用户手动关掉壳后不自动重拉；一直等到菜单真正打开才重拉。

        注意：第一轮贴边会立刻"藏"（hide_with_menu 默认开、前台不是客户端），
        所以这里显式把前台设成开始菜单，让壳保持可见，测的才是"用户关窗口"这条路径。
        """
        service_startmenu = service.find_start_menu
        try:
            self.fake.foreground = MENU_HWND
            self.fake.foreground_exe = "StartMenuExperienceHost.exe"
            self.tick(2)                      # 壳先出现并贴好
            self.launcher.alive = False       # 用户关掉壳
            self.launcher.hwnd = 0
            service.find_start_menu = lambda settings=None: None
            service.is_open = lambda info: False
            self.tick(3)
            snap = self.svc.snapshot()
            self.assertEqual(snap["last_action"], "shell_retry_next_menu")
            self.assertEqual(self.launcher.starts, 0, "用户关掉的壳不应自动重拉")
            # 再等几轮也不能被"等窗口超时"当成失败而重拉
            self.tick(5)
            self.assertEqual(self.launcher.starts, 0, "等待下一次菜单期间不许重拉")
            self.assertEqual(self.svc.snapshot()["last_action"], "shell_retry_next_menu")
        finally:
            service.find_start_menu = service_startmenu


if __name__ == "__main__":
    unittest.main(verbosity=2)
