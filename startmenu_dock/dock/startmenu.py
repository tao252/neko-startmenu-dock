"""开始菜单探测（Win10 专用）—— 实现方式按实测改过，不要按"猜的"重写。

实测结论（本机 Windows 10 专业版 19045，1920×1080）
--------------------------------------------------
- 开始菜单窗口：``StartMenuExperienceHost.exe``，类名
  ``Windows.UI.Core.CoreWindow``，标题是中文的 ``启动``（英文系统为 ``Start``），
  rect = ``[0, 0, 1920, 1040]``，也就是**满屏的透明层**。
- 它不在 ``EnumWindows`` 的顶层列表里，枚举不到；但打开时会成为
  ``GetForegroundWindow()`` 的前台窗口，**这条路稳定可靠**（已抓到 hwnd）。
- 因为窗口是满屏层，**窗口矩形拿不到真实面板区域**：面板实际画在左侧
  648×730 那块（从截图量出，顶部 310、底部贴 1040 工作区底）。
  所以面板几何只能来自配置（menu_width_px / menu_height_px / menu_top_px），
  不能从 GetWindowRect 推。
- ``SearchApp.exe`` 的 ``搜索`` 窗口是真实尺寸（实测 784×689），按 Win 后接着
  打字就会跳过去，必须排除。

Win10 面板宽度会随磁贴列数变化（磁贴多了菜单变宽），Win11 则是可以让用户
手动拖大小。两种都不能写死，所以宽度走配置，面板上放「校准」按钮。
Win11 的窗口形态与 Win10 不同，本版本不处理，留 ``supports_win11 = False``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

from . import winapi as win32
from .geometry import DEFAULT_MENU_HEIGHT_PX, DEFAULT_MENU_TOP_PX, DEFAULT_MENU_WIDTH_PX
from .geometry import Rect, resolve_menu_rect

log = logging.getLogger(__name__)

# 实测：中文系统的开始菜单标题是「启动」，英文是 Start
START_MENU_TITLES = {"启动", "start"}
START_MENU_EXES = {"startmenuexperiencehost.exe"}
SEARCH_EXES = {"searchapp.exe"}

# Win11 开始菜单是另一套实现（XAML 岛，可拖动大小），本版本不支持。
supports_win11 = False


@dataclass(frozen=True)
class StartMenuInfo:
    hwnd: int
    rect: Rect
    visible: bool
    source: str = "config"   # rect 的来源：config=按配置算，pixel=像素测量（未实现）

    @property
    def left_top(self) -> tuple[int, int]:
        return (self.rect[0], self.rect[1])

    @property
    def width(self) -> int:
        return self.rect[2] - self.rect[0]

    @property
    def height(self) -> int:
        return self.rect[3] - self.rect[1]

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "rect": list(self.rect),
            "visible": self.visible,
            "source": self.source,
        }


def foreground_owner(settings: Mapping[str, Any] | None = None) -> tuple[int, str]:
    """返回 (前台 HWND, 前台进程名小写)。没有任何窗口时返回 (0, "")。"""
    hwnd = win32.foreground_window()
    if not hwnd:
        return (0, "")
    return (hwnd, win32.process_image_name(hwnd).lower())


def find_start_menu(settings: Mapping[str, Any] | None = None) -> StartMenuInfo | None:
    """当前是不是"开始菜单打开"，是则返回它的面板矩形。

    步骤：
    1. ``fg = user32.GetForegroundWindow()``；
    2. ``exe = winapi.process_image_name(fg)``，小写后判断是否在
       ``START_MENU_EXES``；是则视为开始菜单打开；
       （标题 ``START_MENU_TITLES`` 作二次确认，不作为硬条件）
    3. 若 exe 在 ``SEARCH_EXES``，返回 None —— 那是搜索面板，不跟随；
    4. 计算矩形：left = 显示器左, top = ``menu_top_px``,
       right = ``menu_width_px``, bottom = ``menu_top_px + menu_height_px``；
    5. 用 ``winapi.monitor_work_area(fg)`` 修正：bottom 不能超过工作区底边；
    6. 返回 ``StartMenuInfo(hwnd=fg, rect=..., visible=True, source="config")``。

    注意：前台窗口在开始菜单关闭后仍可能指向它一小会儿（淡出动画），
    上层用去抖（连续两轮一致）再决定显隐。
    """
    settings = settings or {}
    hwnd, exe = foreground_owner(settings)
    if not hwnd or not exe:
        return None

    is_search = exe in SEARCH_EXES
    if is_search:
        # 实测：Win10 按 Win 打开开始菜单后，焦点经常直接落在「搜索」面板上
        # （SearchApp.exe，rect 48,339,832,1040），此时 StartMenuExperienceHost
        # 其实是在后面开着的。如果把它当成"菜单没开"，面板会被误判为收起而隐藏。
        # 所以默认把搜索面板也算作"菜单打开"，几何仍用配置值。
        if not bool(settings.get("search_counts_as_menu", True)):
            return None
    elif exe not in START_MENU_EXES:
        return None

    title = win32.window_text(hwnd).strip().lower()
    if title and not is_search and title not in START_MENU_TITLES:
        # 标题不是「启动 / Start」：可能是开始菜单的其它附属窗口，
        # 不作为硬失败，只记一条 debug，避免误伤。
        log.debug("前台是开始菜单进程但不是主窗口: title=%r", title)

    if not win32.is_visible(hwnd):
        return None

    monitor = win32.monitor_bounds(hwnd)
    rect = resolve_menu_rect(monitor, settings)

    work = win32.monitor_work_area(hwnd)
    left, top, right, bottom = rect
    work_left, work_top, work_right, work_bottom = work
    # 用工作区兜底修正（任务栏在左/上/下时都成立）
    left = max(left, work_left)
    right = min(right, work_right)
    top = max(top, work_top)
    bottom = min(bottom, work_bottom)
    if right <= left or bottom <= top:
        return None

    return StartMenuInfo(hwnd=hwnd, rect=(left, top, right, bottom), visible=True, source="config")


def is_open(info: StartMenuInfo | None) -> bool:
    """开始菜单是否处于打开状态。

    到这里 ``info`` 已经是"从前台窗口判定出来"的，
    真正的去抖放在 DockService 的状态机里做（连续两轮）。
    """
    return info is not None and info.visible


def menu_defaults() -> dict[str, int]:
    """校准按钮的默认值（设置面板用）。"""
    return {
        "menu_width_px": DEFAULT_MENU_WIDTH_PX,
        "menu_height_px": DEFAULT_MENU_HEIGHT_PX,
        "menu_top_px": DEFAULT_MENU_TOP_PX,
    }


def calibrate(settings: Mapping[str, Any] | None = None) -> dict[str, int] | None:
    """校准面板矩形（面板上的「校准」按钮）。

    本版本只做**手动**方案：把当前生效的值原样回显给面板，让用户改数字。
    自动方案（GDI BitBlt 抓屏 + 与菜单关闭时的基准图差分）还没实现：
    像素差分要处理 DWM 阴影（多出 1-2px）与动画中间帧，风险大于收益，
    留到后续版本；``source="pixel"`` 就是为它预留的。
    """
    settings = settings or {}
    monitor_hwnd = win32.foreground_window()
    monitor = win32.monitor_bounds(monitor_hwnd)
    rect = resolve_menu_rect(monitor, settings)
    return {
        "menu_width_px": rect[2] - rect[0],
        "menu_height_px": rect[3] - rect[1],
        "menu_top_px": rect[1] - monitor[1],
    }


def is_fullscreen_foreground() -> tuple[bool, str]:
    """前台是否全屏（全屏游戏/全屏视频）——是则整个服务暂停。

    返回 (是否全屏, 前台进程名)；开始菜单与桌面本身不算全屏。
    """
    hwnd = win32.foreground_window()
    if not hwnd:
        return (False, "")
    exe = win32.process_image_name(hwnd).lower()
    if exe in START_MENU_EXES or exe in {"explorer.exe", "searchapp.exe"}:
        return (False, exe)
    if exe in {"lockapp.exe", "logonui.exe"}:
        # 锁屏：上层应当"不做任何窗口操作"
        return (False, exe)
    return (win32.is_fullscreen_window(hwnd), exe)
