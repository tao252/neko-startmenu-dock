"""开始菜单猫娘坞 —— 独立宿主（不依赖 N.E.K.O. 插件系统）。

用途：当客户端的插件运行时拉不起子进程时，直接用系统 Python 跑同一套
``dock/`` 核心，把 N.E.K.O. 的对话框面板贴到 Win10 开始菜单的磁贴右侧。

只用标准库 + ctypes，不注入、不装钩子、不写注册表。

目录约定：
    standalone/
        neko_dock.py      本文件
        config.json       行为参数（与插件 plugin.toml 的 [startmenu_dock] 同结构）
        run/              pid、停止标记、状态快照
        logs/             运行日志

退出方式：双击「停止猫娘坞.bat」，或往 run/stop.flag 写文件，或 Ctrl+C。
退出时会把面板放回接管前的位置。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(BASE_DIR)                       # ...\猫娘计划插件
DOCK_PKG_PARENT = os.path.join(REPO_DIR, "startmenu_dock")  # dock/ 的上一级
RUN_DIR = os.path.join(BASE_DIR, "run")
LOG_DIR = os.path.join(BASE_DIR, "logs")
# NEKO_DOCK_CONFIG 只给测试/试跑用：临时换一份配置，不动 standalone/config.json
CONFIG_PATH = os.environ.get("NEKO_DOCK_CONFIG") or os.path.join(BASE_DIR, "config.json")
PID_PATH = os.path.join(RUN_DIR, "dock.pid")
STOP_FLAG = os.path.join(RUN_DIR, "stop.flag")
STATE_PATH = os.path.join(RUN_DIR, "state.json")

DEFAULT_SETTINGS = {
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
    # keep=保持客户端原宽；fill=把右侧补到开始菜单右边缘（零缝隙）
    "width_mode": "keep",
    # match=保持客户端原高；fill=撑满菜单顶边到底边；fixed=用 fixed_height
    "height_mode": "fill",
    "fixed_height": 720,
    "poll_ms": 120,
    "detach_threshold_px": 24,
    "hide_with_menu": True,
    "restore_on_shutdown": True,
    "debug_log": True,
    # v0.3.0 B 路线：自建 WebView2 宿主（原来是漏了这一段，导致配置里的 host 整段被白名单丢掉）
    "host": {
        "enabled": True,
        "exe": "",
        "data_dir": "",
        "provider_dir": "",
        "provider": "neko",
        "scale": 1.0,
        "max_restarts": 3,
    },
    # v0.2.0 A 路线：用 Edge --app 壳窗口当面板，官方对话窗全程隐藏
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

MUTEX_NAME = "Local\\NekoStartMenuDock_Singleton"


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------
def ensure_dirs() -> None:
    for path in (RUN_DIR, LOG_DIR):
        os.makedirs(path, exist_ok=True)


def setup_logging(verbose: bool) -> logging.Logger:
    logger = logging.getLogger("neko_dock")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")
    fh = RotatingFileHandler(
        os.path.join(LOG_DIR, "dock.log"),
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    if sys.stdout is not None:            # 用 pythonw 起的时候没有控制台
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def load_settings() -> dict:
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(DEFAULT_SETTINGS, fh, ensure_ascii=False, indent=2)
        return dict(DEFAULT_SETTINGS)

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return dict(DEFAULT_SETTINGS)

    merged = dict(DEFAULT_SETTINGS)
    merged.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
    return merged


def acquire_single_instance():
    """用命名互斥体挡住重复启动；返回句柄，失败返回 None。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def write_state(state: dict) -> None:
    tmp = STATE_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass


def _build_shell_launcher(settings: dict, log) -> object | None:
    """构造 v0.2 的 Edge 壳启动器（兜底用）。失败返回 None。"""
    if not isinstance(settings.get("shell"), dict) or not settings["shell"].get("enabled", True):
        return None
    if REPO_DIR not in sys.path:
        sys.path.insert(0, REPO_DIR)
    try:
        from shell.launcher import EdgeLauncher  # noqa: WPS433

        launcher = EdgeLauncher(settings, install_dir=REPO_DIR)
        log.info("Edge 壳兜底：浏览器=%s 页面=%s",
                 launcher.detect_browser() or "（没找到，稍后回退官方面板）", launcher.page)
        return launcher
    except Exception as exc:  # noqa: BLE001
        log.exception("加载 shell/launcher.py 失败，退回官方面板模式：%s", exc)
        return None


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------
def main() -> int:
    ensure_dirs()

    settings = load_settings()
    log = setup_logging(bool(settings.get("debug_log", True)))

    if not os.path.isdir(DOCK_PKG_PARENT):
        log.error("找不到dock核心目录：%s", DOCK_PKG_PARENT)
        return 2

    if DOCK_PKG_PARENT not in sys.path:
        sys.path.insert(0, DOCK_PKG_PARENT)

    try:
        from dock.service import DockService  # noqa: WPS433 - 延迟导入，先配好日志
    except Exception as exc:  # noqa: BLE001
        log.exception("导入 dock 核心失败：%s", exc)
        return 3

    mutex = acquire_single_instance()
    if mutex is None:
        log.warning("已经有一个猫娘坞在跑，本次启动退出")
        return 0

    # 清掉上一次残留
    if os.path.exists(STOP_FLAG):
        os.remove(STOP_FLAG)
    with open(PID_PATH, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))

    last_write = 0.0

    def on_state(state) -> None:
        nonlocal last_write
        now = time.monotonic()
        if now - last_write < 0.4:
            return
        last_write = now
        write_state(state.to_dict())

    service = DockService(settings=settings, on_state=on_state, logger=log)

    # v0.3.0：优先用 WebView2 宿主（host/NekoDockHost.exe）；起不来再回退 v0.2 的 Edge 壳
    host_client = None
    host_ready = False
    host_cfg = settings.get("host") if isinstance(settings.get("host"), dict) else {}
    if host_cfg.get("enabled", True):
        if REPO_DIR not in sys.path:
            sys.path.insert(0, REPO_DIR)
        if DOCK_PKG_PARENT not in sys.path:
            sys.path.insert(0, DOCK_PKG_PARENT)
        try:
            from dock.host import HostClient  # noqa: WPS433

            exe = str(host_cfg.get("exe") or "") or os.path.join(REPO_DIR, "dist", "NekoDockHost.exe")
            provider_dir = str(host_cfg.get("provider_dir") or "") or os.path.join(
                BASE_DIR, "providers")
            settings_path = str(host_cfg.get("host_settings") or "") or os.path.join(
                RUN_DIR, "host_settings.json")
            # 宿主数据目录由 Python 侧建好再传：宿主在启动阶段做文件探测会被杀软拖死
            data_dir = str(host_cfg.get("data_dir") or "") or os.path.join(RUN_DIR, "host_data")
            os.makedirs(os.path.join(data_dir, "profiles"), exist_ok=True)
            os.makedirs(os.path.join(data_dir, "icons"), exist_ok=True)

            # 事件日志按类型限流：nav_done 这类高频事件不刷屏
            _evt_last: dict = {}

            def _log_event(evt: dict) -> None:
                name = str(evt.get("evt") or "")
                now = time.monotonic()
                if name in ("nav_done", "permission"):
                    if now - _evt_last.get(name, 0.0) < 5.0:
                        return
                    _evt_last[name] = now
                log.info("host 事件：%s", evt)

            host_client = HostClient(
                host_exe=exe,
                provider_dir=provider_dir,
                settings_path=settings_path,
                on_event=_log_event,
                logger=log,
                scale=float(host_cfg.get("scale") or 1.0),
                max_starts=int(host_cfg.get("max_restarts") or 3),
                data_dir=data_dir,
            )
            if os.path.isfile(exe):
                service.set_host_client(host_client, str(host_cfg.get("provider") or "neko"))
                service.set_shell_launcher(_build_shell_launcher(settings, log))
                host_ready = True
                log.info("宿主模式：exe=%s providers=%s", exe, provider_dir)
            else:
                log.warning("没找到 %s，回退 Edge 壳模式", exe)
                host_client = None
        except Exception as exc:  # noqa: BLE001
            log.exception("加载 dock.host 失败，回退 Edge 壳模式：%s", exc)
            host_client = None

    # v0.2.0 A 路线：Edge 壳窗口启动器（宿主起不来时的兜底，不许删）
    shell_ready = False
    if not host_ready:
        shell_ready = _build_shell_launcher(settings, log) is not None
        service.set_shell_launcher(_build_shell_launcher(settings, log))

    log.info(
        "启动：client_match=%s mode=%s 磁贴右边界=%dpx 菜单=%dx%d@top%d 宿主=%s 壳兜底=%s",
        settings["client_match"],
        settings["mode"],
        settings["tiles_right_px"],
        settings["menu_width_px"],
        settings["menu_height_px"],
        settings["menu_top_px"],
        "开" if host_ready else "关",
        "开" if (shell_ready or host_ready) else "关",
    )
    service.start()

    if not host_ready and not shell_ready and not service.snapshot().get("client_found"):
        log.warning("暂时没找到客户端窗口，会在后台持续重试（先启动 N.E.K.O. 也行）")

    exit_code = 0
    try:
        while True:
            time.sleep(0.5)
            if os.path.exists(STOP_FLAG):
                log.info("收到停止标记，准备退出")
                break
    except KeyboardInterrupt:
        log.info("Ctrl+C，准备退出")
    except Exception as exc:  # noqa: BLE001
        log.exception("主循环异常：%s", exc)
        exit_code = 1
    finally:
        try:
            service.stop(restore=bool(settings.get("restore_on_shutdown", True)))
        except Exception:  # noqa: BLE001
            log.exception("停止停靠服务时出错")
        if host_client is not None:
            try:
                host_client.stop()
            except Exception:  # noqa: BLE001
                log.debug("关闭宿主失败", exc_info=True)
        for path in (PID_PATH, STOP_FLAG):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
        # 不把宿主的"上次浏览状态"留在 run 目录里：否则下次启动它可能自己挑 provider
        try:
            hs = os.path.join(RUN_DIR, "host_settings.json")
            if os.path.exists(hs):
                os.remove(hs)
        except Exception:
            pass
        log.info("已退出")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())