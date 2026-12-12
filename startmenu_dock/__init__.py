"""开始菜单猫娘坞 —— 插件入口。

本文件只定义插件生命周期与对外入口，不实现窗口逻辑。
真正的 Win32 窗口探测与停靠计算在 ``dock/`` 子包里。

约定：
- 插件运行在独立进程（宿主通过 ZMQ 通信），阻塞操作一律放进后台线程，
  不允许卡住 asyncio 事件循环。
- 所有入口都返回 ``Ok(dict)`` 或 ``Err(SdkError(...))``，不向上抛异常。
- 命名空间 ``startmenu_dock`` 里的字段名必须与 config.schema.json 一致。

SDK 接口（按内置插件 lifekit / netease_music / wechat_integration 的实际写法）：
- 读配置：``await self.config.dump(timeout=5.0)``，取其中的 ``[startmenu_dock]``；
- 写配置：``await self.config.update({"startmenu_dock": {...}})``；
- 面板上下文：``@ui.context(id="dashboard", title=...)``，返回值就是 ``props.state``；
- 面板动作：``@ui.action(id=..., refresh_context=True)`` + ``@plugin_entry(id=同 id)``；
- 日志：``self.enable_file_logging(log_level=...)`` 或 ``ctx.logger``；
- 私有数据目录：``self.data_path()``。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Mapping

from plugin.sdk.plugin import (
    Err,
    NekoPluginBase,
    Ok,
    SdkError,
    lifecycle,
    neko_plugin,
    plugin_entry,
    tr,
    ui,
)

# 2026-12-12：dock 核心不再在模块顶层 import。
# 插件进程加载模块的时间算在游戏的启动超时里（这台机器上 import 一遍
# dock 链路 + 杀软扫描就要十几秒，直接判"start_plugin failed"）。
# 现在坞默认由独立进程跑，插件本体只需要秒进；dock 只在退路里按需懒加载。

def _probe(msg: str) -> None:
    """调试探针：把插件进程的真实进度写到 modload.log（游戏不给插件 stdout）。"""
    # 插件目录可能被杀软实时扫描；默认连探针文件都不创建。
    # 只有显式设置 NEKO_DOCK_TRACE=1 时才写盘。
    if os.environ.get("NEKO_DOCK_TRACE") != "1":
        return
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modload.log")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


_probe("module-imported")

VALID_MODES = {"docked", "detached", "hidden", "fallback_official"}
DockMode = None      # type: ignore[assignment]
DockService = None   # type: ignore[assignment]


def _load_dock_core() -> bool:
    """按需把 dock 核心 import 进来（只在"进程内退路"里用到）。"""
    global DockMode, DockService
    if DockService is not None:
        return True
    try:
        from .dock.service import DockMode as _Mode, DockService as _Service

        DockMode = _Mode
        DockService = _Service
        return True
    except Exception:  # noqa: BLE001
        return False


log = logging.getLogger(__name__)

CONFIG_SECTION = "startmenu_dock"

# 配置默认值：必须与 plugin.toml [startmenu_dock] 和 config.schema.json 一致。
DEFAULT_SETTINGS: dict[str, Any] = {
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
    "height_mode": "match",
    "fixed_height": 720,
    "poll_ms": 120,
    "detach_threshold_px": 24,
    "hide_with_menu": True,
    "restore_on_shutdown": True,
    "debug_log": False,
    # v0.3.0（v2 施工单）：优先用 WebView2 宿主（host/NekoDockHost.exe）当面板；
    # 起不来再回退 v0.2 的 Edge 壳。字段与 config.schema.json 的 host 段一一对应。
    "host": {
        "enabled": True,
        "exe": "",
        "provider_dir": "",
        "provider": "neko",
        "scale": 1.0,
        "max_restarts": 3,
        # 2026-12-12：坞默认由插件 spawn 独立进程跑，这两个字段只用来改路径/换解释器
        "python": "",
        "runner_dir": "",
    },
    # v0.2.0 A 路线：「启用」时拉起 Edge --app 壳窗口当面板，官方对话窗全程隐藏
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

# 面板「保存设置」允许写的字段（与 dock_save_settings 的 input_schema 一致）
PANEL_EDITABLE_FIELDS = {
    "gap_px",
    "align",
    "height_mode",
    "fixed_height",
    "detach_threshold_px",
    "hide_with_menu",
    "debug_log",
}

_INT_RANGES = {
    "gap_px": (0, 400),
    "menu_width_px": (300, 1920),
    "menu_height_px": (300, 1080),
    "menu_top_px": (0, 1080),
    "tiles_right_px": (100, 1920),
    "fixed_height": (200, 2000),
    "poll_ms": (40, 1000),
    "detach_threshold_px": (0, 200),
}
_ENUMS = {
    "mode": VALID_MODES,
    "align": {"top", "bottom", "stretch"},
    "height_mode": {"match", "fixed"},
}
_BOOL_FIELDS = {"enabled", "enable_detach", "hide_with_menu", "restore_on_shutdown", "debug_log"}

# v0.2.0：shell 段各字段的收敛表
_SHELL_BROWSER = {"auto", "msedge", "chrome"}


def _coerce_host(raw: Any) -> dict[str, Any]:
    """把嵌套的 ``host``（WebView2 宿主）配置收敛成合法字典。

    v0.3.0：只认 DEFAULT_SETTINGS["host"] 里的键，脏值回落默认，
    绝不让一个坏字段把宿主启动路径搞崩。
    """
    default = dict(DEFAULT_SETTINGS["host"])
    if not isinstance(raw, Mapping):
        return default
    out = dict(default)
    if "enabled" in raw:
        value = raw["enabled"]
        if isinstance(value, bool):
            out["enabled"] = value
        elif isinstance(value, (int, str)):
            out["enabled"] = str(value).strip().lower() in {"1", "true", "yes", "on"}
    for key in ("exe", "provider_dir"):
        if key in raw:
            out[key] = str(raw.get(key) or "").strip()
    provider = str(raw.get("provider", out["provider"]) or "").strip()
    out["provider"] = provider or default["provider"]
    try:
        scale = float(raw.get("scale", out["scale"]))
    except (TypeError, ValueError):
        scale = float(default["scale"])
    out["scale"] = max(0.5, min(3.0, scale))
    try:
        restarts = int(raw.get("max_restarts", out["max_restarts"]))
    except (TypeError, ValueError):
        restarts = int(default["max_restarts"])
    out["max_restarts"] = max(0, min(10, restarts))
    return out


def _coerce_shell(raw: Any) -> dict[str, Any]:
    """把嵌套的 ``shell`` 配置收敛成合法字典；缺字段/脏值一律回落默认。

    只认 DEFAULT_SETTINGS["shell"] 里列出的键，用户多写的键直接丢弃，
    免得把乱七八糟的东西一路传进启动器。
    """
    default = dict(DEFAULT_SETTINGS["shell"])
    if not isinstance(raw, Mapping):
        return default
    out = dict(default)
    for key in ("enabled", "hide_official_chat"):
        if key in raw:
            value = raw[key]
            if isinstance(value, bool):
                out[key] = value
            elif isinstance(value, (int, str)):
                out[key] = str(value).strip().lower() in {"1", "true", "yes", "on"}
    browser = str(raw.get("browser", out["browser"]) or "").strip().lower()
    out["browser"] = browser if browser in _SHELL_BROWSER else default["browser"]
    page = str(raw.get("page", out["page"]) or "").strip()
    out["page"] = page if page else default["page"]
    for key in ("profile_dir", "skin_dir"):
        if key in raw:
            out[key] = str(raw.get(key) or "").strip()
    size = raw.get("window_size", out["window_size"])
    try:
        width, height = int(size[0]), int(size[1])
        out["window_size"] = [max(200, min(1920, width)), max(200, min(1080, height))]
    except (TypeError, ValueError, IndexError, KeyError):
        out["window_size"] = list(default["window_size"])
    try:
        restarts = int(raw.get("restart_max", out["restart_max"]))
    except (TypeError, ValueError):
        restarts = int(default["restart_max"])
    out["restart_max"] = max(0, min(10, restarts))
    return out


def _coerce_settings(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """把配置值收敛到合法范围；非法值回落默认值，绝不因为一个脏值就把服务搞崩。"""
    source = dict(raw or {})
    merged = dict(DEFAULT_SETTINGS)
    for key, default in DEFAULT_SETTINGS.items():
        if key not in source:
            continue
        value = source[key]
        if key == "shell":
            # v0.2.0：嵌套的壳窗口配置，逐字段收敛（只认已知键）
            merged[key] = _coerce_shell(value)
            continue
        if key == "host":
            # v0.3.0：嵌套的 WebView2 宿主配置
            merged[key] = _coerce_host(value)
            continue
        if key in _BOOL_FIELDS:
            if isinstance(value, bool):
                merged[key] = value
            elif isinstance(value, (int, str)):
                merged[key] = str(value).strip().lower() in {"1", "true", "yes", "on"}
            continue
        if key in _ENUMS:
            text = str(value or "").strip().lower()
            if text in _ENUMS[key]:
                merged[key] = text
            continue
        if key in _INT_RANGES:
            low, high = _INT_RANGES[key]
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            merged[key] = max(low, min(high, number))
            continue
        if key == "client_match":
            text = str(value or "").strip()
            if text:
                merged[key] = text
            continue
        merged[key] = value
    if merged.get("mode") not in VALID_MODES:
        merged["mode"] = DEFAULT_SETTINGS["mode"]
    return merged


def _clean_payload(kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """去掉 SDK 注入的内部字段（以 _ 开头），比如 _ctx。"""
    return {k: v for k, v in kwargs.items() if not str(k).startswith("_")}


@neko_plugin
class StartMenuDockPlugin(NekoPluginBase):
    """开始菜单停靠插件。

    职责边界：
    - 持有 DockService（后台线程），启动/停止它；
    - 把服务状态打包成 UI 可读的 dict；
    - 接收面板与模型发来的命令，转成服务调用。
    不直接操作窗口，不直接写 Win32 代码。
    """

    name = "startmenu_dock"

    def __init__(self, ctx: Any) -> None:
        super().__init__(ctx)
        _probe("plugin-constructed")
        self._service: DockService | None = None
        self._child: "subprocess.Popen[bytes] | None" = None
        self._settings: dict[str, Any] = self._read_settings_cached()
        self._last_error: str | None = None
        self._lock = threading.RLock()
        self._boot_thread: threading.Thread | None = None
        self._shutting_down = threading.Event()
        # 文件日志可能触发杀软扫描或创建目录，不能占住插件构造的 10 秒预算。
        # 留到 startup 返回后的独立后台线程里再启用。
        self.logger = log

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    @lifecycle(id="startup")
    async def startup(self, **_: object):
        """立刻完成启动握手，配置读取和停靠服务全部移到后台。

        2026-12-12：游戏这边只给插件 10 秒启动窗口（``startup timed out after
        10.0s``），超时就把插件整个进程关掉。而这台机器上宿主 exe 冷启动 +
        WebView2 初始化就得十几秒，同步起服务必然超时（实测：连官方自带的
        web_search 都超时）。所以这里只读配置、立刻返回，服务丢到后台线程里
        慢慢起——坞晚几秒出来没关系，插件进程不能被杀。
        """
        _probe("startup-body-entered")
        self._shutting_down.clear()
        # host 在构造插件前已把有效配置注入 ctx；这里只读内存快照，不发 RPC。
        self._settings = self._read_settings_cached()
        self._apply_debug_log_flag()
        if self._settings.get("enabled") and (
            self._boot_thread is None or not self._boot_thread.is_alive()
        ):
            # child_runner 用 asyncio.run(startup()) 跑启动；函数返回后那个临时
            # loop 会被关闭，create_task 出来的后台任务也会被取消。因此必须用
            # 独立守护线程 + 自己的 loop，才能活过启动握手。
            self._boot_thread = threading.Thread(
                target=self._boot_worker,
                name="startmenu-dock-boot",
                daemon=True,
            )
            self._boot_thread.start()
        else:
            self.logger.info("[startmenu_dock] enabled=false，不启动停靠服务")
        return Ok(
            {
                "status": "ready",
                "enabled": bool(self._settings.get("enabled")),
                "mode": self._settings.get("mode"),
            }
        )

    @lifecycle(id="shutdown")
    async def shutdown(self, **_: object):
        """停掉线程，按 restore_on_shutdown 决定是否把窗口放回原位。"""
        self._shutting_down.set()
        # stop 会 join 后台线程，放到线程里跑，别卡事件循环
        await asyncio.to_thread(self._stop_service)
        return Ok({"status": "stopped"})

    @lifecycle(id="config_change")
    async def config_change(self, **_kwargs: object):
        """配置变更后热重启服务，避免用户改一个参数就要重启客户端。"""
        new_settings = await self._read_settings()
        old_enabled = bool(self._settings.get("enabled"))
        restart_needed = old_enabled != bool(new_settings.get("enabled"))

        self._settings = new_settings
        self._apply_debug_log_flag()

        if restart_needed:
            await asyncio.to_thread(self._stop_service)
            if new_settings.get("enabled"):
                # _stop_service 会置停止标记；配置热重启不是关机，先清掉再起。
                self._shutting_down.clear()
                self._start_service()
        else:
            self._apply_settings_live(new_settings)

        return Ok({"status": "reloaded", "mode": self._settings.get("mode")})

    # ------------------------------------------------------------------
    # 面板 / 模型可调用的入口
    # ------------------------------------------------------------------
    @plugin_entry(
        id="dock_status",
        name=tr("entry.status.name", default="查看停靠状态"),
        description=tr(
            "entry.status.description",
            default=(
                "查看开始菜单停靠插件当前状态：是否在停靠、是否找到开始菜单窗口、"
                "是否找到客户端窗口、当前模式。用户问“现在贴着没有 / 找到了吗”时调用。"
            ),
        ),
        input_schema={"type": "object", "properties": {}},
    )
    async def dock_status(self, **_: object):
        return Ok(self._snapshot())

    @ui.action(
        id="dock_set_mode",
        label=tr("ui.set_mode.label", default="切换模式"),
        icon="📌",
        group="mode",
        order=10,
        refresh_context=True,
    )
    @plugin_entry(
        id="dock_set_mode",
        name=tr("entry.set_mode.name", default="切换停靠模式"),
        description=tr(
            "entry.set_mode.description",
            default=(
                "切换猫娘客户端与开始菜单的关系。docked=贴在开始菜单右侧并跟随；"
                "detached=脱离成独立窗口，不再跟随；hidden=收起客户端窗口。"
                "用户说“拆下来 / 合回去 / 贴上去 / 收起来”时调用。"
            ),
        ),
        input_schema={
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["docked", "detached", "hidden"],
                    "description": "docked 停靠跟随；detached 独立窗口；hidden 隐藏窗口。",
                }
            },
            "required": ["mode"],
        },
    )
    async def dock_set_mode(self, mode: str = "docked", **_: object):
        normalized = str(mode or "").strip().lower()
        if normalized not in VALID_MODES:
            return Err(
                SdkError(
                    self._t("errors.bad_mode", default="模式只能是 docked、detached 或 hidden。")
                )
            )

        settings = dict(self._settings)
        settings["mode"] = normalized
        self._settings = settings

        service = self._service
        if service is None:
            # 服务没起来（enabled=false 或启动失败）：记下模式，下次启动生效
            try:
                await self._persist_settings({"mode": normalized})
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("[startmenu_dock] 保存 mode 失败: %s", exc)
            return Err(
                SdkError(
                    self._t(
                        "errors.service_not_running",
                        default="停靠服务没有在运行，请先启用插件。",
                    )
                )
            )

        try:
            await asyncio.to_thread(service.set_mode, normalized)
            await self._persist_settings({"mode": normalized})
        except ValueError as exc:
            return Err(SdkError(str(exc)))
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.logger.exception("[startmenu_dock] 切换模式失败")
            return Err(
                SdkError(
                    self._t("errors.switch_mode_failed", default="切换停靠模式失败。") + f" ({exc})"
                )
            )

        payload = self._snapshot()
        payload["status"] = "ready"
        payload["mode"] = normalized
        payload["message"] = self._t("messages.ok", default="完成。")
        return Ok(payload)

    @ui.action(
        id="dock_recalibrate",
        label=tr("ui.recalibrate.label", default="重新识别窗口"),
        icon="🔍",
        group="mode",
        order=20,
        refresh_context=True,
    )
    @plugin_entry(
        id="dock_recalibrate",
        name=tr("entry.recalibrate.name", default="重新识别窗口"),
        description=tr(
            "entry.recalibrate.description",
            default=(
                "重新查找开始菜单窗口与客户端窗口并重新贴合。"
                "用户说“没贴上 / 位置歪了 / 重新贴一下”时调用。"
            ),
        ),
        input_schema={"type": "object", "properties": {}},
    )
    async def dock_recalibrate(self, **_: object):
        service = self._service
        if service is None:
            return Err(
                SdkError(
                    self._t(
                        "errors.service_not_running",
                        default="停靠服务没有在运行，请先启用插件。",
                    )
                )
            )
        try:
            await asyncio.to_thread(service.recalibrate)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.logger.exception("[startmenu_dock] 重新识别窗口失败")
            return Err(SdkError(f"{exc}"))

        payload = self._snapshot()
        payload["status"] = "ready"
        if not payload.get("client_found"):
            payload["message"] = self._t(
                "errors.no_client", default="没有找到猫娘客户端窗口。"
            )
        else:
            payload["message"] = self._t("messages.ok", default="完成。")
        return Ok(payload)

    @ui.action(
        id="dock_save_settings",
        label=tr("ui.save_settings.label", default="保存设置"),
        icon="💾",
        tone="success",
        group="settings",
        order=30,
        refresh_context=True,
    )
    @plugin_entry(
        id="dock_save_settings",
        name=tr("entry.save_settings.name", default="保存停靠设置"),
        description=tr(
            "entry.save_settings.description",
            default=(
                "保存面板上的停靠参数（贴边间隙、对齐方式、高度模式、脱离阈值、"
                "是否随开始菜单隐藏、是否调试日志）。只由设置面板调用。"
            ),
        ),
        input_schema={
            "type": "object",
            "properties": {
                "gap_px": {"type": "integer", "minimum": 0, "maximum": 400},
                "align": {"type": "string", "enum": ["top", "bottom", "stretch"]},
                "height_mode": {"type": "string", "enum": ["match", "fixed"]},
                "fixed_height": {"type": "integer", "minimum": 200, "maximum": 2000},
                "detach_threshold_px": {"type": "integer", "minimum": 0, "maximum": 200},
                "hide_with_menu": {"type": "boolean"},
                "debug_log": {"type": "boolean"},
            },
        },
    )
    async def dock_save_settings(self, **kwargs: Any):
        payload = _clean_payload(kwargs)
        updates = {k: v for k, v in payload.items() if k in PANEL_EDITABLE_FIELDS}
        if not updates:
            return Err(
                SdkError(self._t("errors.no_valid_settings", default="没有可保存的设置项。"))
            )

        # 先逐项校验"用户给的值本身"是否在合法范围内（越界就报错，不偷偷改成边界值），
        # 再合并进现有配置。
        for key, value in updates.items():
            single = _coerce_settings({**DEFAULT_SETTINGS, key: value})[key]
            if single != value and not (isinstance(value, bool) and single is value):
                return Err(
                    SdkError(
                        self._t("errors.invalid_value", default="设置值不合法。")
                        + f" ({key}={value!r})"
                    )
                )

        candidate = _coerce_settings({**self._settings, **updates})

        self._settings = candidate
        try:
            await self._persist_settings(updates)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[startmenu_dock] 持久化设置失败: %s", exc)
            return Err(
                SdkError(
                    self._t("errors.save_failed", default="保存设置失败。") + f" ({exc})"
                )
            )

        self._apply_settings_live(candidate)
        self._apply_debug_log_flag()

        snapshot = self._snapshot()
        snapshot["status"] = "ready"
        snapshot["summary"] = self._t("messages.settings_saved", default="设置已保存。")
        snapshot["message"] = snapshot["summary"]
        snapshot["settings"] = self._public_settings()
        return Ok(snapshot)

    @ui.action(
        id="dock_calibrate",
        label=tr("ui.calibrate.label", default="校准菜单尺寸"),
        icon="📐",
        group="settings",
        order=40,
        refresh_context=False,
    )
    @plugin_entry(
        id="dock_calibrate",
        name=tr("entry.calibrate.name", default="校准菜单尺寸"),
        description=tr(
            "entry.calibrate.description",
            default=(
                "读取当前生效的开始菜单宽度 / 高度 / 顶部位置，供面板校准使用。"
                "磁贴列数变化后菜单会变宽，用户可据此修改菜单宽度。"
            ),
        ),
        input_schema={
            "type": "object",
            "properties": {
                "menu_width_px": {"type": "integer", "minimum": 300, "maximum": 1920},
                "menu_height_px": {"type": "integer", "minimum": 300, "maximum": 1080},
                "menu_top_px": {"type": "integer", "minimum": 0, "maximum": 1080},
                "tiles_right_px": {"type": "integer", "minimum": 100, "maximum": 1920},
            },
        },
    )
    async def dock_calibrate(self, **kwargs: Any):
        updates = {
            k: v
            for k, v in _clean_payload(kwargs).items()
            if k in {"menu_width_px", "menu_height_px", "menu_top_px", "tiles_right_px"}
        }
        if not updates:
            current = self._public_settings()
            return Ok(
                {
                    "status": "ready",
                    "measured": {
                        "menu_width_px": current["menu_width_px"],
                        "menu_height_px": current["menu_height_px"],
                        "menu_top_px": current["menu_top_px"],
                        "tiles_right_px": current["tiles_right_px"],
                    },
                    "message": self._t(
                        "messages.calibrate_manual",
                        default="当前是手动校准：按截图上量到的数值填写。",
                    ),
                }
            )

        candidate = _coerce_settings({**self._settings, **updates})
        self._settings = candidate
        try:
            await self._persist_settings(updates)
        except Exception as exc:  # noqa: BLE001
            return Err(SdkError(f"{exc}"))
        self._apply_settings_live(candidate)
        return Ok(
            {
                "status": "ready",
                "measured": {
                    "menu_width_px": candidate["menu_width_px"],
                    "menu_height_px": candidate["menu_height_px"],
                    "menu_top_px": candidate["menu_top_px"],
                    "tiles_right_px": candidate["tiles_right_px"],
                },
                "message": self._t("messages.settings_saved", default="设置已保存。"),
            }
        )

    # ------------------------------------------------------------------
    # 面板上下文
    # ------------------------------------------------------------------
    @ui.context(id="dashboard", title=tr("panel.title", default="开始菜单猫娘坞"))
    async def get_dock_ui_context(self) -> dict[str, Any]:
        state = self._snapshot()
        state["settings"] = self._public_settings()
        state["detach_allowed"] = bool(self._settings.get("enable_detach"))
        state["platform_ok"] = os.name == "nt"
        state["message"] = self._last_error
        return state

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _t(self, key: str, default: str | None = None, **kwargs: Any) -> str:
        """文案：优先 SDK 的 self.i18n，失败再用 tr()。"""
        try:
            text = self.i18n.t(key, default=default, **kwargs)
            if text:
                return str(text)
        except Exception:  # noqa: BLE001
            pass
        try:
            return str(tr(key, default=default, **kwargs)) if default else str(tr(key, **kwargs))
        except Exception:  # noqa: BLE001
            return default if default is not None else key

    def _read_settings_cached(self) -> dict[str, Any]:
        """只读 ctx 里的有效配置快照，不做 RPC、不读盘。"""
        getter = getattr(self.ctx, "get_effective_config_copy", None)
        if not callable(getter):
            return _coerce_settings(None)
        try:
            dumped = getter()
            if isinstance(dumped, dict):
                section = dumped.get(CONFIG_SECTION)
                if isinstance(section, dict):
                    return _coerce_settings(section)
        except Exception:  # noqa: BLE001 - 老宿主没有快照接口就继续用默认值
            pass
        return _coerce_settings(None)

    def _enable_file_logging_safely(self) -> None:
        """文件日志只在后台启用，避免构造插件时被磁盘/杀软拖住。"""
        try:
            self.file_logger = self.enable_file_logging(log_level="INFO")
            self.logger = self.file_logger
            self._apply_debug_log_flag()
        except Exception:  # noqa: BLE001 - 某些宿主版本没有文件日志
            self.logger = log

    def _boot_worker(self) -> None:
        """独立线程入口；不能把后台任务挂在 startup 的临时事件循环上。"""
        try:
            asyncio.run(self._boot_async())
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.logger.exception("[startmenu_dock] 后台线程异常退出")

    async def _boot_async(self) -> None:
        """startup 返回后才读配置；读配置期间不阻塞 SDK 启动握手。"""
        try:
            # 文件日志可能涉及磁盘/杀软，放到线程里，避免阻塞插件事件循环。
            await asyncio.to_thread(self._enable_file_logging_safely)
            fresh = await self._read_settings()
            if self._shutting_down.is_set():
                return
            self._settings = fresh
            self._apply_debug_log_flag()
            self._boot_note(
                "后台启动 enabled=%s runner=%s python=%s"
                % (self._settings.get("enabled"), self._runner_dir(), self._find_python() or "无")
            )
            if not self._settings.get("enabled"):
                self.logger.info("[startmenu_dock] enabled=false，不启动停靠服务")
                return
            # 已经在独立后台线程里，直接走服务启动，不再叠一层线程。
            self._boot_service_safely()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.logger.exception("[startmenu_dock] 后台初始化失败")

    async def _read_settings(self) -> dict[str, Any]:
        """读取 [startmenu_dock] 配置，缺失字段回落到 DEFAULT_SETTINGS。"""
        raw: Mapping[str, Any] | None = None
        try:
            dumped = await self.config.dump(timeout=5.0)
            if isinstance(dumped, dict):
                section = dumped.get(CONFIG_SECTION)
                if isinstance(section, dict):
                    raw = section
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[startmenu_dock] 读取配置失败，使用默认值: %s", exc)
        return _coerce_settings(raw)

    async def _persist_settings(self, updates: Mapping[str, Any]) -> None:
        """写回 plugin.toml 的 [startmenu_dock] 段。"""
        if not updates:
            return
        await self.config.update({CONFIG_SECTION: dict(updates)})

    def _public_settings(self) -> dict[str, Any]:
        """面板可读的配置（不含任何敏感/内部字段，这里其实全是非敏感的）。"""
        return {key: self._settings.get(key, DEFAULT_SETTINGS[key]) for key in DEFAULT_SETTINGS}

    def _apply_settings_live(self, settings: Mapping[str, Any]) -> None:
        service = self._service
        if service is None:
            return
        try:
            service.apply_settings(dict(settings))
        except Exception:  # noqa: BLE001
            self.logger.exception("[startmenu_dock] 热更新设置失败")

    def _apply_debug_log_flag(self) -> None:
        level = logging.DEBUG if self._settings.get("debug_log") else logging.INFO
        for target in (self.logger, log):
            try:
                target.setLevel(level)
            except Exception:  # noqa: BLE001
                pass

    def _boot_service_safely(self) -> None:
        """后台线程入口：任何异常都记下来，绝不让它冒到进程顶层。"""
        if self._shutting_down.is_set():
            return
        try:
            self._start_service()
            self._boot_note("服务启动流程结束 child_alive=%s" % self._child_alive())
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self._boot_note("服务启动异常 %s: %s" % (type(exc).__name__, exc))
            self.logger.exception("[startmenu_dock] 后台启动坞失败")

    def _start_service(self) -> None:
        """起坞。

        2026-12-12 起改成「优先拉起独立进程」：
        插件进程是游戏那个 223MB 的冻结 exe，坞核心却要 Python + 一个常驻的
        WebView2 宿主，塞在插件进程里既容易超时（游戏只等 10 秒）又会被游戏
        退出带死。所以默认由插件 spawn 一份 ``runner/neko_dock.py``，
        坞自己独立活着；跑到进程内只是「runner 找不到」时的退路。
        """
        if self._shutting_down.is_set():
            return
        if self._start_runner_process():
            return
        if self._shutting_down.is_set():
            return
        if not _load_dock_core():
            self._last_error = "dock core 导入失败，坞没起来"
            self.logger.exception("[startmenu_dock] 导入 dock 核心失败")
            return
        if self._shutting_down.is_set():
            return
        with self._lock:
            if self._service is not None:
                return
            try:
                # shutdown 可能刚好在 import 期间把事件置位；start 前再查一次，
                # 否则 _stop_service 已经读过 _service=None，会留下孤儿服务。
                if self._shutting_down.is_set():
                    return
                service = DockService(
                    settings=dict(self._settings),
                    on_state=self._on_state_changed,
                    logger=self.logger,
                )
                # v0.2.0 A 路线：壳窗口启动器由插件构造后注入。
                # shell/ 在仓库根（与本包同级），加载失败只退回官方面板模式。
                service.set_shell_launcher(self._build_shell_launcher())
                service.start()
                self._service = service
                self._last_error = None
            except Exception as exc:  # 独立进程里宁可降级也不要崩
                self._last_error = f"{type(exc).__name__}: {exc}"
                self.logger.exception("[startmenu_dock] 启动停靠服务失败")
                self._service = None

    def _boot_note(self, text: str) -> None:
        """往 runner/logs/plugin_boot.log 写一行"面包屑"。

        插件进程是游戏那个冻结 exe 的子进程，崩溃时游戏只记一句
        ``start_plugin failed``，看不到任何堆栈。启动链路上每过一步就留个记号，
        出问题时一眼能看出停在哪。
        """
        try:
            log_dir = os.path.join(self._runner_dir(), "logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "plugin_boot.log"), "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), text))
        except Exception:  # noqa: BLE001
            pass

    def _host_cfg(self) -> dict[str, Any]:
        host = self._settings.get("host")
        return dict(host) if isinstance(host, dict) else {}

    def _runner_dir(self) -> str:
        """坞运行体所在目录。

        2026-12-12：一开始把它塞在插件目录里（``plugins/startmenu_dock/runner``），
        结果插件加载时要连它一起扫，耗时从 17s 涨到超时，游戏直接判
        ``start_plugin failed``。所以移到插件目录外面，插件只管"拉起来"。
        """
        configured = str(self._host_cfg().get("runner_dir") or "").strip()
        if configured:
            return configured
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "NekoDockHost", "runner")

    def _find_python(self) -> str:
        """找一个能跑 runner 的 Python。插件进程的 sys.executable 是游戏本体，不能用。"""
        candidates: list[str] = []
        configured = str(self._host_cfg().get("python") or "").strip()
        if configured:
            candidates.append(configured)
        local = os.environ.get("LOCALAPPDATA") or ""
        if local:
            candidates.append(os.path.join(local, "Python", "bin", "python.exe"))
            candidates.append(os.path.join(local, "Programs", "Python", "Python314", "python.exe"))
        for name in ("python.exe", "python3.exe"):
            hit = shutil.which(name)
            if hit:
                candidates.append(hit)
        for path in candidates:
            try:
                if path and os.path.isfile(path):
                    return path
            except OSError:
                continue
        return ""

    def _start_runner_process(self) -> bool:
        if self._shutting_down.is_set():
            return False
        runner = self._runner_dir()
        script = os.path.join(runner, "neko_dock.py")
        python = self._find_python()
        if not python or not os.path.isfile(script):
            self.logger.warning(
                "[startmenu_dock] 拉起独立坞失败（python=%s script=%s），退回进程内模式",
                python or "未找到", script,
            )
            return False
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        try:
            if self._shutting_down.is_set():
                return False
            proc = subprocess.Popen(
                [python, script],
                cwd=runner,
                creationflags=flags,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.logger.exception("[startmenu_dock] 拉起独立坞进程失败")
            return False
        with self._lock:
            if self._shutting_down.is_set():
                # shutdown 可能发生在 Popen 返回瞬间；不能把进程留成孤儿。
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:  # noqa: BLE001
                        pass
                return False
            self._child = proc
            self._last_error = None
        self.logger.info(
            "[startmenu_dock] 独立坞已拉起 pid=%s python=%s", proc.pid, python
        )
        return True

    def _child_alive(self) -> bool:
        child = self._child
        return child is not None and child.poll() is None

    def _build_shell_launcher(self) -> Any:
        """构造壳窗口启动器；``shell.enabled`` 为假或加载失败时返回 None。"""
        shell = self._settings.get("shell")
        if not isinstance(shell, dict) or not shell.get("enabled", True):
            self.logger.info("[startmenu_dock] shell.enabled=false，沿用官方面板模式")
            return None
        try:
            parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if parent not in sys.path:
                sys.path.insert(0, parent)
            from shell.launcher import EdgeLauncher  # noqa: WPS433 - 延迟导入

            launcher = EdgeLauncher(self._settings, install_dir=parent)
            self.logger.info("[startmenu_dock] 壳模式：浏览器=%s",
                             launcher.detect_browser() or "（未找到，稍后回退官方面板）")
            return launcher
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[startmenu_dock] 加载 shell/launcher.py 失败，退回官方面板模式：%s", exc)
            return None

    def _stop_service(self) -> None:
        self._shutting_down.set()
        thread = self._boot_thread
        self._boot_thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=10.0)
        # 先收独立坞：写停止标记让它自己把面板放回去再退，超时再硬杀
        with self._lock:
            child = self._child
            self._child = None
        if child is not None and child.poll() is None:
            try:
                flag = os.path.join(self._runner_dir(), "run", "stop.flag")
                os.makedirs(os.path.dirname(flag), exist_ok=True)
                with open(flag, "w", encoding="utf-8") as fh:
                    fh.write("stop")
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline and child.poll() is None:
                    time.sleep(0.2)
                if child.poll() is None:
                    self.logger.warning("[startmenu_dock] 坞进程没按时退出，强制结束")
                    child.terminate()
            except Exception:  # noqa: BLE001
                self.logger.exception("[startmenu_dock] 停止独立坞失败")

        with self._lock:
            service = self._service
            self._service = None
        if service is None:
            return
        try:
            service.stop(restore=bool(self._settings.get("restore_on_shutdown", True)))
        except Exception:  # noqa: BLE001
            self.logger.exception("[startmenu_dock] 停止停靠服务失败")

    def _on_state_changed(self, state: Any) -> None:
        """服务回调：后台线程触发，这里只把快照缓存下来。

        面板每次 ``props.api.refresh()`` 会走 ``get_dock_ui_context`` 拉最新状态，
        所以这里不需要（也不应该）每 120ms 往事件循环里塞一次状态推送。
        """
        try:
            if self._settings.get("debug_log"):
                self.logger.debug("[startmenu_dock] state: %s", state.to_dict())
        except Exception:  # noqa: BLE001
            pass

    def _snapshot(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "enabled": bool(self._settings.get("enabled")),
            "mode": self._settings.get("mode"),
            "running": self._service is not None or self._child_alive(),
            "error": self._last_error,
            "platform": "win32",
            "platform_ok": os.name == "nt",
            "start_menu_found": False,
            "start_menu_visible": False,
            "client_found": False,
            "client_rect": None,
            "target_rect": None,
            "last_action": "idle",
            "ticks": 0,
            "phase": "idle",
            "client_count": 0,
            "foreground_exe": "",
            "shell_active": False,
            "shell_hwnd": 0,
            "shell_pid": 0,
            "shell_browser": "",
            "shell_url": "",
            "shell_restarts": 0,
            "official_hidden": False,
        }
        service = self._service
        if service is not None:
            try:
                base.update(service.snapshot())
            except Exception as exc:  # noqa: BLE001
                base["error"] = f"{type(exc).__name__}: {exc}"
            try:
                base["shell"] = service.shell_status()
            except Exception:  # noqa: BLE001 - 老服务对象没有这个方法也不能崩
                pass
        else:
            base["phase"] = "stopped"
        return base
