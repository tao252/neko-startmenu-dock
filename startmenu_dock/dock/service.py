"""停靠服务：后台线程 + 状态机。

线程模型
--------
DockService 自己起一个普通 ``threading.Thread``，每 ``poll_ms`` 毫秒检查一次；
所有 Win32 调用都在这个线程里，绝不占用插件的事件循环。

状态机（实测定稿，2026-12-02）
------------------------------
::

    DISABLED ──启用──> DETACHED <──拖离/点“拆下来”── DOCKED
                          │                            │
                          └────拖到贴边/点“合回去”─────>┘
    DOCKED ──菜单关闭 + 前台是客户端──> INTERACT（原位保留）
    DOCKED ──菜单关闭 + 前台不是客户端──> HIDDEN_MENU_CLOSED（隐藏）
    INTERACT ──再按 Win / 前台切走──> DOCKED 或 HIDDEN_MENU_CLOSED

规则要点：
1. 只在“状态真正变化”时调用 SetWindowPos/ShowWindow，避免每帧移动导致
   Electron 客户端抖动、抢焦点或闪烁。
2. 任何一次移动都用 ``SWP_NOACTIVATE | SWP_NOZORDER``，绝不抢焦点。
3. 找不到开始菜单或客户端窗口时不做任何窗口操作，只更新状态并记一次日志
   （日志限流，不每 120ms 刷一行）。
4. 用户拖走窗口即自动切 DETACHED（前提 ``enable_detach=true``）；拖回距目标位
   <= detach_threshold_px 自动切 DOCKED。判定用 geometry.is_near。
5. **不要假定窗口尺寸**：实测用户会把 490×920 拖成 350×630。每轮先读当前
   rect，宽度原样保留，超过菜单右边缘就截断。
6. Win10 开始菜单是模态的，点面板必然导致菜单收起 —— 这不是 bug，别去拦截。
   靠「菜单关闭后的前台进程」分流：是 N.E.K.O 就保持原位（状态 INTERACT），
   否则隐藏（HIDDEN_MENU_CLOSED）。
7. 用户拖动时让路：窗口矩形在连续变化且该窗口是前台，或前台是客户端时，
   这一轮绝不 SetWindowPos，免得和用户的手抢窗口。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping

from . import winapi as win32
from .geometry import (
    ScreenContext,
    compute_target_rect,
    is_near,
    is_same_rect,
    rect_to_dict,
    resolve_menu_rect,
)
from .startmenu import (
    START_MENU_EXES,
    find_start_menu,
    foreground_owner,
    is_open,
)


class DockMode(str, Enum):
    DOCKED = "docked"
    DETACHED = "detached"
    HIDDEN = "hidden"
    # v0.2.0 A 路线：壳窗口起不来 / 被用户关掉时退回官方对话窗
    FALLBACK_OFFICIAL = "fallback_official"


VALID_MODES = {mode.value for mode in DockMode}
# 用户/面板可以主动切的模式（fallback_official 是运行期自动落到这里的状态，不给用户切）
USER_MODES = {DockMode.DOCKED.value, DockMode.DETACHED.value, DockMode.HIDDEN.value}

# last_action 的固定取值（施工单第 8 节，面板与模型都按这个判断）
ACTION_IDLE = "idle"
ACTION_DOCKED_MOVE = "docked_move"
ACTION_SHOWN = "shown"
ACTION_HIDDEN_MENU_CLOSED = "hidden_menu_closed"
ACTION_DETACHED_BY_USER = "detached_by_user"
ACTION_SNAPPED_BACK = "snapped_back"
ACTION_DEGRADED = "degraded"
ACTION_OFF_MONITOR = "off_monitor"
ACTION_FULLSCREEN_PAUSE = "fullscreen_pause"
ACTION_CLIENT_MISSING = "client_missing"
# v0.2.0：壳窗口相关的 last_action
ACTION_SHELL_STARTING = "shell_starting"
ACTION_SHELL_RESTART = "shell_restart"
ACTION_SHELL_RETRY_NEXT_MENU = "shell_retry_next_menu"
ACTION_SHELL_UNAVAILABLE = "shell_unavailable"
# v0.3.0：WebView2 宿主分支的 last_action
ACTION_HOST_STARTING = "host_starting"
ACTION_HOST_RESTARTING = "host_restarting"
ACTION_IGNORE_UNTIL_MENU = "waiting_menu"

# 去抖 / 限流参数
MENU_DEBOUNCE_TICKS = 2        # 菜单开合要连续两轮一致才切换（淡出动画）
RECT_STABLE_TICKS = 2          # 矩形连续两轮不变才算“用户松手”
RETRY_COOLDOWN_SECONDS = 2.0   # 连续失败 3 次后歇 2 秒
FAILURE_LIMIT = 3
LOG_THROTTLE_SECONDS = 10.0

# v0.2.0 壳窗口参数（施工单 §2.4）
SHELL_RESTART_GAP_SECONDS = 3.0    # 壳进程死了之后，隔多久再拉
SHELL_RESTART_MAX = 3              # 最多重启几次
SHELL_WINDOW_TIMEOUT = 8.0         # 等壳窗口出现的上限
SHELL_HIDE_THROTTLE_SECONDS = 2.0  # 维持隐藏官方对话窗的限流
SHELL_HEALTH_INTERVAL = 1.0        # 没在等窗口时，多久检查一次壳进程
SHELL_PORT_TIMEOUT = 2.0           # 探测 /chat 页能不能访问的超时
DEFAULT_SHELL_SIZE = (648, 730)    # 壳窗口默认尺寸（与菜单同宽同高）
# v0.3.0 WebView2 宿主（施工单 v2 §4）
HOST_RESTART_GAP = 3.0             # 宿主崩溃后隔多久重启
HOST_MAX_RESTARTS = 3              # 用完就回退 Edge 壳（shell/launcher.py）
HOST_PORT_RETRY = 3                # 启动瞬间读不到 port_config.json 时的重试次数
HOST_PORT_RETRY_GAP = 0.8

# 全屏/锁屏时完全不动窗口
SUSPEND_EXES = {"lockapp.exe", "logonui.exe"}


@dataclass
class DockState:
    """对外状态快照。

    字段会被 ``_snapshot`` 原样交给面板，命名不要随便改。
    """

    mode: str = DockMode.DOCKED.value
    running: bool = False
    start_menu_found: bool = False
    client_found: bool = False
    start_menu_visible: bool = False
    client_rect: dict[str, int] | None = None
    target_rect: dict[str, int] | None = None
    last_action: str = "idle"
    last_error: str | None = None
    ticks: int = 0
    # 便于排查的附加字段（不属于固定契约，面板可选使用）
    phase: str = "idle"           # idle / docked / interact / detached / hidden
    client_hwnd: int = 0
    menu_rect: dict[str, int] | None = None
    foreground_exe: str = ""
    detach_allowed: bool = False
    client_count: int = 0
    # v0.2.0 A 路线：壳窗口（Edge --app）
    shell_active: bool = False
    shell_hwnd: int = 0
    shell_pid: int = 0
    shell_browser: str = ""
    shell_url: str = ""
    shell_restarts: int = 0
    official_hidden: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DockService:
    """把开始菜单和客户端窗口绑在一起的后台服务。

    构造参数：
    - settings: 与 plugin.toml 的 [startmenu_dock] 同结构；
    - on_state: 状态变化回调（后台线程内触发，调用方负责切线程）；
    - logger: 传入插件 logger，便于统一收集。
    """

    def __init__(
        self,
        settings: dict[str, Any],
        on_state: Callable[[DockState], None] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._settings = dict(settings)
        self._on_state = on_state
        self._log = logger or logging.getLogger(__name__)

        self._state = DockState(mode=str(self._settings.get("mode", "docked")))
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self._tick_lock = threading.Lock()

        # 目标窗口：单目标 + 预留多窗口扩展位（施工单第 3 节）
        self._targets: list[int] = []
        self._client_hwnd: int = 0
        # 接管前的位置，用于 restore_on_shutdown
        self._original_rect: tuple[int, int, int, int] | None = None
        # 最近一次成功移动时写进窗口的矩形
        self._last_applied: tuple[int, int, int, int] | None = None
        # 壳窗口标题栏是否已经摘掉（只对当前这一个 hwnd 生效）
        self._shell_caption_stripped: bool = False
        # 用户拖动判定
        self._prev_rect: tuple[int, int, int, int] | None = None
        self._rect_changes: int = 0
        self._stable_ticks: int = 0
        # 菜单去抖
        self._menu_open_streak: int = 0
        self._menu_closed_streak: int = 0
        self._menu_state: bool = False
        # 我们最后一次把窗口隐藏了（用于判断“该不该还原”）
        self._hidden_by_us: bool = False
        self._visible_by_us: bool = False
        # 失败/重试与日志限流
        self._failure_count: int = 0
        self._retry_after: float = 0.0
        self._last_log_at: dict[str, float] = {}
        self._last_published: dict[str, Any] | None = None
        self._scan_tick: int = 0
        # --- v0.2.0 A 路线：壳窗口 ---------------------------------
        # 启动器由调用方注入（插件 / 独立宿主自己构造 shell.launcher.EdgeLauncher），
        # dock 包不反向 import shell，避免循环依赖，也方便单测塞假对象。
        self._shell: Any = None
        self._shell_enabled: bool = bool(self._shell_config().get("enabled", False))
        self._shell_restarts: int = 0
        self._shell_next_start_at: float = 0.0     # 为 0 表示允许立刻拉
        self._shell_wait_until: float = 0.0        # 正在等窗口的截止时刻（0 = 没在等）
        self._shell_last_health: float = 0.0
        self._official_hwnd: int = 0
        self._official_hidden: bool = False
        self._last_hide_at: float = 0.0
        self._shell_retry_on_open: bool = False    # 用户关掉壳后，下次按 Win 再拉
        self._shell_ready_at: float = 0.0          # 壳窗口首次出现的时刻（0 = 还没出现过）
        self._shell_gate_hidden: bool = False      # 拉回来后先别隐藏，等菜单真正打开一次
        # --- v0.3.0 WebView2 宿主 -----------------------------------
        self._host: Any = None                     # dock.host.HostClient 或假对象
        self._host_provider: str = ""
        self._host_failed: bool = False            # 宿主彻底起不来 -> 回退 Edge
        self._host_next_try: float = 0.0
        self._host_restarts: int = 0
        self._host_theme_sent: Optional[bool] = None
        self._host_ready: bool = False             # 宿主这一轮是否 alive+ready
        self._host_provider_sent: str = ""
        self._host_theme_checked_at: float = 0.0
        self._fallback_notified: bool = False

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        """启动后台线程。重复调用无副作用。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return

        if sys.platform != "win32":
            self._log.warning("开始菜单坞只支持 Windows，当前平台 %s，服务不启动", sys.platform)
            with self._lock:
                self._state.last_error = "unsupported_platform"
            self._publish(force=True)
            return

        # 必须在任何窗口查询之前设置 DPI 感知
        win32.enable_dpi_awareness()

        self._stop_event.clear()
        with self._lock:
            self._state.running = True
            self._state.mode = str(self._settings.get("mode", DockMode.DOCKED.value))
            if self._state.mode not in VALID_MODES:
                self._state.mode = DockMode.DOCKED.value
            self._state.detach_allowed = bool(self._settings.get("enable_detach", False))

        # 先找一次窗口并记住原始位置（restore_on_shutdown 用）
        if self._shell_enabled and self._shell is not None:
            # 壳模式：官方对话窗是要藏起来的，原始位置记壳窗口的（用户重开壳后才有）
            self._official_hwnd = win32.find_client_window(
                str(self._settings.get("client_match", "N.E.K.O"))
            )
            self._remember_original_rect()
        else:
            self._acquire_client(force=True)
            self._remember_original_rect()

        self._thread = threading.Thread(
            target=self._loop,
            name="startmenu-dock",
            daemon=True,
        )
        self._thread.start()
        self._info_log("start", "停靠服务已启动 mode=%s hwnd=%s", self._state.mode, self._client_hwnd)

    def stop(self, restore: bool = True) -> None:
        """停止线程；restore=True 时把客户端窗口放回接管前的位置。

        v0.2.0：壳模式下还会关掉壳进程、把被我们藏起来的官方对话窗恢复出来。
        """
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None

        with self._lock:
            self._state.running = False

        # 壳模式：先恢复官方面板，再关壳进程，最后（必要时）还原位置
        self._restore_official()

        if restore:
            self._restore_original()

        shell, self._shell = self._shell, None
        if shell is not None:
            try:
                shell.stop()
            except Exception:  # noqa: BLE001
                self._log.debug("关闭壳进程失败", exc_info=True)

        with self._lock:
            self._client_hwnd = 0
            self._targets = []
            self._last_applied = None
            self._prev_rect = None
            self._state.client_found = False
            self._state.start_menu_found = False
            self._state.start_menu_visible = False
            self._state.phase = "idle"
            self._state.last_action = ACTION_IDLE
            self._state.shell_active = False
            self._state.shell_hwnd = 0
            self._state.shell_pid = 0
            self._state.official_hidden = False
        self._publish(force=True)
        self._info_log("stop", "停靠服务已停止（restore=%s）", restore)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------
    # 命令
    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> DockState:
        """切换模式，立刻生效，不等下一个轮询周期。"""
        normalized = str(mode or "").strip().lower()
        if normalized not in VALID_MODES:
            raise ValueError(f"invalid mode: {mode!r}")

        with self._lock:
            previous = self._state.mode
            self._state.mode = normalized
            self._settings["mode"] = normalized
            if normalized == DockMode.DOCKED.value:
                # 从回退态切回 docked：允许重新拉壳
                self._shell_retry_on_open = True
                self._shell_next_start_at = 0.0

        # 立刻跑一次（线程没起来时也能给出正确状态）
        self._safe_tick()

        if normalized == DockMode.DETACHED.value and previous != normalized:
            self._set_action(ACTION_IDLE)
            self._info_log("mode", "用户要求拆出为独立窗口")
        elif normalized == DockMode.DOCKED.value and previous != normalized:
            self._info_log("mode", "用户要求合回停靠态")
        elif normalized == DockMode.HIDDEN.value and previous != normalized:
            self._info_log("mode", "用户要求收起客户端窗口")

        with self._lock:
            return DockState(**self._state.to_dict())

    def recalibrate(self) -> DockState:
        """丢掉缓存的 HWND，重新查找开始菜单与客户端窗口。"""
        with self._lock:
            self._client_hwnd = 0
            self._targets = []
            self._prev_rect = None
            self._last_applied = None
            self._menu_state = False
            self._menu_open_streak = 0
            self._menu_closed_streak = 0
            self._failure_count = 0
            self._retry_after = 0.0
            # 壳模式下重新校准：允许再拉一次壳（用户可能手动关了它）
            self._shell_retry_on_open = True
            self._shell_next_start_at = 0.0

        if self._shell_enabled:
            # 壳模式只重新认一次壳窗口，不去接管官方对话窗
            self._refresh_shell_target(force=True)
        else:
            self._acquire_client(force=True)
            self._remember_original_rect()
        self._safe_tick()
        self._info_log("recalibrate", "已重新识别窗口 hwnd=%s", self._client_hwnd)
        with self._lock:
            return DockState(**self._state.to_dict())

    def apply_settings(self, settings: Mapping[str, Any]) -> DockState:
        """热更新参数（间隙、对齐、高度、阈值、是否随菜单隐藏）。"""
        with self._lock:
            self._settings.update(dict(settings))
            mode = str(self._settings.get("mode", self._state.mode))
            if mode in VALID_MODES:
                self._state.mode = mode
            self._state.detach_allowed = bool(self._settings.get("enable_detach", False))

        # 让下一轮立刻重算并（如有必要）重新贴边
        self._last_applied = None
        self._safe_tick()
        self._info_log("settings", "设置已热更新")
        with self._lock:
            return DockState(**self._state.to_dict())

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._state.to_dict()

    # ------------------------------------------------------------------
    # 内部循环
    # ------------------------------------------------------------------
    def _loop(self) -> None:
        """主循环：探测 -> 计算 -> 按需移动 -> 更新状态。"""
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001 - 插件跑在独立进程，线程不能死
                self._log.exception("停靠轮询异常")
                with self._lock:
                    self._state.last_error = f"{type(exc).__name__}: {exc}"
                    self._state.last_action = ACTION_DEGRADED
                self._publish()

            elapsed = time.monotonic() - started
            wait = max(0.04, float(self._settings.get("poll_ms", 120) or 120) / 1000.0)
            self._stop_event.wait(max(0.01, wait - elapsed))

    def _safe_tick(self) -> None:
        """线程外触发一次 tick，和后台线程互斥，异常不外抛。"""
        with self._tick_lock:
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self._log.exception("停靠检查异常")
                with self._lock:
                    self._state.last_error = f"{type(exc).__name__}: {exc}"

    # -- 单次轮询 --------------------------------------------------------
    def _tick(self) -> None:
        """单次轮询。无窗口操作时也必须保证状态字段正确。"""
        self._scan_tick += 1

        with self._lock:
            mode = self._state.mode
            settings = dict(self._settings)

        # v0.2.0 A 路线：壳模式完全走另一条支路——目标窗口是 Edge --app 壳，
        # 官方对话窗只在"维持隐藏"里被处理，绝不参与贴边。
        if self._shell_enabled and mode != DockMode.FALLBACK_OFFICIAL.value:
            self._shell_tick(mode, settings)
            return

        hwnd = self._acquire_client()

        with self._lock:
            self._state.ticks += 1
            self._state.client_found = bool(hwnd)
            self._state.client_hwnd = int(hwnd)
            self._state.client_count = win32.count_client_windows(
                str(settings.get("client_match", "N.E.K.O"))
            )

        if not hwnd:
            self._set_action(ACTION_CLIENT_MISSING)
            self._throttled_log(
                "missing_client",
                self._log.warning,
                "没有找到猫娘客户端窗口（匹配名 %r），只更新状态，不做任何窗口操作",
                settings.get("client_match", "N.E.K.O"),
            )
            with self._lock:
                self._state.phase = "idle"
                self._state.start_menu_found = False
                self._state.start_menu_visible = False
                self._state.target_rect = None
                self._state.client_rect = None
            self._publish()
            return

        # 多开：只接管第一个找到的，其余不动
        with self._lock:
            extra = max(0, self._state.client_count - 1)
        if extra:
            self._throttled_log(
                "multi_client",
                self._log.warning,
                "检测到 %d 个客户端面板，只接管 hwnd=%s，其余不动",
                self._state.client_count,
                hwnd,
            )

        # 锁屏 / UAC：不做任何窗口操作
        fg_hwnd, fg_exe = foreground_owner(settings)
        with self._lock:
            self._state.foreground_exe = fg_exe
        if fg_exe in SUSPEND_EXES:
            self._set_action(ACTION_IDLE)
            self._throttled_log("lock", self._log.info, "锁屏/UAC 期间暂停窗口操作")
            self._publish()
            return

        # 全屏游戏 / 全屏视频：不移动、不显示客户端，整体暂停
        if self._is_fullscreen_foreground(fg_hwnd, fg_exe):
            self._set_action(ACTION_FULLSCREEN_PAUSE)
            self._throttled_log(
                "fullscreen",
                self._log.info,
                "前台是全屏窗口（%s），暂停停靠",
                fg_exe or "?",
            )
            with self._lock:
                self._state.phase = "paused"
            self._publish()
            return

        if mode == DockMode.HIDDEN.value:
            self._handle_hidden(hwnd)
            return

        self._handle_docked_or_detached(hwnd, fg_hwnd, fg_exe, settings)

    def _handle_hidden(self, hwnd: int) -> None:
        """hidden 模式：把面板隐藏（不结束进程），从托盘或面板叫回。"""
        if win32.is_visible(hwnd) and not win32.is_minimized(hwnd):
            with self._lock:
                hidden_externally = self._hidden_by_us is False and self._visible_by_us is False
            if hidden_externally or True:
                win32.hide(hwnd)
                with self._lock:
                    self._hidden_by_us = True
                    self._visible_by_us = False
                    self._state.phase = "hidden"
                    self._state.last_action = ACTION_HIDDEN_MENU_CLOSED
                self._info_log("hide", "已收起客户端窗口 hwnd=%s", hwnd)
        with self._lock:
            self._state.phase = "hidden"
            self._state.target_rect = None
            self._state.client_rect = rect_to_dict(win32.get_rect(hwnd))
        self._publish()

    def _handle_docked_or_detached(
        self,
        hwnd: int,
        fg_hwnd: int,
        fg_exe: str,
        settings: Mapping[str, Any],
        external_move: Optional[Callable[[int], bool]] = None,
    ) -> None:
        # 1. 找开始菜单 ------------------------------------------------
        menu_info = find_start_menu(settings)
        menu_open = is_open(menu_info)
        stable_open = self._debounce_menu(menu_open)

        with self._lock:
            self._state.start_menu_found = menu_info is not None
            self._state.start_menu_visible = stable_open
            self._state.menu_rect = rect_to_dict(menu_info.rect) if menu_info else None

        # 2. 读客户端当前矩形 ------------------------------------------
        current = win32.get_rect(hwnd)
        if current is None:
            # 客户端可能刚重启，下一轮重找
            with self._lock:
                self._client_hwnd = 0
            self._set_action(ACTION_CLIENT_MISSING)
            self._publish()
            return
        with self._lock:
            self._state.client_rect = rect_to_dict(current)

        if self._original_rect is None:
            self._remember_original_rect()

        visible = win32.is_visible(hwnd) and not win32.is_minimized(hwnd)

        # 3. 用户是不是正在拖它 ----------------------------------------
        dragging = self._detect_user_drag(hwnd, current, fg_hwnd, fg_exe)

        # 4. 计算目标矩形 ----------------------------------------------
        with self._lock:
            mode = self._state.mode

        target: tuple[int, int, int, int] | None = None
        off_monitor = False
        if menu_info is not None:
            monitor = win32.monitor_bounds(hwnd)
            work = win32.monitor_work_area(hwnd)
            menu_rect = resolve_menu_rect(monitor, settings)
            # 开始菜单只画在主屏：客户端在副屏时不移动
            off_monitor = not win32.is_primary_monitor(hwnd)
            if not off_monitor:
                screen = ScreenContext(monitor=monitor, work_area=work, start_menu=menu_rect)
                local = dict(settings)
                local["client_height"] = current[3] - current[1]
                target = compute_target_rect(
                    screen,
                    (current[2] - current[0], current[3] - current[1]),
                    local,
                )

        with self._lock:
            self._state.target_rect = rect_to_dict(target)

        # 5. 模式分流 --------------------------------------------------
        if mode == DockMode.DETACHED.value:
            self._handle_detached(hwnd, current, target, menu_open, stable_open, dragging)
            return

        # 下面是 DOCKED 主路径
        if off_monitor:
            self._set_action(ACTION_OFF_MONITOR)
            self._throttled_log(
                "off_monitor",
                self._log.info,
                "客户端在副屏，开始菜单只在主屏，保持原位不移动",
            )
            with self._lock:
                self._state.phase = "docked"
            if stable_open and not visible and not self._hidden_by_us:
                win32.show_no_activate(hwnd)
            self._publish()
            return

        if stable_open:
            # 菜单开着：显示并贴到磁贴右侧
            if not visible:
                self._show_target(hwnd)
                with self._lock:
                    self._visible_by_us = True
                    self._hidden_by_us = False
            self._move_if_needed(hwnd, current, target, dragging,
                                 action=ACTION_DOCKED_MOVE, external=external_move)
            with self._lock:
                self._state.phase = "docked"
            self._publish()
            return

        # 菜单没开：先按前台进程分流（施工单场景 B）。
        # 注意顺序：前台是客户端时**必须立刻**保留面板，不能等菜单关闭去抖走完，
        # 否则去抖的第 1 轮会走"隐藏"分支，把用户正在点的面板藏掉。
        front_is_client = self._foreground_is_client(hwnd, fg_hwnd, fg_exe)
        if front_is_client:
            # 用户点面板 / 在面板里打字 —— 菜单按系统行为收起，但面板留在原位
            was_visible = visible
            if not visible:
                self._show_target(hwnd)
                with self._lock:
                    self._visible_by_us = True
                    self._hidden_by_us = False
            self._set_action(ACTION_SHOWN if not was_visible else ACTION_IDLE)
            with self._lock:
                self._state.phase = "interact"
            self._publish()
            return

        if not self._menu_closed_settled():
            # 菜单刚关闭、去抖还没走完：先不动，避免淡出动画期间把面板闪掉
            self._publish()
            return

        # 前台不是客户端：按 hide_with_menu 决定
        if bool(settings.get("hide_with_menu", True)):
            if visible:
                self._hide_target(hwnd)
                with self._lock:
                    self._hidden_by_us = True
                    self._visible_by_us = False
                self._set_action(ACTION_HIDDEN_MENU_CLOSED)
                self._info_log("hide_with_menu", "菜单关闭且前台不是客户端，隐藏面板 hwnd=%s", hwnd)
            else:
                with self._lock:
                    if self._hidden_by_us:
                        self._set_action(ACTION_HIDDEN_MENU_CLOSED)
                    else:
                        self._set_action(ACTION_IDLE)
            with self._lock:
                self._state.phase = "hidden"
        else:
            # 不随菜单隐藏：面板常驻，只是不再跟菜单走
            with self._lock:
                self._state.phase = "docked"
                self._set_action(ACTION_IDLE)
        self._publish()

    def _show_target(self, hwnd: int) -> None:
        """显示停靠目标：宿主分支走 ``show``（宿主自己用 SWP_SHOWWINDOW 不抢焦点），
        其它分支仍是 SW_SHOWNOACTIVATE（v2 §5）。"""
        host = self._host
        if host is not None and self._host_ready:
            try:
                if host.show():
                    return
            except Exception:  # noqa: BLE001
                self._log.debug("宿主 show 失败", exc_info=True)
        win32.show_no_activate(hwnd)

    def _hide_target(self, hwnd: int) -> None:
        """隐藏停靠目标：宿主分支走 ``hide``（只 Hide，不 Close，重建 WebView2 太慢）。"""
        host = self._host
        if host is not None and self._host_ready:
            try:
                if host.hide():
                    return
            except Exception:  # noqa: BLE001
                self._log.debug("宿主 hide 失败", exc_info=True)
        win32.hide(hwnd)

    def _handle_detached(
        self,
        hwnd: int,
        current: tuple[int, int, int, int],
        target: tuple[int, int, int, int] | None,
        menu_open: bool,
        stable_open: bool,
        dragging: bool,
    ) -> None:
        """DETACHED：不再纠正位置；拖回贴边附近且已松手 -> 自动合回 DOCKED。"""
        with self._lock:
            allow_detach = bool(self._settings.get("enable_detach", False))
            threshold = int(self._settings.get("detach_threshold_px", 24) or 0)

        # 菜单开着且窗口还藏在我们这——先显示出来，否则用户找不到
        if stable_open and not win32.is_visible(hwnd):
            win32.show_no_activate(hwnd)
            with self._lock:
                self._visible_by_us = True
                self._hidden_by_us = False

        if (
            allow_detach
            and target is not None
            and not dragging
            and self._stable_ticks >= RECT_STABLE_TICKS
            and is_near(current, target, threshold)
        ):
            with self._lock:
                self._state.mode = DockMode.DOCKED.value
                self._settings["mode"] = DockMode.DOCKED.value
            self._set_action(ACTION_SNAPPED_BACK)
            self._info_log("snap", "窗口拖回贴边（阈值 %dpx），自动合回停靠态", threshold)
            self._last_applied = None
            self._move_if_needed(hwnd, current, target, dragging, action=ACTION_SNAPPED_BACK)
            with self._lock:
                self._state.phase = "docked"
            self._publish()
            return

        with self._lock:
            self._state.phase = "detached"
        self._publish()

    # -- 移动 ------------------------------------------------------------
    def _move_if_needed(
        self,
        hwnd: int,
        current: tuple[int, int, int, int],
        target: tuple[int, int, int, int] | None,
        dragging: bool,
        action: str = ACTION_DOCKED_MOVE,
        external: Optional[Callable[[int], bool]] = None,
    ) -> None:
        """目标与当前各边差都 <= 1px 就不调用，避免空移动导致闪烁。

        ``external`` 非空时（v0.3.0 宿主分支），真正的移动交给宿主执行；
        委托成功就按普通成功处理，不再走 win32.set_rect。
        """
        if target is None:
            return

        now = time.monotonic()
        if now < self._retry_after:
            return

        if is_same_rect(current, target, tolerance=1):
            return

        # 用户正在拖：让路，不要和他抢窗口
        if dragging:
            self._throttled_log(
                "dragging",
                self._log.debug,
                "检测到用户拖动窗口，本轮不纠正位置",
            )
            return

        # 第一次真正移动之前，务必记下接管前的位置（restore_on_shutdown 依赖它）。
        # start() 里已经记过一次，这里兜底：客户端重启换了 HWND 时仍然能还原。
        with self._lock:
            need_original = self._original_rect is None
        if need_original and current is not None:
            with self._lock:
                self._original_rect = current
            self._info_log("original", "记录接管前位置 %s", current)

        if external is not None:
            ok = False
            try:
                ok = bool(external(hwnd))
            except Exception:  # noqa: BLE001
                self._log.debug("外部移动回调异常", exc_info=True)
                ok = False
            if ok:
                self._failure_count = 0
                if self._host is not None:
                    self._shell_wait_until = 0.0
                with self._lock:
                    self._last_applied = target
                    self._state.last_action = action
                    self._state.last_error = None
                    self._state.target_rect = rect_to_dict(target)
                return
            # 宿主没准备好：只记 debug，不当作"移动失败"拉高失败计数
            self._throttled_log("external_move_skip", self._log.debug,
                                "宿主暂未接受 move，本轮保持原地")
            return

        ok = win32.set_rect(hwnd, target, show=True)
        if ok:
            self._failure_count = 0
            # v0.2.0 壳模式：贴成功了就别再挂着"正在启动壳窗口"了，
            # 否则面板/日志会一直显示 shell_starting，看起来像卡住。
            if self._shell_enabled:
                self._shell_wait_until = 0.0
            with self._lock:
                self._last_applied = target
                self._state.last_action = action
                self._state.last_error = None
                if self._shell_enabled:
                    self._state.client_found = True
                    self._state.client_hwnd = int(hwnd)
                    self._state.client_rect = rect_to_dict(current)
                    self._state.target_rect = rect_to_dict(target)
            if self._should_log_moves():
                self._log.info("已贴边 hwnd=%s -> %s", hwnd, target)
            return

        self._failure_count += 1
        if self._failure_count >= FAILURE_LIMIT:
            self._retry_after = now + RETRY_COOLDOWN_SECONDS
            self._failure_count = 0
            with self._lock:
                self._state.last_action = ACTION_DEGRADED
                self._state.last_error = "set_window_pos_failed"
            self._throttled_log(
                "move_failed",
                self._log.warning,
                "连续 %d 次移动窗口失败，%.0f 秒后重试",
                FAILURE_LIMIT,
                RETRY_COOLDOWN_SECONDS,
            )

    # -- 用户拖动 / 窗口获取 --------------------------------------------
    def _detect_user_drag(
        self,
        hwnd: int,
        current: tuple[int, int, int, int],
        fg_hwnd: int,
        fg_exe: str,
    ) -> bool:
        """窗口矩形连续变化且"用户在场"时视为拖动。

        "用户在场"= 前台是我们的客户端面板（用户正在拖它 / 在它上面操作）。
        只有矩形连续变化而没有用户在场的，多半是客户端自己在重排，
        这种情况仍然照常贴边（施工单 4：实测客户端不会自己纠偏）。
        """
        with self._lock:
            previous = self._prev_rect
            self._prev_rect = current

        if previous is not None and not is_same_rect(previous, current, tolerance=0):
            with self._lock:
                self._rect_changes += 1
                self._stable_ticks = 0
            user_present = self._foreground_is_client(hwnd, fg_hwnd, fg_exe)
            if user_present:
                return True
            # 矩形在变但用户不在：给它一点缓冲，别在动画里插队
            return self._rect_changes < RECT_STABLE_TICKS

        with self._lock:
            self._rect_changes = 0
            self._stable_ticks += 1
            self._stable_ticks = min(self._stable_ticks, 1000)
        return False

    def _foreground_is_client(self, hwnd: int, fg_hwnd: int, fg_exe: str) -> bool:
        """前台是不是我们的目标窗口（同进程即可：桌宠小窗、Toast 也算"用户在和客户端互动"）。

        v0.2.0 补充：壳模式（Edge --app）下用户点的是**浏览器进程**的窗口，
        和"官方对话窗进程"完全不同。所以再认一个口径——前台窗口属于壳当前
        覆盖的进程集合（含 Edge 多进程的子进程），也算"用户在和我们互动"，
        否则用户一点壳，菜单收起后壳就会被当成"前台不是客户端"藏掉。
        """
        if not fg_hwnd:
            return False
        if fg_hwnd == hwnd:
            return True
        client_exe = win32.process_image_name(hwnd).lower()
        if client_exe and fg_exe == client_exe:
            return True
        if client_exe and win32.process_image_name(fg_hwnd).lower() == client_exe:
            return True
        # 宿主模式（WebView2）：用户点的是 NekoDockHost.exe 的窗口。
        # 这个窗口就是我们自己摆出去的面板，和"官方对话窗"是两个进程，
        # 不认它的话，用户一点面板就会被判成"前台不是客户端"而立刻藏掉——
        # 表现就是"点一下猫娘，开始菜单连带面板一起缩回去，两边永远配不上"。
        if fg_exe.lower() in ("nekodockhost.exe", "msedgewebview2.exe"):
            return True
        # 壳模式：前台属于壳的进程集合就算（Edge 子进程渲染的窗口）
        shell = self._shell
        if self._shell_enabled and shell is not None and hasattr(shell, "pids"):
            try:
                if int(win32.process_id(fg_hwnd)) in set(shell.pids()):
                    return True
            except Exception:  # noqa: BLE001
                self._log.debug("壳进程集合判断异常", exc_info=True)
        return False

    def _acquire_client(self, force: bool = False) -> int:
        """拿到（或重新拿到）客户端面板 HWND。HWND 失效时最多每 300ms 重试一次。"""
        with self._lock:
            cached = self._client_hwnd
        if cached and not force and win32.is_window(cached):
            return cached

        now = time.monotonic()
        with self._lock:
            last_try = getattr(self, "_last_scan_at", 0.0)
        if not force and (now - last_try) < 0.3:
            return 0
        with self._lock:
            self._last_scan_at = now

        match = str(self._settings.get("client_match", "N.E.K.O"))
        found = win32.find_client_window(match)
        with self._lock:
            if found and found != cached:
                self._client_hwnd = found
                self._targets = [found]
                if cached:
                    self._info_log("reacquire", "客户端窗口已变化 %s -> %s（客户端重启）", cached, found)
            elif not found and not self._host_present():
                # 官方模式：找不到就清缓存，下一轮重找。
                # 宿主模式下这函数不该被调；万一被调，也绝不能清掉宿主窗口句柄。
                self._client_hwnd = 0
                self._targets = []
            return self._client_hwnd

    def _host_present(self) -> bool:
        """是否启用了 WebView2 宿主（宿主分支下 client_hwnd 由宿主维护）。"""
        return self._host is not None

    def _remember_original_rect(self) -> None:
        with self._lock:
            if self._original_rect is not None:
                return
            hwnd = self._client_hwnd
        if not hwnd:
            return
        rect = win32.get_rect(hwnd)
        if rect is not None:
            with self._lock:
                self._original_rect = rect
            self._info_log("original", "记录接管前位置 %s", rect)

    def _restore_original(self) -> None:
        with self._lock:
            hwnd = self._client_hwnd
            original = self._original_rect
            hidden_by_us = self._hidden_by_us
            visible_by_us = self._visible_by_us
            settings = dict(self._settings)

        if not hwnd or not win32.is_window(hwnd):
            with self._lock:
                self._original_rect = None
            return

        if not bool(settings.get("restore_on_shutdown", True)):
            self._log.info("restore_on_shutdown=false，保持当前位置")
            with self._lock:
                self._original_rect = None
            return

        if hidden_by_us:
            # 是我们收起来的：还原时也把它叫回来，否则用户以为窗口没了
            win32.show_no_activate(hwnd)

        if original is not None:
            current = win32.get_rect(hwnd)
            if current is None or not is_same_rect(current, original, tolerance=1):
                if win32.set_rect(hwnd, original, show=True):
                    self._log.info("已还原客户端位置 -> %s", original)
                else:
                    self._log.warning("还原客户端位置失败 hwnd=%s", hwnd)

        if visible_by_us and not win32.is_visible(hwnd):
            win32.show_no_activate(hwnd)

        with self._lock:
            self._original_rect = None
            self._hidden_by_us = False
            self._visible_by_us = False

    # -- 菜单去抖 / 全屏 -----------------------------------------------
    def _debounce_menu(self, open_now: bool) -> bool:
        """开始菜单动画期间会有抖动：连续两轮一致才切换状态。"""
        with self._lock:
            if open_now:
                self._menu_open_streak += 1
                self._menu_closed_streak = 0
                if self._menu_open_streak >= MENU_DEBOUNCE_TICKS:
                    self._menu_state = True
            else:
                self._menu_closed_streak += 1
                self._menu_open_streak = 0
                if self._menu_closed_streak >= MENU_DEBOUNCE_TICKS:
                    self._menu_state = False
            return self._menu_state

    def _menu_closed_settled(self) -> bool:
        """菜单"已确认关闭"（关闭去抖走完了）。"""
        with self._lock:
            return (
                not self._menu_state
                and self._menu_closed_streak >= MENU_DEBOUNCE_TICKS
            )

    def _is_fullscreen_foreground(self, fg_hwnd: int, fg_exe: str) -> bool:
        if not fg_hwnd:
            return False
        if fg_exe in START_MENU_EXES or fg_exe in {"explorer.exe", "searchapp.exe", "lockapp.exe"}:
            return False
        with self._lock:
            client_hwnd = self._client_hwnd
        if fg_hwnd == client_hwnd:
            # 客户端自己的全屏终端不算"全屏游戏"
            return False
        client_exe = win32.process_image_name(client_hwnd).lower() if client_hwnd else ""
        if client_exe and fg_exe == client_exe:
            return False
        # 壳模式：Edge 全屏（F11 / 视频全屏）也算"全屏前台"，暂停停靠
        shell = self._shell
        if self._shell_enabled and shell is not None and hasattr(shell, "pids"):
            try:
                if int(win32.process_id(fg_hwnd)) in set(shell.pids()):
                    return win32.is_fullscreen_window(fg_hwnd)
            except Exception:  # noqa: BLE001
                self._log.debug("壳进程全屏判断异常", exc_info=True)
        return win32.is_fullscreen_window(fg_hwnd)

    # -- 壳窗口分支（v0.2.0 A 路线 / v0.3.0 宿主分支）------------------------
    def set_host_client(self, client: Any, provider_id: str = "") -> None:
        """注入 WebView2 宿主客户端（``dock.host.HostClient`` 或同接口的假对象）。

        v2（施工单 §3）：Python 管「在哪、什么时候」，宿主管「长什么样、放谁的网页」。
        注入了它就优先用宿主；宿主起不来 / 崩够次数后 ``_host_failed`` 置位，
        ``_shell_tick`` 自动退回 v1 的 Edge 壳（``shell/launcher.py`` 不许删）。
        """
        with self._lock:
            self._host = client
            self._host_provider = str(provider_id or "")
            self._host_failed = False
            self._host_next_try = 0.0
            self._host_restarts = 0
            self._host_theme_sent = None

    def _host_config(self) -> dict[str, Any]:
        section = self._settings.get("host")
        return dict(section) if isinstance(section, dict) else {}

    def host_status(self) -> dict[str, Any]:
        host = self._host
        with self._lock:
            return {
                "enabled": host is not None,
                "failed": self._host_failed,
                "provider": self._host_provider,
                "restarts": self._host_restarts,
                "client": host.describe() if hasattr(host, "describe") else None,
            }

    def set_shell_launcher(self, launcher: Any) -> None:
        """注入壳窗口启动器（``shell.launcher.EdgeLauncher`` 或同接口的假对象）。

        dock 包不 import shell，由插件/独立宿主把启动器塞进来：这样单测可以塞假对象，
        两边也不会互相 import 成环。传 None 表示关掉壳模式（回到官方面板模式）。
        """
        with self._lock:
            self._shell = launcher
            self._shell_enabled = bool(launcher) and bool(self._shell_config().get("enabled", True))
            self._shell_restarts = 0
            self._shell_next_start_at = 0.0
            self._shell_wait_until = 0.0
            self._shell_retry_on_open = False

    def _shell_config(self) -> dict[str, Any]:
        section = self._settings.get("shell")
        return dict(section) if isinstance(section, dict) else {}

    def shell_status(self) -> dict[str, Any]:
        """壳窗口的当前情况（插件快照 / state.json 展示用）。"""
        shell = self._shell
        with self._lock:
            return {
                "enabled": self._shell_enabled,
                "restarts": self._shell_restarts,
                "hwnd": self._state.shell_hwnd,
                "pid": self._state.shell_pid,
                "browser": self._state.shell_browser,
                "url": self._state.shell_url,
                "official_hidden": self._official_hidden,
                "fallback": self._state.mode == DockMode.FALLBACK_OFFICIAL.value,
                "launcher": shell.describe() if hasattr(shell, "describe") else None,
            }

    # -- WebView2 宿主分支（v0.3.0）----------------------------------------
    def _host_tick(self, host: Any, mode: str, settings: Mapping[str, Any],
                   now: float) -> bool:
        """宿主分支的一轮。返回 True 表示本轮已处理（不要再走 Edge 壳）。

        - 宿主活着且 ready：窗口就是停靠目标，用 move/show/hide 控制，绝不自己动窗口；
        - 宿主进程没了：3 秒后重启，最多 3 次；用完就 ``_host_failed=True``，
          下一轮自动回退 Edge（``shell/launcher.py``）；
        - 主题跟随：只在变化时发一次 ``theme``，不轮询注册表。
        """
        alive = False
        ready = False
        try:
            alive = bool(host.is_alive())
            ready = bool(host.ready()) if alive else False
        except Exception:  # noqa: BLE001 - 宿主客户端出问题不能带崩轮询
            self._log.debug("查询宿主状态异常", exc_info=True)
            alive = ready = False
        self._host_ready = bool(alive and ready)

        if not alive:
            with self._lock:
                if self._host_failed:
                    return False     # 已经放弃宿主，交给 Edge 兜底
                can_retry = bool(getattr(host, "can_retry", lambda: True)())
            if not can_retry or self._host_next_try > now:
                self._set_action(ACTION_HOST_RESTARTING)
                self._set_shell_missing_state()
                self._publish()
                return True
            self._host_restarts += 1
            try:
                ok = bool(host.restart())
            except Exception:  # noqa: BLE001
                self._log.exception("重启宿主失败")
                ok = False
            self._host_next_try = now + HOST_RESTART_GAP
            if not ok:
                # 进程已经拉起来了、只是还没发 ready 的话不算失败：
                # 这台机器 WebView2 冷启动要十几到二十几秒，等下去就行。
                try:
                    still_alive = bool(host.is_alive())
                except Exception:  # noqa: BLE001
                    still_alive = False
                if still_alive:
                    self._set_action(ACTION_HOST_STARTING)
                    self._set_shell_missing_state()
                    self._publish()
                    return True
                with self._lock:
                    self._host_failed = True
                self._log.warning("WebView2 宿主重启失败 %d 次，回退 Edge 壳", self._host_restarts)
                return False
            self._set_action(ACTION_HOST_STARTING)
            self._set_shell_missing_state()
            self._publish()
            return True

        if not ready:
            self._set_action(ACTION_HOST_STARTING)
            self._set_shell_missing_state()
            self._publish()
            return True

        hwnd = 0
        try:
            hwnd = int(host.hwnd or 0)
        except (TypeError, ValueError):
            hwnd = 0
        if not hwnd or not win32.is_window(hwnd):
            self._set_action(ACTION_HOST_STARTING)
            self._set_shell_missing_state()
            self._publish()
            return True

        self._sync_host_theme(host, now)

        # 只发一次 select_provider：以前每轮都查 current_provider / 读端口，
        # 任何一次读不到就又发一遍，宿主收到就重新导航 → nav_done 刷屏。
        self._ensure_host_provider(host, settings)

        with self._lock:
            self._client_hwnd = int(hwnd)
            self._targets = [int(hwnd)]
            self._state.shell_active = True
            self._state.shell_hwnd = int(hwnd)
            self._state.shell_browser = "NekoDockHost（WebView2）"
            self._state.shell_url = str(getattr(host, "webview_version", "") or "")
            info = host.describe() if hasattr(host, "describe") else {}
            self._state.shell_pid = int(info.get("pid") or 0)
            self._state.client_found = True
            self._state.client_count = 1
            self._state.host_ready = True

        if mode == DockMode.HIDDEN.value:
            self._host_hide(host)
            self._handle_hidden(hwnd)
            return True

        just_ready = False
        with self._lock:
            if self._shell_ready_at <= 0.0:
                self._shell_ready_at = now
                just_ready = True
            self._shell_wait_until = 0.0
            if just_ready:
                # 去抖计时器只在"窗口刚出现"这一刻初始化一次；之后交给 _handle_docked_or_detached
                # 自己维护。以前这里每一轮都清零，_menu_closed_streak 永远到不了 2，
                # 结果菜单关了壳也不隐藏（第 21 轮返修单 P1 实测踩过）。
                self._menu_open_streak = 0
                self._menu_closed_streak = 0
        if just_ready:
            # 宿主窗口第一次就绪：先摆到位并显示（不抢焦点），不再等"菜单开着"的去抖
            self._place_host_window(host, hwnd, settings)

        # 复用官方面板的去抖 / 前台分流 / hide_with_menu（施工单 v2 §13：不要重写）
        self._handle_docked_or_detached(hwnd, 0, "", settings, external_move=self._host_move)
        with self._lock:
            if self._state.last_action in (ACTION_HOST_STARTING, ACTION_SHELL_STARTING):
                self._state.last_action = ACTION_IDLE
        return True

    def _host_move(self, hwnd: int) -> bool:
        """``_handle_docked_or_detached`` 算出目标矩形后，替它执行移动。

        移动一律交给宿主自己做（``move`` 命令），这样宿主能顺手处理 DPI 与幂等；
        这里只在宿主没准备好时返回 False，让状态机保持原样。
        """
        host = self._host
        with self._lock:
            target = self._state.target_rect or {}
        if host is None or not target:
            return False
        try:
            left = int(target["left"])
            top = int(target["top"])
            right = int(target["right"])
            bottom = int(target["bottom"])
        except (KeyError, TypeError, ValueError):
            return False
        try:
            sent = bool(host.move(left, top, right - left, bottom - top))
        except Exception:  # noqa: BLE001
            self._log.debug("向宿主发送 move 失败", exc_info=True)
            return False
        if sent:
            with self._lock:
                self._last_applied = (left, top, right, bottom)
        return sent

    def _place_host_window(self, host: Any, hwnd: int, settings: Mapping[str, Any]) -> None:
        """宿主窗口首次就绪：摆到位 + 置顶 + 显示（绝不抢焦点）。"""
        target = self._shell_docked_rect()
        if target is None:
            return
        win32.set_topmost(hwnd, True)
        current = win32.get_rect(hwnd)
        with self._lock:
            if self._original_rect is None and current is not None:
                self._original_rect = current
            self._last_applied = target
            self._state.target_rect = rect_to_dict(target)
            if current is not None:
                self._state.client_rect = rect_to_dict(current)
            self._state.last_action = ACTION_SHOWN
        try:
            host.move(target[0], target[1], target[2] - target[0], target[3] - target[1])
            # 菜单开着才显示；菜单关着就别闪一下再藏（去抖下一轮会决定）
            if is_open(find_start_menu(settings)):
                host.show()
                with self._lock:
                    self._visible_by_us = True
                    self._hidden_by_us = False
        except Exception:  # noqa: BLE001
            self._log.debug("摆放宿主窗口失败", exc_info=True)
        self._info_log("host_first_dock", "WebView2 宿主就位 hwnd=%s -> %s", hwnd, target)
        self._publish()

    def _host_hide(self, host: Any) -> None:
        try:
            host.hide()
        except Exception:  # noqa: BLE001
            self._log.debug("隐藏宿主窗口失败", exc_info=True)

    def _ensure_host_provider(self, host: Any, settings: Mapping[str, Any]) -> None:
        """首次连上宿主后告诉它用哪个 provider、端口是多少（幂等，只发一次）。"""
        with self._lock:
            want = self._host_provider
        if not want:
            want = str(self._host_config().get("provider") or "neko")
        if getattr(self, "_host_provider_sent", "") == want:
            return
        port = int(getattr(host, "port", 0) or 0)
        if not port:
            port = self._read_client_port()
        try:
            host.select_provider(want, port)
        except Exception:  # noqa: BLE001
            self._log.debug("向宿主发送 select_provider 失败", exc_info=True)
            return
        self._host_provider_sent = want
        # 端口没读到也要记下"发过了"：否则下一轮又发一遍，宿主就重新导航
        self._info_log("host_provider", "宿主 provider=%s port=%s", want, port or "（未读到）")

    def _read_client_port(self) -> int:
        """从 %APPDATA%\\n.e.k.o\\port_config.json 读 MAIN_SERVER_PORT（带重试）。"""
        port_file = os.path.join(os.environ.get("APPDATA", ""), "n.e.k.o", "port_config.json")
        for attempt in range(max(1, HOST_PORT_RETRY)):
            try:
                with open(port_file, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                for key in ("MAIN_SERVER_PORT", "MAIN", "main"):
                    if key in data:
                        value = data[key]
                        if isinstance(value, dict):
                            value = value.get("port")
                        port = int(value)
                        if 1 <= port <= 65535:
                            return port
            except (OSError, ValueError, TypeError):
                self._log.debug("读客户端端口失败（第 %d 次）", attempt + 1, exc_info=True)
            time.sleep(HOST_PORT_RETRY_GAP)
        return 0

    def _sync_host_theme(self, host: Any, now: float) -> None:
        """主题跟随：只在"变过"时发一次 theme（施工单 v2 §8，不轮询注册表）。"""
        if now - getattr(self, "_host_theme_checked_at", 0.0) < 2.0:
            return
        self._host_theme_checked_at = now
        try:
            dark = bool(win32.is_system_dark())
        except Exception:  # noqa: BLE001
            return
        if self._host_theme_sent is dark:
            return
        try:
            host.theme(dark)
        except Exception:  # noqa: BLE001
            return
        self._host_theme_sent = dark

    def _shell_tick(self, mode: str, settings: Mapping[str, Any]) -> None:
        """壳模式的一轮：刷新壳窗口 -> 维持隐藏官方对话窗 -> 按需拉壳/重启/回退。
        施工单 §2.4 那张表就是本函数的分支顺序：
        壳窗口存在 → 当作停靠目标；官方对话窗可见 → 藏（限流 2 秒）；
        壳进程死了 → 3 秒后重拉，最多 3 次；拉不起来 → 回退官方面板；
        用户手动关掉壳 → 不自动重拉，等下次按 Win。
        """
        shell = self._shell
        now = time.monotonic()
        with self._lock:
            self._state.ticks += 1
            host = self._host

        # 锁屏 / UAC：什么都不做（连藏窗口也不做）
        fg_hwnd, fg_exe = foreground_owner(settings)
        with self._lock:
            self._state.foreground_exe = fg_exe
        if fg_exe in SUSPEND_EXES:
            self._set_action(ACTION_IDLE)
            self._publish()
            return

        # 1. 维持隐藏官方对话窗（每 2 秒最多藏一次，客户端会自己弹回来）
        self._hide_official(settings, now)

        # 1.5 v0.3.0：WebView2 宿主分支。宿主还活着就整轮交给它，
        #     Edge 壳只在宿主彻底起不来时才接管（shell/launcher.py 留作兜底）。
        with self._lock:
            host = self._host
        if host is not None:
            if self._host_tick(host, mode, settings, now):
                return

        # 2. 先看已有壳窗口
        hwnd = 0
        try:
            hwnd = int(shell.refresh_window() or 0)
        except Exception:  # noqa: BLE001 - 启动器出问题也不能带崩轮询
            self._log.debug("刷新壳窗口异常", exc_info=True)
            hwnd = 0

        # 2.5 用户手动关掉了壳：不自动重拉（否则用户关不掉它），只记一笔，
        #     等下次按 Win 再拉。这个判断必须排在"等窗口"之前——否则"上一次的等待
        #     计时器"会把这情形当成"启动失败"，3 秒后又把壳拉回来（实测踩过）。
        with self._lock:
            was_ready = self._shell_ready_at > 0.0
        if not hwnd and was_ready and not self._shell_retry_on_open:
            menu_info = find_start_menu(settings)
            if not is_open(menu_info):
                self._shell_gate_hidden = True
                with self._lock:
                    self._shell_ready_at = 0.0
                    self._shell_wait_until = 0.0
                self._set_action(ACTION_SHELL_RETRY_NEXT_MENU)
                self._throttled_log("shell_closed_by_user", self._log.info,
                                    "壳窗口被关掉了，不自动重拉；下次打开开始菜单时再拉起")
                self._set_shell_missing_state()
                self._publish()
                return

        if hwnd:
            # 第一次见到窗口时立刻贴边：别等"菜单开着"的去抖（用户用鼠标点开始菜单
            # 时，菜单一失去焦点就关，去抖那两个 tick 常常等不到，壳会一直停在
            # Edge 给的默认位置 10,10 —— 2026-12-10 实测踩过）。
            just_ready = False
            with self._lock:
                if self._shell_ready_at <= 0.0:
                    self._shell_ready_at = now
                    just_ready = True
            if just_ready:
                self._dock_shell_now(hwnd, settings)

            # 用户手动关过壳、我们把它拉回来了：这次按住"菜单关闭就隐藏"，
            # 直到用户第一次用 Win 把菜单打开——否则拉起来下一秒就被藏掉，
            # 用户按 Win 时看到的还是隐藏状态（实测踩过）。
            if self._shell_gate_hidden:
                menu_info = find_start_menu(settings)
                if not is_open(menu_info):
                    self._set_action(ACTION_IGNORE_UNTIL_MENU)
                    self._publish()
                    return
                self._shell_gate_hidden = False

            self._shell_restarts = 0
            self._shell_wait_until = 0.0
            self._shell_target_loop(hwnd, mode, settings)
            return

        # 3. 没窗口：看是否在等待窗口
        if self._shell_wait_until:
            if now < self._shell_wait_until:
                self._set_action(ACTION_SHELL_STARTING)
                self._set_shell_missing_state()
                self._publish()
                return
            # 等超时了：算一次失败
            self._shell_wait_until = 0.0
            if not self._shell_failed():
                return

        # 4. 用户要求"下个菜单周期再拉"（或刚被用户关掉）：菜单没开就继续等。
        #    注意：`_shell_gate_hidden` 也必须算进来——它正是"用户关掉壳之后、
        #    等下一次菜单"的标记，光看 `_shell_retry_on_open` 会漏，结果下一轮又拉。
        if self._shell_retry_on_open or self._shell_gate_hidden:
            menu_info = find_start_menu(settings)
            if not is_open(menu_info):
                self._set_action(ACTION_SHELL_RETRY_NEXT_MENU)
                self._set_shell_missing_state()
                self._publish()
                return
            self._shell_retry_on_open = False

        # 5. 客户端没起 / 端口不通：不拉壳，只报"等待客户端"
        page_ok, reason = self._shell_page_available(settings)
        if not page_ok:
            self._set_action(ACTION_CLIENT_MISSING)
            with self._lock:
                self._state.last_error = reason
                self._state.phase = "waiting_client"
            self._throttled_log("shell_wait_client", self._log.info,
                                "壳窗口暂不启动：%s", reason)
            self._set_shell_missing_state()
            self._publish()
            return

        # 6. 该拉就拉
        if now < self._shell_next_start_at:
            self._set_action(ACTION_SHELL_RESTART)
            self._set_shell_missing_state()
            self._publish()
            return
        if not self._shell_start_now():
            return

        # 7. 拉起来了：等窗口出现（只在 STARTUP_TIMEOUT 内等，不阻塞太久）
        self._shell_wait_until = now + SHELL_WINDOW_TIMEOUT
        self._set_action(ACTION_SHELL_STARTING)
        self._set_shell_missing_state()
        self._publish()

    def _shell_target_loop(self, hwnd: int, mode: str,
                           settings: Mapping[str, Any]) -> None:
        """壳窗口存在时的一轮：去抖提示、维持隐藏、贴边（复用官方面板那套逻辑）。"""
        with self._lock:
            self._client_hwnd = int(hwnd)
            self._targets = [int(hwnd)]
            # 换了壳窗口（用户重开 / 崩溃重启）时，标题栏要重新摘一次
            if int(hwnd) != self._state.shell_hwnd:
                self._shell_caption_stripped = False
            self._state.shell_active = True
            self._state.shell_hwnd = int(hwnd)
            shell = self._shell
            if shell is not None:
                info = shell.describe() if hasattr(shell, "describe") else {}
                self._state.shell_pid = int(info.get("pid") or 0)
                self._state.shell_browser = str(info.get("browser") or "")
                self._state.shell_url = str(info.get("url") or "")
            self._state.shell_restarts = self._shell_restarts
            self._state.client_found = True
            self._state.client_count = 1
            # 窗口已经出现 = 这次启动成功，重启计数清零（否则计数会一直累积到回退）
            self._shell_restarts = 0
            self._state.shell_restarts = 0
            self._shell_retry_on_open = False

        if mode == DockMode.HIDDEN.value:
            self._handle_hidden(hwnd)
            return

        # 壳窗口出现后：
        # - 计时器（_shell_wait_until）要立刻清掉，否则下一轮会被当成"等超时"算一次失败；
        # - 去抖计时器只在"窗口刚出现"这一刻初始化一次（第 21 轮 P1：每轮清零会让
        #   _menu_closed_streak 永远到不了 2，菜单关了壳也不隐藏）。
        now = time.monotonic()
        with self._lock:
            self._shell_wait_until = 0.0
            if self._shell_ready_at <= 0.0:
                self._shell_ready_at = now
                self._menu_open_streak = 0
                self._menu_closed_streak = 0

        menu_info = find_start_menu(settings)
        starting_url = str(getattr(shell, "url", "") or "")
        if menu_info is not None:
            self._note_shell_page_state(hwnd, menu_info, settings, starting_url)

        self._handle_docked_or_detached(hwnd, 0, "", settings)

        # 壳窗口已经贴过边，就把"正在启动"状态收干净
        with self._lock:
            if self._state.last_action == ACTION_SHELL_STARTING:
                self._state.last_action = ACTION_IDLE

    def _dock_shell_now(self, hwnd: int, settings: Mapping[str, Any]) -> None:
        """壳窗口第一次出现时立刻贴边（不看菜单开没开）。

        为什么不能等"菜单开着且去抖通过"：用鼠标点开始菜单按钮时，菜单会在我们
        这一轮之前就因为失去焦点而关掉，去抖永远等不到，壳就一直停在 Edge 给的
        默认位置（实测 10,10）。这里只做一次"摆到位"，显隐仍旧交给状态机。
        """
        target = self._shell_docked_rect()
        if target is None:
            return
        # 先摘掉标题栏（Edge --app 自带 32px 白条 + 右上角三个按钮），
        # 否则贴得再准也还是"另一个窗口"。摘完再摆位，避免两次改尺寸。
        if not self._shell_caption_stripped:
            if win32.strip_caption(hwnd):
                self._shell_caption_stripped = True
                self._info_log("shell_strip_caption", "已去掉壳窗口标题栏 hwnd=%s", hwnd)
        # 开始菜单是置顶的，壳窗口不置顶就会被前台的最大化窗口盖住
        win32.set_topmost(hwnd, True)
        current = win32.get_rect(hwnd)
        if current is None:
            return
        with self._lock:
            if self._original_rect is None:
                self._original_rect = current
        if is_same_rect(current, target, tolerance=1):
            return
        try:
            ok = win32.set_rect(hwnd, target, show=True)
        except Exception:  # noqa: BLE001
            self._log.debug("壳窗口首次贴边异常", exc_info=True)
            return
        if ok:
            with self._lock:
                self._last_applied = target
                self._state.last_action = ACTION_DOCKED_MOVE
                self._state.client_rect = rect_to_dict(current)
                self._state.target_rect = rect_to_dict(target)
            self._info_log("shell_first_dock", "壳窗口已就位 hwnd=%s -> %s", hwnd, target)
        else:
            self._throttled_log("shell_first_dock_fail", self._log.warning,
                                "壳窗口首次贴边失败 hwnd=%s -> %s", hwnd, target)

    def _shell_docked_rect(self) -> tuple[int, int, int, int] | None:
        """壳窗口的期望矩形：菜单右缘外侧、同宽同高（默认 648..1296 / 310..1040）。

        和 ``compute_target_rect`` 同一套口径：左缘 = 菜单右缘 + gap，宽高 = 菜单宽高
        （壳窗口可以任意改尺寸，2026-12-10 实测）。
        """
        with self._lock:
            settings = dict(self._settings)
        try:
            monitor = win32.monitor_bounds(0)
        except Exception:  # noqa: BLE001
            monitor = (0, 0, 1920, 1080)
        menu = resolve_menu_rect(monitor, settings)
        width, height = DEFAULT_SHELL_SIZE
        shell_cfg = self._shell_config()
        size = shell_cfg.get("window_size") or [width, height]
        try:
            width, height = int(size[0]), int(size[1])
        except (TypeError, ValueError, IndexError, KeyError):
            width, height = DEFAULT_SHELL_SIZE
        gap = max(0, int(settings.get("gap_px", 0) or 0))
        left = menu[2] + gap
        top = menu[1]
        return (left, top, left + max(200, width), top + max(200, height))

    def _note_shell_page_state(self, hwnd: int, menu_info: Any,
                               settings: Mapping[str, Any], url: str) -> None:
        """壳窗口标题还是 ``127.0.0.1`` = 页面没加载出来（客户端没开 / 登录态没起）。

        这时窗口照样贴边，但日志里要说清楚"壳起来了、页面没起"，别让人以为是
        卡住了；标题一旦变成页面 ``<title>`` 就记一条"页面已就绪"。
        """
        title = win32.window_text(hwnd).strip()
        low = title.lower()
        page_ready = bool(title) and "127.0.0.1" not in low and "localhost" not in low
        if page_ready:
            self._throttled_log("shell_page_ok", self._log.info,
                                "壳窗口页面已就绪：title=%r", title)
            return
        self._throttled_log(
            "shell_page_wait", self._log.warning,
            "壳窗口已贴边，但页面还没加载出来（title=%r，目标 %s）——"
            "请确认 N.E.K.O. 客户端已启动、端口正确", title or "", url or "")

    def _shell_start_now(self) -> bool:
        """拉一次壳：成功返回 True 并开始等窗口；失败置回退。"""
        shell = self._shell
        self._shell_retry_on_open = False
        try:
            started = bool(shell.start())
        except Exception:  # noqa: BLE001
            self.log_shell_exception()
            started = False
        if started:
            self._set_action(ACTION_SHELL_STARTING)
            self._info_log("shell_start", "已拉起壳窗口（第 %d 次）", self._shell_restarts + 1)
            return True
        return self._shell_failed()

    def _shell_failed(self) -> bool:
        """记一次失败：没到上限就排期重拉，到上限就回退官方面板。"""
        with self._lock:
            self._shell_restarts += 1
            count = self._shell_restarts
            max_restarts = int(self._shell_config().get("restart_max", SHELL_RESTART_MAX) or 0)
            self._state.shell_restarts = count
            self._state.shell_active = False
            self._state.shell_hwnd = 0
            self._state.shell_pid = 0
        if max_restarts > 0 and count >= max_restarts:
            self._enter_fallback()
            return False
        self._shell_next_start_at = time.monotonic() + SHELL_RESTART_GAP_SECONDS
        self._set_action(ACTION_SHELL_RESTART)
        self._throttled_log("shell_retry", self._log.warning,
                            "壳窗口第 %d 次启动失败，%.0f 秒后重试",
                            count, SHELL_RESTART_GAP_SECONDS)
        self._set_shell_missing_state()
        self._publish()
        return False

    def _enter_fallback(self) -> None:
        """回退：壳拉不起来 → 恢复官方对话窗，模式标 fallback_official。

        注意：这里**不**把 ``_shell_enabled`` 置 False。``_tick`` 按
        ``mode == fallback_official`` 分流到官方面板分支，壳启用标记保留下来，
        用户把模式切回 docked 时才能重新拉壳。
        """
        self._restore_official()
        with self._lock:
            self._state.mode = DockMode.FALLBACK_OFFICIAL.value
            self._state.last_error = ACTION_SHELL_UNAVAILABLE
            self._state.last_action = ACTION_SHELL_UNAVAILABLE
            self._state.shell_active = False
            self._state.shell_hwnd = 0
            self._state.shell_pid = 0
            self._fallback_notified = True
            self._client_hwnd = 0
            self._targets = []
            self._last_applied = None
            self._prev_rect = None
        self._log.warning("壳窗口连续 %d 次启动失败，回退到官方对话窗", self._shell_restarts)
        self._set_shell_missing_state()
        self._publish(force=True)

    def _set_shell_missing_state(self) -> None:
        """宿主/壳窗口还没就绪时的状态。宿主分支下不要把 client_hwnd 清成 0：
        ``_handle_docked_or_detached`` 靠它判断"前台是不是我们的窗口"，清掉会让
        刚贴好的窗口被自己判成"前台不是客户端"而藏掉。"""
        with self._lock:
            if self._host is not None and self._host_ready:
                self._state.target_rect = None
                self._state.phase = "shell"
                return
            self._state.client_found = False
            # 宿主分支下不要清 client_hwnd：``_handle_docked_or_detached`` 靠它判断
            # "前台是不是我们的窗口"，清掉会让刚贴好的窗口被自己判成"前台不是客户端"
            # 而藏掉（实测踩过）。非宿主分支保持原样。
            if self._host is None:
                self._state.client_hwnd = 0
            self._state.target_rect = None
            self._state.client_rect = None
            self._state.phase = "shell"

    def _hide_official(self, settings: Mapping[str, Any], now: float) -> None:
        """把官方对话窗藏起来（每 2 秒最多一次）。只藏 Terminal 那块，桌宠/全屏终端不碰。

        必须排除壳窗口本身：壳进程是 msedge.exe，但 ``find_client_window`` 的兜底
        分支是按面积挑的，一旦调用方把进程名配成 ``msedge``，它就会把**我们自己的壳**
        当成官方对话窗藏掉（实测 2026-12-10：壳刚贴好就被自己藏了）。这里做双重保险：
        1. 再拿一次壳当前窗口句柄，同句柄直接跳过；
        2. 找到的窗口若是壳进程集合里的，也跳过。
        """
        if not bool(self._shell_config().get("hide_official_chat", True)):
            return
        if now - self._last_hide_at < SHELL_HIDE_THROTTLE_SECONDS:
            return
        # 施工单 v2 §6：本进程自己的窗口一律不算"官方对话窗"（手动 python 调试时会自伤）。
        # 只有能证明"窗口属于别的进程"时才拦；判断不出来（假后端 / 非 Windows）就放行，
        # 后面还有"排除壳窗口"的两道保险。
        try:
            owned_externally = win32.client_owned_by_external_process(
                str(settings.get("client_match", "N.E.K.O")))
            if owned_externally is False:
                return
        except Exception:  # noqa: BLE001
            self._log.debug("官方对话窗归属判断失败", exc_info=True)
        shell = self._shell
        shell_hwnd = 0
        shell_pids: set[int] = set()
        try:
            shell_hwnd = int(getattr(shell, "hwnd", 0) or 0)
            if hasattr(shell, "pids"):
                shell_pids = set(shell.pids())
        except Exception:  # noqa: BLE001
            self._log.debug("取壳窗口信息异常", exc_info=True)
        hwnd = 0
        try:
            # 必须限定"官方客户端进程 + Terminal 标题"：只按 client_match 找的话，
            # 壳窗口标题 'YUI Terminal - Project N.E.K.O.' 同样命中关键词，
            # 会把我们自己刚贴好的壳当成官方对话窗藏掉（实测 2026-12-10）。
            hwnd = int(win32.find_client_window(
                str(settings.get("client_match", "N.E.K.O")),
                target_process="N.E.K.O",
                target_title="Terminal",
            ))
        except Exception:  # noqa: BLE001
            self._log.debug("查找官方对话窗异常", exc_info=True)
        if not hwnd:
            return
        if hwnd == shell_hwnd:
            return
        if shell_pids:
            try:
                if int(win32.process_id(hwnd)) in shell_pids:
                    return
            except Exception:  # noqa: BLE001
                pass
        self._last_hide_at = now
        with self._lock:
            self._official_hwnd = hwnd
            self._official_hidden = True
            self._state.official_hidden = True
        if win32.is_window_visible(hwnd):
            win32.hide(hwnd)
            self._info_log("hide_official", "已隐藏官方对话窗 hwnd=%s", hwnd)

    def _restore_official(self) -> None:
        """恢复被我们藏起来的官方对话窗（回退 / 退出 / 用户关壳时调用）。"""
        with self._lock:
            hwnd = self._official_hwnd
            hidden = self._official_hidden
            self._official_hidden = False
            self._state.official_hidden = False
        if not hwnd or not hidden:
            return
        try:
            if win32.is_window(hwnd):
                win32.show_no_activate(hwnd)
                self._info_log("restore_official", "已恢复官方对话窗 hwnd=%s", hwnd)
        except Exception:  # noqa: BLE001
            self._log.debug("恢复官方对话窗异常", exc_info=True)

    def _shell_page_available(self, settings: Mapping[str, Any]) -> tuple[bool, str]:
        """探测对话页能不能访问（客户端没起 / 端口变了时别去拉一个空壳）。"""
        shell = self._shell
        try:
            port = int(shell.resolve_port())
        except Exception:  # noqa: BLE001
            port = 0
        if not port:
            return (False, "读不到客户端端口")
        try:
            page = str(getattr(shell, "page", "") or "/chat")
            url = f"http://127.0.0.1:{port}{page if page.startswith('/') else '/' + page}"
            with urllib.request.urlopen(url, timeout=SHELL_PORT_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                if int(status) >= 400:
                    return (False, f"对话页返回 {status}（客户端可能还没起）")
        except (urllib.error.URLError, OSError, ValueError):
            return (False, f"对话页不可达 http://127.0.0.1:{port}")
        return (True, "")

    def log_shell_exception(self) -> None:
        self._log.exception("壳窗口启动器异常")

    # -- 状态与日志 ------------------------------------------------------
    def _set_action(self, action: str) -> None:
        with self._lock:
            if self._state.last_action != action:
                self._state.last_action = action

    def _should_log_moves(self) -> bool:
        with self._lock:
            return bool(self._settings.get("debug_log", False))

    def _publish(self, force: bool = False) -> None:
        """状态有变化才回调，避免面板每秒被刷新几十次。"""
        with self._lock:
            payload = self._state.to_dict()
            if not force and payload == self._last_published:
                return
            self._last_published = dict(payload)
        callback = self._on_state
        if callback is None:
            return
        try:
            callback(DockState(**payload))
        except Exception:  # noqa: BLE001 - 回调出问题不能影响轮询
            self._log.debug("状态回调异常", exc_info=True)

    def _info_log(self, key: str, message: str, *args: Any) -> None:
        self._throttled_log(key, self._log.info, message, *args)

    def _throttled_log(
        self,
        key: str,
        logger_method: Callable[..., Any],
        message: str,
        *args: Any,
    ) -> None:
        """同一原因 10 秒一条，别每 120ms 刷一行日志。"""
        now = time.monotonic()
        last = self._last_log_at.get(key, 0.0)
        if now - last < LOG_THROTTLE_SECONDS:
            return
        self._last_log_at[key] = now
        try:
            logger_method(message, *args)
        except Exception:  # noqa: BLE001 - 某些宿主 logger 的格式化可能挑食
            try:
                self._log.info("%s %s", message, args)
            except Exception:  # noqa: BLE001
                pass
