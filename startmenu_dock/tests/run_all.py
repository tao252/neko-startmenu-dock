"""一键跑完所有测试：python startmenu_dock/tests/run_all.py

不依赖 pytest / 宿主 SDK（manifest 测试会自行安装桩）。
"""

from __future__ import annotations

import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_TESTS = [
    "test_startup_fast.py",
    "test_geometry.py",
    "test_service.py",
    "test_e2e.py",
    "test_manifest.py",
    "test_panel_contract.py",
    # v0.2.0（A 路线）：Edge 壳窗口启动器 + DockService 壳分支
    "test_shell.py",
    # v0.3.0（v2 施工单 §13）：WebView2 宿主的 stdio JSON 契约
    "test_host_protocol.py",
]


def main() -> int:
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    failed = []
    for name in _TESTS:
        path = os.path.join(_HERE, name)
        print(f"\n=== {name} " + "=" * (50 - len(name)))
        # 单个文件不隔离输出：直接继承 stdout，红条一眼能看到
        result = subprocess.run([sys.executable, path], env=env)
        if result.returncode != 0:
            failed.append(name)
    print("\n" + "=" * 60)
    if failed:
        print("FAILED:", ", ".join(failed))
        return 1
    print(f"ALL PASSED ({len(_TESTS)} test files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
