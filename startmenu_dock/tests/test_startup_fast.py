"""验证插件启动握手不等配置 RPC，也不在构造期启用文件日志。

运行：python startmenu_dock/tests/test_startup_fast.py -v
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import threading
import time
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_DIR = os.path.dirname(_HERE)
_ROOT = os.path.dirname(_PLUGIN_DIR)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_spec = importlib.util.spec_from_file_location(
    "smd_sdk_stub_startup", os.path.join(_HERE, "sdk_stub.py")
)
assert _spec is not None and _spec.loader is not None
_sdk_stub = importlib.util.module_from_spec(_spec)
sys.modules["smd_sdk_stub_startup"] = _sdk_stub
_spec.loader.exec_module(_sdk_stub)
sdk_stub = _sdk_stub

import startmenu_dock as plugin_pkg  # noqa: E402


class _SlowConfig:
    def __init__(self, plugin) -> None:
        self.plugin = plugin
        self.dump_started = threading.Event()
        self.dump_finished = threading.Event()

    async def dump(self, **_kwargs):
        self.dump_started.set()
        deadline = time.monotonic() + 2.0
        while not self.plugin._shutting_down.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        self.dump_finished.set()
        return {}


class _CachedContext:
    def get_effective_config_copy(self):
        return {"startmenu_dock": {"enabled": False, "mode": "hidden"}}


class _ImmediateConfig:
    async def dump(self, **_kwargs):
        return {}


class StartupFastTest(unittest.TestCase):
    def test_startup_returns_before_slow_config_dump(self) -> None:
        plugin = plugin_pkg.StartMenuDockPlugin(None)
        config = _SlowConfig(plugin)
        plugin.config = config

        started = time.perf_counter()
        result = asyncio.run(plugin.startup())
        elapsed = time.perf_counter() - started
        self.assertIsInstance(result, sdk_stub.Ok)
        self.assertTrue(result.payload["enabled"])
        self.assertLess(elapsed, 0.5)
        self.assertIsNotNone(plugin._boot_thread)

        # 关键回归：asyncio.run(startup()) 已关闭临时 loop，后台线程仍必须活着。
        self.assertTrue(config.dump_started.wait(timeout=0.5))
        self.assertTrue(plugin._boot_thread.is_alive())
        self.assertFalse(config.dump_finished.is_set())

        boot_thread = plugin._boot_thread
        asyncio.run(plugin.shutdown())
        self.assertFalse(boot_thread.is_alive())
        self.assertTrue(config.dump_finished.is_set())

    def test_cached_config_avoids_dump_entirely(self) -> None:
        plugin = plugin_pkg.StartMenuDockPlugin(_CachedContext())

        class _NoDump:
            async def dump(self, **_kwargs):
                raise AssertionError("cached config path must not call config.dump")

        plugin.config = _NoDump()
        result = asyncio.run(plugin.startup())
        self.assertIsInstance(result, sdk_stub.Ok)
        self.assertFalse(result.payload["enabled"])
        self.assertEqual(result.payload["mode"], "hidden")
        self.assertIsNone(plugin._boot_thread)
        asyncio.run(plugin.shutdown())

    def test_shutdown_during_dock_import_leaves_no_service(self) -> None:
        plugin = plugin_pkg.StartMenuDockPlugin(None)
        plugin.config = _ImmediateConfig()
        plugin._start_runner_process = lambda: False

        load_started = threading.Event()
        release_load = threading.Event()
        service_started = threading.Event()

        class _FakeService:
            def __init__(self, **_kwargs):
                pass

            def set_shell_launcher(self, _launcher):
                pass

            def start(self):
                service_started.set()

        def _blocking_load():
            load_started.set()
            release_load.wait(timeout=2.0)
            return True

        with mock.patch.object(plugin_pkg, "_load_dock_core", _blocking_load), mock.patch.object(
            plugin_pkg, "DockService", _FakeService
        ):
            asyncio.run(plugin.startup())
            self.assertTrue(load_started.wait(timeout=0.5))

            shutdown_done = threading.Event()

            def _shutdown():
                asyncio.run(plugin.shutdown())
                shutdown_done.set()

            shutdown_thread = threading.Thread(target=_shutdown, daemon=True)
            shutdown_thread.start()
            self.assertTrue(plugin._shutting_down.wait(timeout=0.5))
            release_load.set()
            self.assertTrue(shutdown_done.wait(timeout=2.0))
            shutdown_thread.join(timeout=1.0)

        self.assertFalse(service_started.is_set())
        self.assertIsNone(plugin._service)

    def test_shutdown_during_popen_leaves_no_child(self) -> None:
        plugin = plugin_pkg.StartMenuDockPlugin(None)
        plugin.config = _ImmediateConfig()
        plugin._runner_dir = lambda: "/tmp/neko-dock-runner"
        plugin._find_python = lambda: "/tmp/python.exe"

        popen_started = threading.Event()
        release_popen = threading.Event()
        terminated = threading.Event()

        class _FakeProcess:
            pid = 4242

            def terminate(self):
                terminated.set()

            def kill(self):
                terminated.set()

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return None

        def _blocking_popen(*_args, **_kwargs):
            popen_started.set()
            release_popen.wait(timeout=2.0)
            return _FakeProcess()

        with mock.patch.object(plugin_pkg.os.path, "isfile", return_value=True), mock.patch.object(
            plugin_pkg.subprocess, "Popen", _blocking_popen
        ):
            asyncio.run(plugin.startup())
            self.assertTrue(popen_started.wait(timeout=0.5))

            shutdown_done = threading.Event()

            def _shutdown():
                asyncio.run(plugin.shutdown())
                shutdown_done.set()

            shutdown_thread = threading.Thread(target=_shutdown, daemon=True)
            shutdown_thread.start()
            self.assertTrue(plugin._shutting_down.wait(timeout=0.5))
            release_popen.set()
            self.assertTrue(shutdown_done.wait(timeout=2.0))
            shutdown_thread.join(timeout=1.0)

        self.assertTrue(terminated.is_set())
        self.assertIsNone(plugin._child)


if __name__ == "__main__":
    unittest.main(verbosity=2)
