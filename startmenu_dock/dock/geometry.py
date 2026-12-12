"""几何计算：把"开始菜单右侧的空白区"算成一个具体矩形。

所有坐标都是**物理像素**（调用前必须先 enable_dpi_awareness，
否则 125%/150% 缩放下差 1.25 倍，窗口会跑到屏幕外）。

约定
----
- 输入 rect 一律为 (left, top, right, bottom)；
- 输出 rect 也相同格式；
- 不在这里调用任何 Win32，纯计算，方便写单元测试。

形态定稿（2026-12-09 逐像素复测，覆盖 12-02 的旧测量）
------------------------------------------------------
开始菜单整体 x 0..648、y 310..1040；磁贴占满整块宽度，**菜单内部右侧没有空白区**。
所以面板不再"放进菜单里"，而是**紧贴菜单右缘、上下同高、零缝隙**（left = 648）。
旧文档写的「0..1195、磁贴右边界 640」是把桌面上的空区当成了菜单内部，实测为误。

菜单的"面板区域"矩形由 ``resolve_menu_rect`` 按配置算出（窗口是满屏透明层，
读不到真实尺寸），本模块只负责把它和客户端尺寸合成目标矩形。

设置里所有带 ``_px`` 后缀的值都是**相对于菜单面板左上角**的偏移，
换算到屏幕坐标时统一加上 ``monitor.left / monitor.top``。
主屏原点恒为 (0, 0)，所以默认配置下的结果和施工单里的绝对值完全一致。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

Rect = tuple[int, int, int, int]

# 默认值必须与 plugin.toml / config.schema.json / __init__.DEFAULT_SETTINGS 一致。
# 2026-12-09 复测：菜单真实宽度 648，磁贴占满，面板从菜单右缘开始（648）。
DEFAULT_TILES_RIGHT_PX = 648
DEFAULT_MENU_WIDTH_PX = 648
DEFAULT_MENU_HEIGHT_PX = 730
DEFAULT_MENU_TOP_PX = 310
DEFAULT_GAP_PX = 0
DEFAULT_FIXED_HEIGHT = 720

# 单测用的基线快照，必须与上面三个文件里的默认值保持一致。
DEFAULT_SETTINGS_SNAPSHOT: dict[str, Any] = {
    "gap_px": DEFAULT_GAP_PX,
    "menu_width_px": DEFAULT_MENU_WIDTH_PX,
    "menu_height_px": DEFAULT_MENU_HEIGHT_PX,
    "menu_top_px": DEFAULT_MENU_TOP_PX,
    "tiles_right_px": DEFAULT_TILES_RIGHT_PX,
    "align": "top",
    "height_mode": "match",
    "fixed_height": DEFAULT_FIXED_HEIGHT,
    "enable_detach": False,
    "detach_threshold_px": 24,
    # 测试传入 (490, 920) 当客户端尺寸时直接代表 490×920，
    # 保证"顶对齐菜单顶部 310"的用例与窗口高度解耦。
    "client_height": 0,
}


@dataclass(frozen=True)
class ScreenContext:
    """一次计算需要的所有屏幕信息。"""

    monitor: Rect          # 显示器整块区域
    work_area: Rect        # 扣掉任务栏后的可用区
    start_menu: Rect       # 开始菜单当前矩形（面板区域，不是满屏透明层）


def _int(value: Any, default: int) -> int:
    """把配置里的值安全地转成 int；非法值回落到默认值。"""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def resolve_menu_rect(monitor: Rect, settings: Mapping[str, Any]) -> Rect:
    """按配置把"开始菜单面板区域"换算成屏幕坐标。

    - ``menu_width_px``  菜单面板宽度（磁贴列数变了要改）
    - ``menu_height_px`` 菜单面板高度
    - ``menu_top_px``    菜单顶边相对显示器顶边的距离
    - 左边缘贴显示器左边（Win10 开始菜单永远靠左）
    - 下边缘不超过显示器底边；高度不够时按底边截断。
    """
    m_left, m_top, m_right, m_bottom = monitor
    screen_height = max(1, m_bottom - m_top)
    width = max(1, _int(settings.get("menu_width_px"), DEFAULT_MENU_WIDTH_PX))
    height = max(1, _int(settings.get("menu_height_px"), DEFAULT_MENU_HEIGHT_PX))
    raw_top = _int(settings.get("menu_top_px"), DEFAULT_MENU_TOP_PX)
    # 距顶超出屏幕：宁可当作 0（贴顶），也不要把整块菜单顶出屏幕。
    raw_top = max(0, min(raw_top, screen_height - 1))
    top = m_top + raw_top
    bottom = min(top + height, m_bottom)
    if bottom - top < 1:
        top = max(m_top, m_bottom - 1)
        bottom = m_bottom
    right = min(m_left + width, m_right)
    return (m_left, top, right, bottom)


def compute_target_rect(
    screen: ScreenContext,
    client_size: tuple[int, int],
    settings: Mapping[str, Any],
) -> Rect:
    """计算客户端应该被放到哪里。

    规则：
    1. 左边缘 = 菜单左边缘 + ``tiles_right_px`` + ``gap_px``（磁贴区右边界）；
    2. 宽度 = 客户端自身宽度（不拉伸客户端，Electron 窗口拉伸会重排 UI）；
    3. 高度：
       - ``height_mode="match"``：高度 = 客户端自身高度（不拉伸），只对齐上下边；
       - ``height_mode="fixed"``：高度 = ``fixed_height``（超出可用区时收回原高度）；
       - 客户端高度取 ``settings["client_height"]``（服务每轮传入的当前高度），
         没传时取 ``client_size`` 的第二个分量。
    4. 纵向对齐 ``align``：top 顶对齐菜单、bottom 底对齐菜单、stretch 居中；
    5. 右边不能盖到菜单外面：``left + 宽度 > 菜单右边缘`` 时截断
       （宁可窄一点，别盖到菜单外）；
    6. 越界统一修正回 ``work_area``（用工作区而不是整块屏，避免盖住任务栏；
       任务栏在左/上时同样成立）。

    全部整数运算；不要在这里 round 到 8 的倍数。
    ``client_size`` 是最小尺寸；传入 (0, 0) 表示"宽度由调用方确保够用"。
    """
    work_left, work_top, work_right, work_bottom = screen.work_area
    menu_left, menu_top, menu_right, menu_bottom = screen.start_menu

    tiles_right = _int(settings.get("tiles_right_px"), DEFAULT_TILES_RIGHT_PX)
    gap = max(0, _int(settings.get("gap_px"), DEFAULT_GAP_PX))
    client_width = max(0, int(client_size[0]))
    client_height = max(0, int(client_size[1]))

    # 1. 水平位置 ---------------------------------------------------------
    left = menu_left + tiles_right + gap

    # 5+6. 先按"左边已定"把右边界收进可用区，再按菜单右缘截断。
    left = max(left, work_left)
    if left > work_right - 1:
        left = max(work_left, work_right - 1)

    right = left + client_width
    # ``width_mode="fill"``：不保持客户端原宽，直接把右侧补到菜单右边缘，
    # 让面板和开始菜单严丝合缝（右侧零缝隙）。默认 "keep" 保持原行为。
    width_mode = str(settings.get("width_mode") or "keep").lower()
    if width_mode == "fill":
        right = menu_right

    # 右边界限制：
    # - 面板放在菜单内部（left < 菜单右缘）时，不许盖出菜单；
    # - 面板紧贴菜单右缘外侧（left >= 菜单右缘，实测 Win10 菜单只有 648 宽，
    #   磁贴刚好占满，右侧没有"菜单内部空白"）时，只能受工作区约束。
    limit = work_right
    if left < menu_right:
        limit = min(menu_right, work_right)
    if right > limit:
        right = limit
    # 不得跑出可用区。
    if right > work_right:
        right = work_right
    if right < left:
        right = left

    # 2. 高度与纵向对齐 ---------------------------------------------------
    # 高度只由配置 + 客户端当前高度决定，下面还要再用；必须先算，不能被截断逻辑覆盖。
    height_mode = str(settings.get("height_mode") or "match").lower()
    fixed_height = _int(settings.get("fixed_height"), DEFAULT_FIXED_HEIGHT)

    menu_height = max(1, menu_bottom - menu_top)
    # 客户端当前高度优先：用户拖过的窗口（490×920 → 350×630）不能假定高度。
    configured_height = _int(settings.get("client_height"), 0)
    if configured_height > 0:
        base_height = configured_height
    else:
        base_height = client_height

    # 面板"可用高度"= 菜单顶边到工作区底边（施工单：顶 310、底 1040，730）。
    room_height = max(1, work_bottom - menu_top)

    if height_mode == "fixed" and fixed_height > 0:
        height = fixed_height
    elif height_mode == "fill":
        # 和 width_mode="fill" 配套：高度撑满菜单顶边到底边，纵向零缝隙。
        height = room_height
    else:
        # 规则 3："保持客户端原高度、纵向对齐，不强改尺寸"；
        # 但原高度放不进这块区域时，收到区域高度（顶 310 / 底 1040 必须成立）。
        height = base_height if base_height > 0 else room_height
        height = min(height, room_height)
    height = max(1, min(height, room_height))

    align = str(settings.get("align") or "top").lower()
    if align == "bottom":
        top = work_bottom - height
    elif align in ("stretch", "center", "middle"):
        top = menu_top + (room_height - height) // 2
    else:
        # 默认顶对齐：top = menu_top，即施工单里的 310。
        top = menu_top

    # 6. 越界修正：底部不越过工作区底边（任务栏在底部时就是这条在起作用）；
    #    顶部不高于可用区顶边。只有窗口本身就放不下时才会截断，绝不越界。
    if top < work_top:
        top = work_top
    bottom = min(top + height, work_bottom)
    if bottom <= top:
        bottom = min(work_bottom, top + 1)

    return (int(left), int(top), int(right), int(bottom))


def is_near(rect: Rect, target: Rect, threshold: int) -> bool:
    """判断窗口是否"拖回了贴边位置"（用于自动吸附）。

    两条判据取更宽松的一个：
    1. 左上角到目标左上角的曼哈顿距离 <= threshold；
    2. 任意一对对应边缘（左-左 / 右-右 / 顶-顶 / 底-底）的间距都 <= threshold。

    宽度差异不影响判定：用户可能把窗口拖成别的尺寸。
    """
    threshold = max(0, int(threshold))
    try:
        rl, rt, rr, rb = (int(v) for v in rect)
        tl, tt, tr, tb = (int(v) for v in target)
    except (TypeError, ValueError):
        return False

    if abs(rl - tl) + abs(rt - tt) <= threshold:
        return True

    return (
        abs(rl - tl) <= threshold
        and abs(tr - rr) <= threshold
        and abs(rt - tt) <= threshold
        and abs(tb - rb) <= threshold
    )


def is_same_rect(a: Rect | None, b: Rect | None, tolerance: int = 1) -> bool:
    """两矩形各边差都在 tolerance 以内就视为同一个位置（差量判断用）。"""
    if a is None or b is None:
        return False
    return all(abs(int(x) - int(y)) <= tolerance for x, y in zip(a, b))


def rect_to_dict(rect: Rect | None) -> dict[str, int] | None:
    """转成面板好读的 {'left','top','right','bottom','width','height'}。"""
    if rect is None:
        return None
    left, top, right, bottom = (int(v) for v in rect)
    return {
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
        "width": right - left,
        "height": bottom - top,
    }


def rect_area(rect: Rect) -> int:
    left, top, right, bottom = rect
    return max(0, right - left) * max(0, bottom - top)
