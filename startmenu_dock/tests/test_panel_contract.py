"""面板 ↔ 后端契约检查：不需要 node，也不需要宿主。

检查三件事：
1. `ui/panel.tsx` 里出现的每个 i18n key（`t("...")`、`` t(`...${x}`) `` 展开）
   在两个语言文件里都存在；
2. 面板调用的 `props.api.call("<id>")` 都能在 `__init__.py` 里找到同名 plugin_entry；
3. `__init__.py` 里 `self._t(...)` 用到的 key 也都存在。

运行：

    python startmenu_dock/tests/test_panel_contract.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_DIR = os.path.dirname(_HERE)

_PANEL = os.path.join(_PLUGIN_DIR, "ui", "panel.tsx")
_GUIDE = os.path.join(_PLUGIN_DIR, "docs", "quickstart.tsx")
_INIT = os.path.join(_PLUGIN_DIR, "__init__.py")
_ZH = os.path.join(_PLUGIN_DIR, "i18n", "zh-CN.json")
_EN = os.path.join(_PLUGIN_DIR, "i18n", "en.json")

# 模板字符串展开：`panel.align.${value}` 这类，把 ${...} 换成候选值再逐个检查
_TEMPLATE_VARIANTS = {
    "panel.align.${value}": ["panel.align.top", "panel.align.bottom", "panel.align.stretch"],
    "panel.heightMode.${value}": ["panel.heightMode.match", "panel.heightMode.fixed"],
    "panel.mode.${currentMode}": [
        "panel.mode.docked",
        "panel.mode.detached",
        "panel.mode.hidden",
    ],
}


def _read(path: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8")


def _load_json(path: str) -> dict:
    return json.loads(_read(path))


class PanelContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.panel = _read(_PANEL)
        cls.guide = _read(_GUIDE) if os.path.isfile(_GUIDE) else ""
        cls.init = _read(_INIT)
        cls.zh = _load_json(_ZH)
        cls.en = _load_json(_EN)

    def test_locales_have_same_keys(self) -> None:
        self.assertEqual(set(self.zh), set(self.en), "中英文 i18n key 必须一一对应")

    def test_every_panel_key_exists(self) -> None:
        for name, text in (("panel.tsx", self.panel), ("quickstart.tsx", self.guide)):
            if not text:
                continue
            plain = set(re.findall(r't\(\s*"([^"]+)"', text))
            templates = set(re.findall(r"t\(\s*`([^`]+)`", text))
            keys = set(plain)
            for template in templates:
                variants = _TEMPLATE_VARIANTS.get(template)
                self.assertIsNotNone(
                    variants,
                    f"{name} 里的模板 key {template!r} 不在测试的展开表里，请补上",
                )
                keys.update(variants)

            missing_zh = sorted(k for k in keys if k not in self.zh)
            missing_en = sorted(k for k in keys if k not in self.en)
            self.assertEqual(missing_zh, [], f"{name}: zh-CN.json 缺少: {missing_zh}")
            self.assertEqual(missing_en, [], f"{name}: en.json 缺少: {missing_en}")

    def test_every_backend_key_exists(self) -> None:
        keys = set(re.findall(r'_t\(\s*"([^"]+)"', self.init))
        missing_zh = sorted(k for k in keys if k not in self.zh)
        missing_en = sorted(k for k in keys if k not in self.en)
        self.assertEqual(missing_zh, [], f"zh-CN.json 缺少（后端用到的）: {missing_zh}")
        self.assertEqual(missing_en, [], f"en.json 缺少（后端用到的）: {missing_en}")

    def test_panel_calls_exist_as_entries(self) -> None:
        called = set(re.findall(r'props\.api\.call\(\s*"([^"]+)"', self.panel))
        defined = set(re.findall(r'@plugin_entry\(\s*\n\s*id="([^"]+)"', self.init))
        # callWithFeedback(id, ...) 的调用点用的是字符串字面量
        called.update(set(re.findall(r'callWithFeedback\(\s*"([^"]+)"', self.panel)))
        self.assertTrue(called, "面板里没有找到任何 api.call，检查一下")
        missing = sorted(called - defined)
        self.assertEqual(missing, [], f"面板调用了不存在的入口: {missing}")

    def test_panel_declares_ui_context(self) -> None:
        self.assertIn('@ui.context(id="dashboard"', self.init)
        self.assertIn("get_dock_ui_context", self.init)


if __name__ == "__main__":
    unittest.main(verbosity=2)
