"""打包前的清理与校验，然后打成可上传的 zip。

    python startmenu_dock/tools/package_plugin.py --check    # 只检查，不改文件
    python startmenu_dock/tools/package_plugin.py            # 清理 + 打包到 dist/
    python startmenu_dock/tools/package_plugin.py --no-tests # 跳过测试

清理项（施工单第 12 节）：
- ``__pycache__/``、``*.pyc``
- ``data/``、``*.log``
- ``plugin.meta.json``（构建时生成，不能手写/提交）

校验项：
- ``plugin.toml`` 的 ``id`` 与文件夹名一致；
- ``entry = "plugin.plugins.<id>:<Class>"``，且 ``<id>/__init__.py`` 里确实有这个类；
- ``ui/panel.tsx`` 存在、``i18n/<locale>.json`` 都存在；
- ``config.schema.json`` 与 ``plugin.toml [<id>]`` 字段一致（基础校验）。

zip 结构：解压后第一层就是 ``startmenu_dock/``，不多套目录。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_DIR = os.path.dirname(_HERE)
_PLUGIN_ID = os.path.basename(_PLUGIN_DIR)
_ROOT = os.path.dirname(_PLUGIN_DIR)
_DIST = os.path.join(_ROOT, "dist")

DIRTY_DIRS = {"__pycache__", "data", ".pytest_cache", ".mypy_cache"}
DIRTY_SUFFIXES = (".pyc", ".pyo", ".log")
DIRTY_FILES = {"plugin.meta.json"}

# 开发用目录与临时调试脚本，不打进工坊包（会被加载器误扫）
DEV_DIRS = {"tests", "tools"}
DEV_FILE_PREFIXES = ("_dbg", "_scratch", "test_")

# 加载器/杀软会扫描插件目录；运行时包必须保持小而扁平。
# 这些阈值是防呆上限，不是目标值；当前运行时包约 15 个文件、79 KB。
MAX_ZIP_BYTES = 1024 * 1024
MAX_ZIP_FILES = 32
MAX_RUNTIME_FILE_BYTES = 512 * 1024


def dirty_entries() -> list[str]:
    found = []
    for current, dirs, files in os.walk(_PLUGIN_DIR):
        for name in list(dirs):
            if name in DIRTY_DIRS:
                found.append(os.path.join(current, name))
                dirs.remove(name)
        for name in files:
            if name in DIRTY_FILES or name.endswith(DIRTY_SUFFIXES):
                found.append(os.path.join(current, name))
    return found


def clean(apply: bool) -> list[str]:
    entries = dirty_entries()
    if apply:
        for path in entries:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                try:
                    os.remove(path)
                except OSError as exc:
                    print(f"  跳过（被占用）: {path} ({exc})", file=sys.stderr)
    return entries


def validate() -> list[str]:
    problems: list[str] = []
    toml_path = os.path.join(_PLUGIN_DIR, "plugin.toml")
    if not os.path.isfile(toml_path):
        return ["缺少 plugin.toml"]
    with open(toml_path, "rb") as fh:
        manifest = tomllib.load(fh)

    plugin = manifest.get("plugin", {})
    if plugin.get("id") != _PLUGIN_ID:
        problems.append(f"plugin.toml id={plugin.get('id')!r} 与文件夹名 {_PLUGIN_ID!r} 不一致")

    entry = str(plugin.get("entry", ""))
    expected_prefix = f"plugin.plugins.{_PLUGIN_ID}:"
    if not entry.startswith(expected_prefix):
        problems.append(f"entry 应为 {expected_prefix}<Class>，实际 {entry!r}")
    else:
        class_name = entry.split(":", 1)[1]
        init_py = os.path.join(_PLUGIN_DIR, "__init__.py")
        source = open(init_py, encoding="utf-8").read() if os.path.isfile(init_py) else ""
        if not re.search(rf"^class\s+{re.escape(class_name)}\b", source, re.MULTILINE):
            problems.append(f"__init__.py 里找不到入口类 {class_name}")

    panels = manifest.get("plugin", {}).get("ui", {}).get("panel", [])
    if not panels:
        problems.append("plugin.toml 没有声明 [[plugin.ui.panel]]")
    for panel in panels:
        entry_file = os.path.join(_PLUGIN_DIR, panel.get("entry", ""))
        if not os.path.isfile(entry_file):
            problems.append(f"面板文件不存在: {panel.get('entry')}")

    i18n = manifest.get("plugin", {}).get("i18n", {})
    locales_dir = os.path.join(_PLUGIN_DIR, i18n.get("locales_dir", "i18n"))
    default_locale = i18n.get("default_locale", "zh-CN")
    if not os.path.isfile(os.path.join(locales_dir, f"{default_locale}.json")):
        problems.append(f"缺少默认语言文件 {default_locale}.json")

    schema_path = os.path.join(_PLUGIN_DIR, "config.schema.json")
    if os.path.isfile(schema_path):
        schema = json.load(open(schema_path, encoding="utf-8"))
        schema_fields = set(
            schema.get("properties", {}).get(_PLUGIN_ID, {}).get("properties", {})
        )
        toml_fields = set(manifest.get(_PLUGIN_ID, {}))
        if schema_fields and toml_fields and schema_fields != toml_fields:
            only_schema = sorted(schema_fields - toml_fields)
            only_toml = sorted(toml_fields - schema_fields)
            problems.append(
                f"config.schema.json 与 plugin.toml [{_PLUGIN_ID}] 字段不一致 "
                f"(仅 schema: {only_schema}, 仅 toml: {only_toml})"
            )
    else:
        problems.append("缺少 config.schema.json")

    return problems


def run_tests() -> bool:
    runner = os.path.join(_PLUGIN_DIR, "tests", "run_all.py")
    if not os.path.isfile(runner):
        print("  没有找到 tests/run_all.py，跳过测试")
        return True
    print("运行测试...")
    result = subprocess.run([sys.executable, runner], cwd=_ROOT)
    return result.returncode == 0


def build_zip() -> str:
    os.makedirs(_DIST, exist_ok=True)
    target = os.path.join(_DIST, f"{_PLUGIN_ID}.zip")
    if os.path.exists(target):
        os.remove(target)
    skipped_dev = 0
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for current, dirs, files in os.walk(_PLUGIN_DIR):
            dirs[:] = [d for d in dirs if d not in DIRTY_DIRS and d not in DEV_DIRS]
            for name in files:
                if name in DIRTY_FILES or name.endswith(DIRTY_SUFFIXES):
                    continue
                if name.startswith(DEV_FILE_PREFIXES):
                    skipped_dev += 1
                    continue
                full = os.path.join(current, name)
                rel = os.path.relpath(full, _ROOT).replace(os.sep, "/")
                zf.write(full, rel)
    if skipped_dev:
        print(f"  已跳过 {skipped_dev} 个临时/调试脚本")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="清理并打包 startmenu_dock")
    parser.add_argument("--check", action="store_true", help="只检查，不清理也不打包")
    parser.add_argument("--no-tests", action="store_true", help="跳过测试")
    args = parser.parse_args()

    problems = validate()
    if problems:
        print("清单校验失败：")
        for item in problems:
            print("  -", item)
        return 1
    print(f"清单校验通过: {_PLUGIN_ID}")

    leftovers = dirty_entries()
    if leftovers:
        print(f"发现 {len(leftovers)} 个待清理项：" + ("（--check，未删除）" if args.check else ""))
        for item in leftovers:
            print("  -", os.path.relpath(item, _PLUGIN_DIR))
        if not args.check:
            clean(apply=True)
            remaining = dirty_entries()
            if remaining:
                print("以下文件清理失败（可能被占用），请手动删除后再打包：")
                for item in remaining:
                    print("  -", item)
                return 1
    else:
        print("没有发现需要清理的文件")

    if args.check:
        print("检查完成（未打包）。")
        return 0

    if not args.no_tests and not run_tests():
        print("测试未通过，已中止打包。")
        return 1

    target = build_zip()
    size_kb = os.path.getsize(target) / 1024
    print(f"\n打包完成: {target} ({size_kb:.1f} KB)")
    with zipfile.ZipFile(target) as zf:
        names = zf.namelist()
        too_large = [
            info.filename
            for info in zf.infolist()
            if info.file_size > MAX_RUNTIME_FILE_BYTES
        ]
    first = names[0].split("/")[0] if names else ""
    print(f"压缩包内文件 {len(names)} 个，第一层目录: {first}/")
    if first != _PLUGIN_ID:
        print(f"警告: 第一层应恰好是 {_PLUGIN_ID}/，实际是 {first!r}")
        return 1
    if len(names) > MAX_ZIP_FILES:
        print(f"错误: 运行时包文件数 {len(names)} 超过上限 {MAX_ZIP_FILES}，疑似打进了开发文件")
        return 1
    if os.path.getsize(target) > MAX_ZIP_BYTES:
        print(f"错误: 运行时包 {size_kb:.1f} KB 超过上限 {MAX_ZIP_BYTES // 1024} KB")
        return 1
    if too_large:
        print(f"错误: 运行时包包含超过 {MAX_RUNTIME_FILE_BYTES // 1024} KB 的文件: {too_large}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
