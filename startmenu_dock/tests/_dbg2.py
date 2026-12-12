import sys
import types

p = r"startmenu_dock/dock/geometry.py"
m = types.ModuleType("dbg")
m.__file__ = p
sys.modules["dbg"] = m
exec(compile(open(p, "rb").read().decode("utf-8"), p, "exec"), m.__dict__)

# 手工重放完整函数体（与源码同序），逐阶段打印 top/height
work_left, work_top, work_right, work_bottom = 0, 0, 1920, 1040
menu_left, menu_top, menu_right, menu_bottom = 0, 310, 648, 1040
tiles_right, gap = 648, 0
client_width, client_height = 490, 920

left = menu_left + tiles_right + gap
left = max(left, work_left)
if left > work_right - 1:
    left = max(work_left, work_right - 1)
right = left + client_width
if right > menu_right:
    right = menu_right
if right > work_right:
    right = work_right
if right < left:
    right = left

height_mode = "match"
fixed_height = 720
menu_height = 730
configured_height = 0
base_height = client_height if configured_height <= 0 else configured_height
height = base_height
max_height = max(1, work_bottom - work_top)
align = "top"
top = menu_top
print("stage1 height", height, "top", top)
print("stage2 height", height, "top", top, "left right", left, right)
