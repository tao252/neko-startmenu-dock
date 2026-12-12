"""geometry.py 单元测试（M1）。

纯计算，不需要 Windows、不需要客户端、也不需要宿主 SDK：

    python startmenu_dock/tests/test_geometry.py -v
    # 或（pytest 环境，从仓库根目录）
    pytest startmenu_dock/tests/test_geometry.py -q

覆盖施工单第 9 节验收里与几何有关的部分：
1. 贴菜单右缘落位（左 648 / 顶 310 / 底 1040）；
2. 超宽截断（不盖到菜单外面）；
3. 125% / 150% 缩放（物理像素坐标下结果不变）；
4. 任务栏在左/上（用工作区修正）；
5. 多显示器（副屏原点不是 0,0）；
6. is_near 吸附判定。
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import unittest

# geometry.py 是纯计算模块：这里按文件路径直接加载它，
# 不经过 startmenu_dock/__init__.py（那里要 import 宿主 SDK）。
_HERE = os.path.dirname(os.path.abspath(__file__))
_GEOMETRY_PATH = os.path.join(os.path.dirname(_HERE), "dock", "geometry.py")


def _load_geometry():
    """每次都从磁盘重新读源码，绝不使用 __pycache__。

    开发机上曾出现"改完源码、测试仍跑旧字节码"的情况（CPython 3.14 的
    hash-based pyc 校验与编辑时间同秒时可能命中旧缓存）。这里直接读字节、
    显式 UTF-8 解码，绕开整个缓存机制。
    """
    with open(_GEOMETRY_PATH, "rb") as fh:
        data = fh.read()
    module = sys.modules.get("smd_geometry_under_test")
    if module is None:
        spec = importlib.util.spec_from_file_location(
            "smd_geometry_under_test", _GEOMETRY_PATH
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        # dataclass 需要能在 sys.modules 里找到自己的模块
        sys.modules[spec.name] = module
    module.__dict__["_SOURCE_SHA1"] = hashlib.sha1(data).hexdigest()
    code = compile(data.decode("utf-8"), _GEOMETRY_PATH, "exec")
    exec(code, module.__dict__)
    return module


geometry = _load_geometry()

DEFAULT_SETTINGS_SNAPSHOT = geometry.DEFAULT_SETTINGS_SNAPSHOT
ScreenContext = geometry.ScreenContext
compute_target_rect = geometry.compute_target_rect
is_near = geometry.is_near
is_same_rect = geometry.is_same_rect
rect_to_dict = geometry.rect_to_dict
resolve_menu_rect = geometry.resolve_menu_rect

# 本机实测（1920×1080，任务栏在下）：
MONITOR = (0, 0, 1920, 1080)
WORK_AREA = (0, 0, 1920, 1040)


def settings(**overrides):
    base = dict(DEFAULT_SETTINGS_SNAPSHOT)
    base.update(overrides)
    return base


class ResolveMenuRectTest(unittest.TestCase):
    def test_default_menu_rect_matches_measurement(self):
        self.assertEqual(resolve_menu_rect(MONITOR, settings()), (0, 310, 648, 1040))

    def test_menu_bottom_clamped_to_monitor(self):
        rect = resolve_menu_rect(MONITOR, settings(menu_top_px=900, menu_height_px=730))
        self.assertEqual(rect[3], 1080)

    def test_menu_top_clamped_inside_monitor(self):
        rect = resolve_menu_rect(MONITOR, settings(menu_top_px=5000))
        self.assertLess(rect[1], rect[3])

    def test_second_monitor_offsets_menu(self):
        rect = resolve_menu_rect((1920, 0, 3840, 1080), settings())
        self.assertEqual(rect, (1920, 310, 2568, 1040))


class ComputeTargetRectTest(unittest.TestCase):
    def screen(self, monitor=MONITOR, work=WORK_AREA, menu=None):
        return ScreenContext(
            monitor=monitor,
            work_area=work,
            start_menu=menu or resolve_menu_rect(monitor, settings()),
        )

    def test_lands_right_of_tiles(self):
        """工作场景 A：左 648（菜单右缘）/ 顶 310 / 底 1040。"""
        rect = compute_target_rect(self.screen(), (490, 920), settings())
        self.assertEqual(rect, (648, 310, 1138, 1040))

    def test_keeps_user_width(self):
        """用户把窗口改成 350×630 后，插件不得改宽。"""
        rect = compute_target_rect(self.screen(), (350, 630), settings())
        self.assertEqual(rect[0], 648)
        self.assertEqual(rect[2] - rect[0], 350)

    def test_wide_client_clamped_to_work_area(self):
        """面板在菜单右缘外侧时不再按菜单截断，只受工作区限制。

        2026-12-09 修正：菜单真实宽度 648 且磁贴占满，648/648 的配置下
        旧规则会把可用宽度算成 0。
        """
        rect = compute_target_rect(self.screen(), (1600, 700), settings())
        self.assertEqual(rect[0], 648)
        self.assertEqual(rect[2], WORK_AREA[2])

    def test_gap_is_applied(self):
        rect = compute_target_rect(self.screen(), (400, 700), settings(gap_px=12))
        self.assertEqual(rect[0], 660)

    def test_tiles_right_shift(self):
        rect = compute_target_rect(self.screen(), (400, 700), settings(tiles_right_px=800))
        self.assertEqual(rect[0], 800)

    def test_align_bottom(self):
        rect = compute_target_rect(self.screen(), (400, 300), settings(align="bottom"))
        self.assertEqual(rect[3], 1040)
        self.assertEqual(rect[1], 740)

    def test_align_stretch_is_centered(self):
        rect = compute_target_rect(self.screen(), (400, 300), settings(align="stretch"))
        self.assertEqual(rect[1], 310 + (730 - 300) // 2)

    def test_fixed_height(self):
        rect = compute_target_rect(
            self.screen(), (400, 300), settings(height_mode="fixed", fixed_height=500)
        )
        self.assertEqual(rect[3] - rect[1], 500)

    def test_fixed_height_too_tall_is_clamped_to_the_panel_area(self):
        """fixed_height 比菜单区域还高时，收到菜单区域高度，绝不撑出屏幕。"""
        rect = compute_target_rect(
            self.screen(), (400, 300), settings(height_mode="fixed", fixed_height=2000)
        )
        self.assertEqual(rect[3] - rect[1], 730)
        self.assertEqual(rect[1], 310)
        self.assertLessEqual(rect[3], WORK_AREA[3])

    def test_taller_client_is_clamped_to_the_panel_area(self):
        """客户端比菜单区域还高（如 920）：顶仍贴 310、底停在 1040。"""
        rect = compute_target_rect(self.screen(), (490, 920), settings())
        self.assertEqual(rect, (648, 310, 1138, 1040))

    def test_short_client_keeps_its_height(self):
        """客户端比菜单区域矮时保持原高度，不拉伸。"""
        rect = compute_target_rect(self.screen(), (350, 630), settings())
        self.assertEqual(rect, (648, 310, 998, 940))

    def _scaled_check(self, scale: float) -> None:
        """等比放大屏幕后，"贴边"关系必须仍然成立。

        注意：``menu_top_px`` / ``tiles_right_px`` 是相对菜单左上角的
        **物理像素偏移**，不是按比例缩放的量（本机 125% 实测菜单矩形仍是
        物理 0,310,648,1040）。所以这里只断言与具体屏幕大小无关的硬指标：
        左边 = 菜单右缘、顶边 = 菜单顶、不越出可用区。
        """
        monitor = (0, 0, int(1920 * scale), int(1080 * scale))
        work = (0, 0, int(1920 * scale), int(1040 * scale))
        local = settings(menu_width_px=648, menu_height_px=730, menu_top_px=310, tiles_right_px=648)
        menu = resolve_menu_rect(monitor, local)
        self.assertEqual(menu[1], 310, msg=f"scale={scale}")
        self.assertEqual(menu[3], min(1040, monitor[3]), msg=f"scale={scale}")
        rect = compute_target_rect(
            ScreenContext(monitor, work, menu), (int(490 * scale), 730), local
        )
        self.assertEqual(rect[0], 648, msg=f"scale={scale}")
        self.assertEqual(rect[1], 310, msg=f"scale={scale}")
        self.assertGreaterEqual(rect[2] - rect[0], 0, msg=f"scale={scale}")
        self.assertGreater(rect[2] - rect[0], 0, msg=f"scale={scale}")
        self.assertLessEqual(rect[2], work[2], msg=f"scale={scale}")
        self.assertLessEqual(rect[3], work[3], msg=f"scale={scale}")

    def test_scaling_100(self):
        self._scaled_check(1.0)

    def test_scaling_125(self):
        self._scaled_check(1.25)

    def test_scaling_150(self):
        self._scaled_check(1.5)

    def test_taskbar_on_the_left(self):
        """任务栏在左侧：rcWork.left=60，绝不能把窗口塞到任务栏下面。"""
        work = (60, 0, 1920, 1080)
        rect = compute_target_rect(self.screen(work=work), (490, 920), settings(menu_top_px=0))
        self.assertGreaterEqual(rect[0], 60)

    def test_taskbar_on_the_top(self):
        """任务栏在顶部：rcWork.top=48，窗口顶边不得高于可用区顶边。"""
        work = (0, 48, 1920, 1080)
        rect = compute_target_rect(self.screen(work=work), (490, 920), settings(menu_top_px=10))
        self.assertGreaterEqual(rect[1], 48)

    def test_second_monitor_uses_its_own_origin(self):
        monitor = (1920, 0, 3840, 1080)
        work = (1920, 0, 3840, 1040)
        rect = compute_target_rect(self.screen(monitor, work), (490, 920), settings())
        self.assertEqual(rect, (1920 + 648, 310, 1920 + 1138, 1040))

    def test_tiny_screen_does_not_produce_inverted_rect(self):
        monitor = (0, 0, 800, 600)
        work = (0, 0, 800, 560)
        rect = compute_target_rect(
            self.screen(monitor, work, menu=(0, 100, 700, 560)), (490, 920), settings()
        )
        left, top, right, bottom = rect
        self.assertLess(left, right)
        self.assertLess(top, bottom)
        self.assertLessEqual(right, 800)
        self.assertLessEqual(bottom, 560)

    def test_garbage_settings_fall_back_to_defaults(self):
        rect = compute_target_rect(
            self.screen(),
            (490, 920),
            settings(tiles_right_px="oops", gap_px=None, align="???", height_mode=42),
        )
        self.assertEqual(rect, (648, 310, 1138, 1040))


class IsNearTest(unittest.TestCase):
    TARGET = (648, 310, 1138, 1040)

    def test_exact_position_is_near(self):
        self.assertTrue(is_near(self.TARGET, self.TARGET, 24))

    def test_slightly_off_is_near(self):
        self.assertTrue(is_near((650, 320, 1140, 1050), self.TARGET, 24))

    def test_far_away_is_not_near(self):
        self.assertFalse(is_near((740, 310, 1230, 1040), self.TARGET, 24))

    def test_different_width_does_not_block_snap(self):
        """窗口被拖成别的尺寸后，只要贴着目标边就该吸附。"""
        self.assertTrue(is_near((642, 312, 1002, 912), self.TARGET, 24))

    def test_threshold_zero_only_exact(self):
        self.assertTrue(is_near(self.TARGET, self.TARGET, 0))
        self.assertFalse(is_near((641, 310, 1131, 1040), self.TARGET, 0))


class HelpersTest(unittest.TestCase):
    def test_loaded_source_matches_disk(self):
        """防止再次跑到旧字节码：确认加载的确实是磁盘上这份源码。"""
        with open(_GEOMETRY_PATH, "rb") as fh:
            digest = hashlib.sha1(fh.read()).hexdigest()
        self.assertEqual(geometry.__dict__["_SOURCE_SHA1"], digest)
        self.assertEqual(geometry.__file__, _GEOMETRY_PATH)

    def test_is_same_rect_uses_tolerance(self):
        self.assertTrue(is_same_rect((0, 0, 10, 10), (1, 0, 10, 9)))
        self.assertFalse(is_same_rect((0, 0, 10, 10), (2, 0, 10, 10)))
        self.assertFalse(is_same_rect(None, (0, 0, 10, 10)))

    def test_rect_to_dict(self):
        self.assertEqual(
            rect_to_dict((648, 310, 1138, 1040)),
            {"left": 648, "top": 310, "right": 1138, "bottom": 1040, "width": 490, "height": 730},
        )
        self.assertIsNone(rect_to_dict(None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
