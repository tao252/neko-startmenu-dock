"""猫娘坞看门狗（Python 版，由计划任务每分钟唤醒一次，跑完立刻退出）。

为什么从 PowerShell + wscript 换成这个：
  pwsh 在这台机器上冷启动就要 6 秒，经 wscript 静默调起时还会挂住不退出
  （13:15 那个 pwsh 挂了 4 分钟，把任务计划的实例堆成"已在运行"，
   后续每分钟的触发全部撞车）。pythonw 启动 0.1 秒、不开控制台，
  进程表的查询走 kernel32 快照，不惊动 WMI。

规则：N.E.K.O 在跑 + 坞没跑 -> 起坞；N.E.K.O 不在 + 坞在跑 -> 通知收工；
      收工信号放了一分钟还没走 -> 强杀。
"""

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import time
import traceback

ROOT = os.path.join(os.environ["LOCALAPPDATA"], "NekoDockHost")
RUNNER = os.path.join(ROOT, "runner")
WATCH = os.path.join(ROOT, "watch")
LOG = os.path.join(WATCH, "watch.log")
STOP_FLAG = os.path.join(RUNNER, "run", "stop.flag")
PID_FILE = os.path.join(RUNNER, "run", "dock.pid")
PY = os.path.join(os.environ["LOCALAPPDATA"], "Python", "bin", "python.exe")

GAME_EXE = "N.E.K.O.exe"
TH32CS_SNAPPROCESS = 0x00000002
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def snapshot():
    """返回 [(pid, exe_name), ...]，纯 kernel32 调用，不起子进程。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wt.HANDLE(-1).value or not snap:
        return []
    out = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.append((int(entry.th32ProcessID), entry.szExeFile))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def log(msg):
    os.makedirs(WATCH, exist_ok=True)
    line = "%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
        if os.path.getsize(LOG) > 200 * 1024:
            with open(LOG, encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-300:]
            with open(LOG, "w", encoding="utf-8") as f:
                f.writelines(tail)
    except OSError:
        pass


def read_pid():
    try:
        with open(PID_FILE, encoding="utf-8", errors="replace") as f:
            raw = f.read().strip()
    except OSError:
        return 0
    return int(raw) if raw.isdigit() else 0


def main():
    procs = snapshot()
    game = [p for p, name in procs if name.lower() == GAME_EXE.lower()]
    by_pid = {p: name for p, name in procs}

    dock_pid = read_pid()
    dock_alive = dock_pid and by_pid.get(dock_pid, "").lower().startswith("python")

    # 游戏在跑却还留着停止标记，坞会读到它自己退出，先清掉
    if game and os.path.exists(STOP_FLAG):
        try:
            os.remove(STOP_FLAG)
        except OSError:
            pass

    if game and not dock_alive:
        if not os.path.isfile(PY):
            log("游戏在跑，但找不到 python: %s" % PY)
            return
        subprocess.Popen(
            [PY, "neko_dock.py"],
            cwd=RUNNER,
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        log("检测到 N.E.K.O（%d 个进程），已拉起坞" % len(game))
        return

    if not game and dock_alive:
        if os.path.exists(STOP_FLAG):
            try:
                age = time.time() - os.path.getmtime(STOP_FLAG)
            except OSError:
                age = 0
            if age > 60:
                try:
                    os.kill(dock_pid, 9)
                    log("坞没响应停止标记，已强制结束 (pid %d)" % dock_pid)
                except OSError as exc:
                    log("强杀失败: %s" % exc)
                try:
                    os.remove(STOP_FLAG)
                except OSError:
                    pass
        else:
            with open(STOP_FLAG, "w", encoding="ascii") as f:
                f.write("1")
            log("游戏已退出，已通知坞收工")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("看门狗异常:\n" + traceback.format_exc())
        sys.exit(1)