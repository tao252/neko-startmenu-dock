import dis
import sys
import types

p = r"startmenu_dock/dock/geometry.py"
m = types.ModuleType("dbg")
m.__file__ = p
sys.modules["dbg"] = m
exec(compile(open(p, "rb").read().decode("utf-8"), p, "exec"), m.__dict__)

ops = list(dis.get_instructions(m.compute_target_rect))
# 打印从 work_top 比较开始到末尾的全部指令（带 offset 和跳转目标）
started = False
for ins in ops:
    if ins.opname == "STORE_FAST" and ins.argval == "max_height":
        started = True
    if started:
        print(ins.offset, ins.positions.lineno if ins.positions else None, ins.opname, ins.argval)
print("code size", len(m.compute_target_rect.__code__.co_code))
print("co_consts tail", m.compute_target_rect.__code__.co_consts[-6:])
