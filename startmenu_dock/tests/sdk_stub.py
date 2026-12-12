"""在**没有** N.E.K.O 运行时的情况下跑本插件的纯逻辑测试。

为什么需要它
------------
插件真实运行在客户端的 Python 里（``resources\\bin\\projectneko_server.exe``），
那里才有 ``plugin.sdk.plugin``。开发机上不一定有这套运行环境，
而 geometry/状态机这些逻辑根本用不到 SDK，所以这里用最小桩把
``plugin.sdk.plugin``、``plugin.sdk.shared.i18n`` 顶掉，
让 ``import startmenu_dock`` 能跑通。

注意：**只在测试里使用**。插件包里绝不要出现这个桩，
宿主里并不缺真正的 SDK。

用法::

    python -m unittest discover -s startmenu_dock/tests -t . -v
"""

from __future__ import annotations

import os
import sys
import types

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def install_sdk_stub() -> None:
    """安装（幂等的）SDK 桩。宿主环境里已经装了真 SDK 时不会覆盖。"""
    try:
        import plugin.sdk.plugin  # noqa: F401
        return
    except Exception:  # noqa: BLE001 - 任何 import 失败都走桩
        pass

    class SdkError(Exception):
        def __init__(self, message: str = "", *, code: str | None = None, **_: object) -> None:
            super().__init__(message)
            self.message = message
            self.code = code

    class Ok:
        def __init__(self, payload: object = None) -> None:
            self.payload = payload

    class Err:
        def __init__(self, code: str | SdkError = "", message: str = "") -> None:
            if isinstance(code, SdkError):
                self.code = code.code or "error"
                self.message = code.message
            else:
                self.code = code
                self.message = message

    def _deco(*_args: object, **_kwargs: object):
        """同时兼容 @deco 与 @deco(...) 两种用法。"""

        def wrap(fn):
            return fn

        if len(_args) == 1 and callable(_args[0]) and not _kwargs:
            return _args[0]
        return wrap

    def tr(key: str, default: str | None = None, **_kwargs: object) -> str:
        return default if default is not None else key

    class NekoPluginBase:
        def __init__(self, ctx: object = None) -> None:
            self.ctx = ctx
            self.config = NekoPluginBase._Config()
            self.i18n = types.SimpleNamespace(
                t=lambda key, default=None, **_k: default if default is not None else key
            )
            self._store: dict[str, object] = {}

        def data_path(self) -> str:
            return os.path.join(_ROOT, ".test-data")

        def enable_file_logging(self, **_kwargs: object):
            import logging

            return logging.getLogger("startmenu_dock.test")

        class _Config:
            async def dump(self, **_kwargs: object) -> dict:
                return {}

            async def update(self, *_a: object, **_k: object) -> bool:
                return True

        class _Store:
            enabled = True

            async def get(self, key: str, default=None):
                return self._read_value(key, default)

            async def set(self, key: str, value) -> bool:
                self._write_value(key, value)
                return True

        store = _Store()

        def _read_value(self, key, default=None):
            return self._store.get(key, default)

        def _write_value(self, key, value):
            self._store[key] = value

    sdk = types.ModuleType("plugin.sdk")
    sdk_plugin = types.ModuleType("plugin.sdk.plugin")
    sdk_plugin.NekoPluginBase = NekoPluginBase
    sdk_plugin.Ok = Ok
    sdk_plugin.Err = Err
    sdk_plugin.SdkError = SdkError
    sdk_plugin.neko_plugin = _deco
    sdk_plugin.lifecycle = _deco
    sdk_plugin.plugin_entry = _deco
    sdk_plugin.tr = tr
    sdk_plugin.ui = types.SimpleNamespace(
        context=_deco, action=_deco, dynamic=_deco, slot=_deco
    )

    sdk_shared = types.ModuleType("plugin.sdk.shared")
    sdk_i18n = types.ModuleType("plugin.sdk.shared.i18n")
    sdk_i18n.tr = tr

    plugin_pkg = types.ModuleType("plugin")
    plugin_pkg.__path__ = []  # 声明为包，避免真插件的相对导入出问题

    for name, mod in {
        "plugin": plugin_pkg,
        "plugin.sdk": sdk,
        "plugin.sdk.plugin": sdk_plugin,
        "plugin.sdk.shared": sdk_shared,
        "plugin.sdk.shared.i18n": sdk_i18n,
    }.items():
        sys.modules.setdefault(name, mod)

    # 方便测试直接 `sdk_stub.Ok` / `sdk_stub.Err` 做类型判断
    globals()["SdkError"] = SdkError
    globals()["Ok"] = Ok
    globals()["Err"] = Err
    globals()["NekoPluginBase"] = NekoPluginBase


install_sdk_stub()
