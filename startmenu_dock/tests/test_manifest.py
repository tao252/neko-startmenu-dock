"""插件入口的离线自检：在 SDK 桩下 import 插件类、跑一遍入口逻辑。

覆盖：
- 清单（plugin.toml）/ 配置 schema / DEFAULT_SETTINGS 三处默认值是否一致；
- i18n 中英文 key 是否齐全；
- 插件能实例化，四个入口（status / set_mode / recalibrate / save_settings）能返回 Ok/Err 而不抛异常；
- ui.context 返回的结构面板能直接用。

运行：

    python startmenu_dock/tests/test_manifest.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tomllib
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_DIR = os.path.dirname(_HERE)
_ROOT = os.path.dirname(_PLUGIN_DIR)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# 先按文件路径加载 sdk_stub 并安装 SDK 桩，再 import 插件包
# （startmenu_dock/tests 是普通目录，不是包，不能 `from startmenu_dock.tests import ...`）
_spec = importlib.util.spec_from_file_location("smd_sdk_stub", os.path.join(_HERE, "sdk_stub.py"))
assert _spec is not None and _spec.loader is not None
_sdk_stub = importlib.util.module_from_spec(_spec)
sys.modules["smd_sdk_stub"] = _sdk_stub
_spec.loader.exec_module(_sdk_stub)
sdk_stub = _sdk_stub

import startmenu_dock as plugin_pkg  # noqa: E402


def _read_toml() -> dict:
    with open(os.path.join(_PLUGIN_DIR, "plugin.toml"), "rb") as fh:
        return tomllib.load(fh)


def _read_json(name: str) -> dict:
    with open(os.path.join(_PLUGIN_DIR, name), encoding="utf-8") as fh:
        return json.load(fh)


class ManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.toml = _read_toml()
        self.schema = _read_json("config.schema.json")

    def test_plugin_id_matches_folder(self) -> None:
        self.assertEqual(self.toml["plugin"]["id"], os.path.basename(_PLUGIN_DIR))
        self.assertEqual(self.toml["plugin"]["entry"], "plugin.plugins.startmenu_dock:StartMenuDockPlugin")

    def test_entry_class_exists(self) -> None:
        module_part, _, class_part = self.toml["plugin"]["entry"].partition(":")
        self.assertEqual(module_part.rsplit(".", 1)[-1], "startmenu_dock")
        self.assertTrue(hasattr(plugin_pkg, class_part), f"找不到入口类 {class_part}")

    def test_panel_declared(self) -> None:
        panels = self.toml["plugin"]["ui"]["panel"]
        self.assertTrue(panels)
        panel = panels[0]
        self.assertEqual(panel["mode"], "hosted-tsx")
        self.assertTrue(os.path.isfile(os.path.join(_PLUGIN_DIR, panel["entry"])))

    def test_defaults_agree_across_three_files(self) -> None:
        """plugin.toml / config.schema.json / DEFAULT_SETTINGS 三处必须一致。"""
        toml_section = self.toml["startmenu_dock"]
        schema_props = self.schema["properties"]["startmenu_dock"]["properties"]
        defaults = plugin_pkg.DEFAULT_SETTINGS

        self.assertEqual(set(toml_section), set(defaults), "TOML 与 DEFAULT_SETTINGS 字段不一致")
        self.assertEqual(set(schema_props), set(defaults), "schema 与 DEFAULT_SETTINGS 字段不一致")

        for key, value in toml_section.items():
            self.assertEqual(value, defaults[key], f"{key}: toml={value!r} default={defaults[key]!r}")
        for key, prop in schema_props.items():
            if "default" in prop:
                self.assertEqual(
                    prop["default"], defaults[key], f"{key}: schema default 与代码默认值不一致"
                )

    def test_i18n_keys_present(self) -> None:
        zh = _read_json(os.path.join("i18n", "zh-CN.json"))
        en = _read_json(os.path.join("i18n", "en.json"))
        self.assertEqual(set(zh), set(en), "中英文 key 必须一一对应")
        for key in (
            "entry.status.name",
            "entry.set_mode.name",
            "entry.recalibrate.name",
            "entry.save_settings.name",
            "errors.bad_mode",
        ):
            self.assertIn(key, zh)
            self.assertIn(key, en)


class FakeConfig:
    """最小配置桩：只实现 dump / update 两个协程。"""

    def __init__(self, dump_impl, update_impl) -> None:
        self._dump = dump_impl
        self._update = update_impl

    async def dump(self, **kwargs):
        return await self._dump(**kwargs)

    async def update(self, *args, **kwargs):
        return await self._update(*args, **kwargs)


class PluginEntryTest(unittest.TestCase):
    """在 SDK 桩下跑真实入口逻辑。"""

    def setUp(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.updates: list[dict] = []
        self.plugin = plugin_pkg.StartMenuDockPlugin(None)
        self.plugin._settings = dict(plugin_pkg.DEFAULT_SETTINGS)
        persist_calls: list[dict] = []
        self.updates = persist_calls

        async def _dump(**_kwargs):
            return {}

        async def _update(*args, **_kwargs):
            # 用默认参数显式绑定列表，避免 self 绑定歧义
            persist_calls.append(args[0] if args else {})
            return True

        self.plugin.config = FakeConfig(_dump, _update)

    def tearDown(self) -> None:
        self.loop.close()

    def run_entry(self, coro):
        return self.loop.run_until_complete(coro)

    def test_status_returns_ok(self) -> None:
        result = self.run_entry(self.plugin.dock_status())
        self.assertIsInstance(result, sdk_stub.Ok)
        self.assertIn("mode", result.payload)

    def test_set_mode_rejects_bad_value(self) -> None:
        result = self.run_entry(self.plugin.dock_set_mode(mode="nope"))
        self.assertIsInstance(result, sdk_stub.Err)

    def test_set_mode_without_service_returns_err(self) -> None:
        result = self.run_entry(self.plugin.dock_set_mode(mode="docked"))
        self.assertIsInstance(result, sdk_stub.Err)

    def test_recalibrate_without_service_returns_err(self) -> None:
        result = self.run_entry(self.plugin.dock_recalibrate())
        self.assertIsInstance(result, sdk_stub.Err)

    def test_save_settings_rejects_empty(self) -> None:
        result = self.run_entry(self.plugin.dock_save_settings())
        self.assertIsInstance(result, sdk_stub.Err)

    def test_save_settings_persists(self) -> None:
        result = self.run_entry(self.plugin.dock_save_settings(gap_px=12, hide_with_menu=False))
        self.assertIsInstance(result, sdk_stub.Ok)
        self.assertEqual(result.payload["settings"]["gap_px"], 12)
        self.assertFalse(result.payload["settings"]["hide_with_menu"])
        self.assertTrue(self.updates)
        self.assertEqual(self.updates[-1]["startmenu_dock"]["gap_px"], 12)

    def test_save_settings_clamps_out_of_range(self) -> None:
        result = self.run_entry(self.plugin.dock_save_settings(gap_px=9999))
        self.assertIsInstance(result, sdk_stub.Err)

    def test_ui_context_shape(self) -> None:
        context = self.run_entry(self.plugin.get_dock_ui_context())
        for key in ("running", "mode", "client_found", "settings", "detach_allowed"):
            self.assertIn(key, context)


class SettingsCoercionTest(unittest.TestCase):
    def test_garbage_config_falls_back(self) -> None:
        raw = {
            "mode": "bogus",
            "gap_px": "wide",
            "menu_top_px": -50,
            "hide_with_menu": "false",
            "client_match": "   ",
        }
        settings = plugin_pkg._coerce_settings(raw)
        self.assertEqual(settings["mode"], "docked")
        self.assertEqual(settings["gap_px"], 0)
        self.assertEqual(settings["menu_top_px"], 0)
        self.assertFalse(settings["hide_with_menu"])
        self.assertEqual(settings["client_match"], "N.E.K.O")


if __name__ == "__main__":
    unittest.main(verbosity=2)
