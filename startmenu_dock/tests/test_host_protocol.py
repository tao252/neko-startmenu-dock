"""WebView2 宿主 ↔ Python 的 stdio JSON 契约测试（施工单 v2 §4/§13）。

只测协议，不碰真窗口、不真起 NekoDockHost.exe：

1. 下行命令拼装（show/hide/move/theme/select_provider/zoom/reload/quit）逐字段校验；
2. 每行 ≤ 8 KB，超长直接抛 ValueError（不许悄悄发出去）；
3. 上行事件解析：ready / nav_done / permission / crashed / closed，坏行返回 None；
4. HostClient 用假进程跑一遍：ready 事件置 hwnd、崩溃后按次数回退、stop 收尾；
5. service 的宿主分支：注入假宿主后，停靠目标就是宿主窗口，不走 Edge 壳。

跑法：python startmenu_dock/tests/test_host_protocol.py -v
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_DOCK_DIR = os.path.join(os.path.dirname(_HERE), "dock")

for pkg, path in (("smd_dock_pkg", _DOCK_DIR),):
    if pkg not in sys.modules:
        holder = type(sys)(pkg)
        holder.__path__ = [path]
        sys.modules[pkg] = holder


def _load(name: str, filename: str, package: str = "smd_dock_pkg", base_dir: str = ""):
    module_name = f"{package}.{name}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    directory = base_dir or _DOCK_DIR
    spec = importlib.util.spec_from_file_location(module_name, os.path.join(directory, filename))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    with open(os.path.join(directory, filename), "rb") as fh:
        exec(compile(fh.read().decode("utf-8"), filename, "exec"), module.__dict__)
    return module


winapi = _load("winapi", "winapi.py")
geometry = _load("geometry", "geometry.py")
startmenu = _load("startmenu", "startmenu.py")
service = _load("service", "service.py")

_HOST_DIR = os.path.join(_DOCK_DIR, "host")
if "smd_dock_pkg.host" not in sys.modules:
    holder = type(sys)("smd_dock_pkg.host")
    holder.__path__ = [_HOST_DIR]
    sys.modules["smd_dock_pkg.host"] = holder
    setattr(sys.modules["smd_dock_pkg"], "host", holder)
host_client_mod = _load("host.client", "client.py", package="smd_dock_pkg.host", base_dir=_HOST_DIR)
encode_command = host_client_mod.encode_command
parse_event = host_client_mod.parse_event
HostClient = host_client_mod.HostClient

MENU_HWND = 0x5678
HOST_HWND = 0x9900
OFFICIAL_HWND = 0x3300
MONITOR = (0, 0, 1920, 1080)
WORK = (0, 0, 1920, 1040)


class EncodeCommandTest(unittest.TestCase):
    def test_show_hide_quit(self):
        self.assertEqual(json.loads(encode_command({"cmd": "show"})), {"cmd": "show"})
        self.assertEqual(json.loads(encode_command({"cmd": "hide"})), {"cmd": "hide"})
        self.assertEqual(json.loads(encode_command({"cmd": "quit"})), {"cmd": "quit"})

    def test_move_fields_are_ints(self):
        line = encode_command({"cmd": "move", "x": "648", "y": 310.9, "w": 648, "h": 730})
        data = json.loads(line)
        self.assertEqual(data, {"cmd": "move", "x": 648, "y": 310, "w": 648, "h": 730})
        self.assertNotIn(" ", line, "行内不许有空格，方便逐行切分")

    def test_theme_and_zoom(self):
        self.assertEqual(json.loads(encode_command({"cmd": "theme", "dark": 1})),
                         {"cmd": "theme", "dark": True})
        self.assertEqual(json.loads(encode_command({"cmd": "zoom", "factor": "1.25"})),
                         {"cmd": "zoom", "factor": 1.25})

    def test_select_provider(self):
        data = json.loads(encode_command({"cmd": "select_provider", "id": "neko", "port": "48911"}))
        self.assertEqual(data, {"cmd": "select_provider", "id": "neko", "port": 48911})

    def test_utf8_line_limit(self):
        line = encode_command({"cmd": "select_provider", "id": "猫" * 10, "port": 48911})
        self.assertLessEqual(len(line.encode("utf-8")), host_client_mod.max_line())
        with self.assertRaises(ValueError):
            encode_command({"cmd": "select_provider", "id": "x" * 9000})


class ParseEventTest(unittest.TestCase):
    def test_ready(self):
        event = parse_event('{"evt":"ready","hwnd":123,"webview":"157.0.4341.60"}')
        self.assertIsNotNone(event)
        self.assertEqual(event["evt"], "ready")
        self.assertEqual(event["hwnd"], 123)

    def test_all_known_events(self):
        for name in ("nav_done", "permission", "crashed", "closed", "provider_selected"):
            self.assertEqual(parse_event('{"evt":"%s"}' % name)["evt"], name)

    def test_bad_lines(self):
        for text in ("", "   ", "not json", "[1,2]", "{}", '{"noevt":1}'):
            self.assertIsNone(parse_event(text), text)

    def test_utf8_payload(self):
        event = parse_event('{"evt":"nav_done","id":"neko","title":"猫娘 Terminal"}')
        self.assertEqual(event["title"], "猫娘 Terminal")


class FakeStdout:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    def readline(self) -> bytes:
        if self._lines:
            return self._lines.pop(0)
        return b""


class FakeStdin:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        pass


class FakeProc:
    def __init__(self, lines: list[bytes]) -> None:
        self.stdin = FakeStdin()
        self.stdout = FakeStdout(lines)
        self.stderr = FakeStdout([])
        self.pid = 4242
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def terminate(self) -> None:
        self._alive = False

    def kill(self) -> None:
        self._alive = False

    def wait(self, timeout: float = 0) -> int:
        self._alive = False
        return 0


class HostClientTest(unittest.TestCase):
    def make(self, events: list[dict]) -> HostClient:
        client = HostClient(
            host_exe=os.path.abspath(__file__),      # 随便一个存在的文件，测里不真起
            provider_dir=os.path.dirname(__file__),
            settings_path=os.path.join(os.path.dirname(__file__), "x.json"),
            on_event=events.append,
            logger=logging.getLogger("test.host"),
        )
        return client

    def test_ready_event_sets_hwnd(self):
        events: list[dict] = []
        client = self.make(events)
        client._proc = FakeProc([b'{"evt":"ready","hwnd":424242,"webview":"157"}\n'])
        client._ready.clear()
        client._read_loop()          # 读完即 EOF
        self.assertEqual(client.hwnd, 424242)
        self.assertEqual(client.webview_version, "157")
        self.assertTrue(events)

    def test_send_requires_live_process(self):
        client = self.make([])
        self.assertFalse(client.send({"cmd": "show"}))
        proc = FakeProc([])
        client._proc = proc
        self.assertTrue(client.move(648, 310, 648, 730))
        payload = json.loads(proc.stdin.written[-1].decode("utf-8"))
        self.assertEqual(payload["cmd"], "move")
        self.assertEqual(payload["x"], 648)

    def test_can_retry_stops_at_limit(self):
        client = self.make([])
        client.max_starts = 3
        client._starts = 2
        self.assertTrue(client.can_retry())
        client._starts = 3
        self.assertFalse(client.can_retry())

    def test_unknown_host_exe(self):
        client = HostClient("Z:\\nope\\NekoDockHost.exe", os.path.dirname(__file__), "", logger=logging.getLogger("t"))
        self.assertFalse(client.start(wait_ready=False))
        self.assertIn("host 不存在", client.last_error)


class FakeWin32:
    def __init__(self) -> None:
        self.client_visible = True
        self.client_rect = (1129, 73, 1619, 993)
        self.host_rect = (10, 10, 658, 740)
        self.moves: list = []
        self.hides: list = []
        self.shows: list = []
        self.foreground = MENU_HWND
        self.foreground_exe = "StartMenuExperienceHost.exe"

    def enable_dpi_awareness(self):
        return True

    def is_window(self, hwnd):
        return bool(hwnd)

    def get_rect(self, hwnd):
        if hwnd == HOST_HWND:
            return self.host_rect
        if hwnd == OFFICIAL_HWND:
            return self.client_rect
        return None

    def is_visible(self, hwnd):
        if hwnd == HOST_HWND:
            return True
        if hwnd == OFFICIAL_HWND:
            return self.client_visible
        return False

    def is_window_visible(self, hwnd):
        return self.is_visible(hwnd)

    def is_minimized(self, hwnd):
        return False

    def set_rect(self, hwnd, rect, show=False, no_zorder=True):
        self.moves.append((hwnd, rect, show))
        return True

    def show_no_activate(self, hwnd):
        self.shows.append(hwnd)

    def hide(self, hwnd):
        self.hides.append(hwnd)

    def foreground_window(self):
        return self.foreground

    def process_image_name(self, hwnd):
        return self.foreground_exe or "explorer.exe"

    def process_id(self, hwnd):
        return 1000 + int(hwnd)

    def window_text(self, hwnd):
        return "启动" if hwnd == MENU_HWND else ""

    def monitor_bounds(self, hwnd):
        return MONITOR

    def monitor_work_area(self, hwnd):
        return WORK

    def is_primary_monitor(self, hwnd):
        return True

    def find_client_window(self, match="N.E.K.O", target_process="", target_title=""):
        return OFFICIAL_HWND

    def client_owned_by_external_process(self, match="N.E.K.O"):
        return False

    def count_client_windows(self, match="N.E.K.O"):
        return 1

    def is_fullscreen_window(self, hwnd):
        return False

    def is_system_dark(self):
        return False

    def set_topmost(self, hwnd, on=True):
        return True

    def strip_caption(self, hwnd, keep_resizable=False):
        return True


class FakeHost:
    def __init__(self) -> None:
        self.moves: list = []
        self.hides = 0
        self.shows = 0
        self.providers: list = []
        self.themes: list = []
        self.alive = True
        self.ready_flag = True
        self.restarts = 0

    def is_alive(self):
        return self.alive

    def ready(self):
        return self.ready_flag

    def restart(self):
        self.restarts += 1
        self.alive = self.restarts <= 2
        return self.alive

    def can_retry(self):
        return self.restarts < 3

    @property
    def hwnd(self):
        return HOST_HWND

    @property
    def webview_version(self):
        return "157.0.4341.60"

    @property
    def port(self):
        return 48911

    @property
    def current_provider(self):
        return self.providers[-1][0] if self.providers else ""

    def move(self, x, y, w, h):
        self.moves.append((x, y, w, h))
        return True

    def show(self):
        self.shows += 1
        return True

    def hide(self):
        self.hides += 1
        return True

    def theme(self, dark):
        self.themes.append(bool(dark))
        return True

    def select_provider(self, provider_id, port=0):
        self.providers.append((provider_id, port))
        return True

    def describe(self):
        return {"pid": 777, "alive": self.alive, "ready": self.ready_flag}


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
    "host": {"enabled": True, "provider": "neko"},
    "shell": {"enabled": True, "hide_official_chat": True, "window_size": [648, 730]},
}


class HostServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeWin32()
        self._saved = {}
        for name in (
            "enable_dpi_awareness", "is_window", "get_rect", "is_visible",
            "is_window_visible", "is_minimized", "set_rect", "show_no_activate",
            "hide", "foreground_window", "process_image_name", "process_id",
            "window_text", "monitor_bounds", "monitor_work_area", "is_primary_monitor",
            "find_client_window", "client_owned_by_external_process",
            "count_client_windows", "is_fullscreen_window", "is_system_dark",
            "set_topmost", "strip_caption",
        ):
            self._saved[name] = getattr(service.win32, name)
            setattr(service.win32, name, getattr(self.fake, name))
        self._saved_startmenu = (service.find_start_menu, service.is_open)
        service.find_start_menu = lambda settings=None: startmenu.StartMenuInfo(
            hwnd=MENU_HWND, rect=(0, 310, 648, 1040), visible=True)
        service.is_open = lambda info: info is not None and info.visible
        self.host = FakeHost()
        self.svc = service.DockService(settings=dict(BASE_SETTINGS),
                                       logger=logging.getLogger("test.host.service"))
        self.svc.set_host_client(self.host, "neko")
        self.svc._state.running = True

    def tearDown(self) -> None:
        for name, original in self._saved.items():
            setattr(service.win32, name, original)
        service.find_start_menu, service.is_open = self._saved_startmenu

    def tick(self, times: int = 1):
        for _ in range(times):
            self.svc._tick()
        return self.svc.snapshot()

    def test_host_window_becomes_target(self):
        snap = self.tick(2)
        self.assertTrue(snap["shell_active"])
        self.assertEqual(snap["shell_hwnd"], HOST_HWND)
        self.assertEqual(snap["shell_pid"], 777)
        # 注意：client_hwnd 是"官方对话窗"的字段，宿主模式下刻意不去填——
        # 填了会让 _hide_official / _foreground_is_client 把宿主当成官方面板。
        self.assertTrue(self.host.moves, "应当给宿主发过 move")
        self.assertEqual(self.host.moves[0][:2], (648, 310))
        self.assertEqual(self.host.moves[0][2], 648)
        self.assertFalse([m for m in self.fake.moves if m[0] == HOST_HWND],
                         "宿主分支不许自己调 SetWindowPos 摆窗口")

    def test_host_window_never_hidden_as_official(self):
        """宿主窗口绝不能出现在"官方对话窗"的隐藏名单里（第 21 轮实测踩过）。"""
        self.tick(3)
        self.assertNotIn(HOST_HWND, self.fake.hides)

    def test_select_provider_is_sent_once(self):
        self.tick(3)
        self.assertEqual(len(self.host.providers), 1)
        self.assertEqual(self.host.providers[0][0], "neko")

    def test_menu_closed_hides_host(self):
        self.tick(2)
        before = self.host.hides
        # 菜单关掉、前台是别的程序：去抖两轮后应当 hide 宿主
        service.find_start_menu = lambda settings=None: None
        service.is_open = lambda info: False
        self.fake.foreground = 0x4444
        self.fake.foreground_exe = "doubao.exe"
        self.tick(4)
        self.assertGreater(self.host.hides, before)

    def test_crash_falls_back_after_retries(self):
        self.host.alive = False
        self.host.ready_flag = False

        def _always_fail():
            self.host.restarts += 1
            return False

        self.host.restart = _always_fail        # 模拟"每次都拉不起来"
        self.host.can_retry = lambda: self.host.restarts < 3
        for _ in range(10):
            self.svc._host_next_try = 0.0
            self.tick(1)
            if self.svc._host_failed:
                break
        self.assertTrue(self.svc._host_failed, "重启次数用完应回退 Edge")


if __name__ == "__main__":
    unittest.main(verbosity=2)
