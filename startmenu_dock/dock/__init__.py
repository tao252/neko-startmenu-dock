"""停靠子包：探测开始菜单、算位置、驱动目标窗口。

模块分工（别互相越界）：
- ``winapi``    只做 Win32 调用与窗口枚举，不写业务判断；
- ``startmenu`` 只负责"开始菜单现在开没开、在哪"；
- ``geometry``  纯数学，不碰系统调用，可单测；
- ``service``   状态机与线程，把上面三个拼起来。

v0.2.0（A 路线）：停靠目标可以是一个 Edge ``--app`` 壳窗口（见仓库根的
``shell/launcher.py``）；``service`` 只多一个"壳窗口分支"，几何 / 去抖 / 还原逻辑不变。
``shell`` 那一层不 import 本包，靠 ``service`` 在需要时注入启动器对象，避免循环依赖。
"""

from .geometry import ScreenContext, compute_target_rect, is_near
from .service import DockMode, DockService, DockState
from .startmenu import StartMenuInfo, find_start_menu, is_open

__all__ = [
    "DockMode",
    "DockService",
    "DockState",
    "ScreenContext",
    "StartMenuInfo",
    "compute_target_rect",
    "find_start_menu",
    "is_near",
    "is_open",
]
