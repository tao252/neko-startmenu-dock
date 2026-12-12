# v0.3.0
"""dock.host —— 与 NekoDockHost.exe（WebView2 宿主）的 stdio 通道。

施工单 v2 §3/§4：Python 决定「在哪、什么时候」，C# 决定「长什么样、放谁的网页」。

    HostClient(host_exe, provider_dir, settings_path, on_event, logger, scale)
        .start() -> bool            # 拉起进程并等到 ready
        .is_alive() -> bool
        .hwnd / .webview_version / .last_error
        .move(x, y, w, h) / .show() / .hide() / .theme(dark) / .zoom(f)
        .select_provider(id, port) / .reload() / .stop()

设计要点（都是踩过的坑）：
1. 一行一个 JSON、UTF-8、flush；每行 ≤ 8 KB。
2. **不阻塞停靠线程**：``start()`` 立刻返回，``ready`` 由后台读线程置位；
   停靠循环只做 ``is_alive()/hwnd`` 这种非阻塞查询。
3. host 崩了按 3 秒间隔重启，最多 3 次；仍失败由 service 回退 v1 的 Edge 壳
   （``shell/launcher.py`` 保留，不许删）。
4. 退出时先关 stdin（host 读到 EOF 会自己收摊），再 terminate/kill。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

DEFAULT_START_GAP = 3.0          # 崩溃后多久重启
DEFAULT_MAX_STARTS = 3           # 最多重启几次（之后回退 Edge）
MAX_LINE = 8192                  # 每行上限 8 KB
READY_WAIT = 6.0                 # start() 内部最多等多久
CREATE_NO_WINDOW = 0x08000000
# WebView2 冷启动实测要 15~30 秒（本机 Edge 被杀软盯得很紧），
# 等窗口/进程的时间必须放宽，否则会被误判成"起不来"而反复重拉。
STOP_QUIT_GRACE = 2.0            # 发 quit + 关 stdin 后等它自己退
STOP_TERM_GRACE = 2.0            # terminate 后再等
KILL_GRACE = 3.0                 # 最后 kill + 等进程真正消失


def max_line() -> int:
    return MAX_LINE


def encode_command(cmd: dict[str, Any]) -> str:
    """下行命令 → 一行 JSON（UTF-8，不带换行）。

    独立的纯函数：``tests/test_host_protocol.py`` 用它校验契约，
    不必启动真进程。
    """
    name = str(cmd.get("cmd") or "")
    payload: dict[str, Any] = {"cmd": name}
    if name == "move":
        for key in ("x", "y", "w", "h"):
            payload[key] = int(cmd.get(key, 0) or 0)
    elif name == "theme":
        payload["dark"] = bool(cmd.get("dark", True))
    elif name == "select_provider":
        payload["id"] = str(cmd.get("id") or "")
        payload["port"] = int(cmd.get("port", 0) or 0)
    elif name == "zoom":
        payload["factor"] = float(cmd.get("factor", 1.0) or 1.0)
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(line.encode("utf-8")) > MAX_LINE:
        raise ValueError(f"命令超过 {MAX_LINE} 字节：{line[:80]}…")
    return line


def parse_event(line: str) -> Optional[dict[str, Any]]:
    """上行事件解析；坏行返回 None（不抛异常，免得一个坏行把读线程搞崩）。"""
    text = (line or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        log.debug("host 上行不是合法 JSON：%r", text[:120])
        return None
    if not isinstance(data, dict):
        return None
    evt = str(data.get("evt") or "")
    if not evt:
        return None
    return data


def default_host_exe(root: str) -> str:
    return os.path.join(root, "dist", "NekoDockHost.exe")


class HostClient:
    """NekoDockHost.exe 的生命周期与命令通道（线程安全）。"""

    def __init__(
        self,
        host_exe: str,
        provider_dir: str,
        settings_path: str,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        logger: logging.Logger | None = None,
        scale: float = 1.0,
        start_gap: float = DEFAULT_START_GAP,
        max_starts: int = DEFAULT_MAX_STARTS,
        data_dir: str = "",
    ) -> None:
        self.host_exe = str(host_exe or "")
        self.provider_dir = str(provider_dir or "")
        self.settings_path = str(settings_path or "")
        self.scale = float(scale or 1.0)
        self.data_dir = str(data_dir or "")
        self.start_gap = float(start_gap)
        self.max_starts = int(max_starts)
        self._on_event = on_event
        self._log = logger or log

        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._stop = False
        self._ready = threading.Event()
        self._starts = 0
        self._next_start_at = 0.0
        self._hwnd = 0
        self._webview = ""
        self.last_error = ""
        self.events: list[dict[str, Any]] = []      # 最近事件（排查用，只留 50 条）

    # --- 属性 ---------------------------------------------------------
    @property
    def hwnd(self) -> int:
        return self._hwnd

    @property
    def webview_version(self) -> str:
        return self._webview

    @property
    def starts(self) -> int:
        return self._starts

    def is_alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def ready(self) -> bool:
        return self._ready.is_set() and self.is_alive()

    def can_retry(self) -> bool:
        """还能不能再拉一次（崩溃重启用）。"""
        return self._starts < self.max_starts

    # --- 生命周期 -----------------------------------------------------
    def start(self, wait_ready: bool = True, timeout: float = READY_WAIT) -> bool:
        """拉起宿主。``wait_ready`` 只等 ready 事件，不阻塞停靠线程太久。"""
        with self._lock:
            if self.is_alive():
                return True
            if self._stop:
                return False
            if not os.path.isfile(self.host_exe):
                self.last_error = f"host 不存在：{self.host_exe}"
                self._log.warning(self.last_error)
                return False
            args = [
                self.host_exe,
                "--provider-dir", os.path.abspath(self.provider_dir),
                "--settings", os.path.abspath(self.settings_path),
                "--scale", f"{self.scale:.4f}",
            ]
            # 数据目录由 Python 侧建好再显式传给宿主：宿主在启动阶段做文件系统探测
            # 会被杀软拖到几十秒（实测），所以它只在目录已存在时直接用。
            if self.data_dir:
                try:
                    os.makedirs(os.path.join(self.data_dir, "profiles"), exist_ok=True)
                    os.makedirs(os.path.join(self.data_dir, "icons"), exist_ok=True)
                    args.extend(["--data-dir", os.path.abspath(self.data_dir)])
                except OSError as exc:
                    self._log.debug("建宿主数据目录失败：%s", exc)
            try:
                self._proc = subprocess.Popen(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0,
                )
            except (OSError, ValueError) as exc:
                self.last_error = f"拉起 host 失败：{exc}"
                self._log.exception(self.last_error)
                self._proc = None
                return False
            self._starts += 1
            self._ready.clear()
            self._hwnd = 0
            self._reader = threading.Thread(
                target=self._read_loop, name="neko-dock-host-reader", daemon=True)
            self._reader.start()
            threading.Thread(target=self._drain_stderr,
                             name="neko-dock-host-stderr", daemon=True).start()
            self._log.info("已拉起 host pid=%s（第 %d 次）", self._proc.pid, self._starts)
        if not wait_ready:
            return True
        got = self._ready.wait(max(0.0, float(timeout)))
        if not got:
            self.last_error = "host 没有在限时内发 ready"
            self._log.warning(self.last_error)
        return got

    def restart(self) -> bool:
        """崩溃重启：先回收旧进程，再隔 ``start_gap`` 拉起。"""
        self.stop_process()
        if not self.can_retry():
            self.last_error = "host 重启次数用完"
            return False
        wait = self._next_start_at - time.monotonic()
        if wait > 0:
            time.sleep(min(wait, self.start_gap))
        self._next_start_at = time.monotonic() + self.start_gap
        # 2026-12-12：这里原来等 ready（READY_WAIT 只有 6 秒）。这台机器上宿主 exe
        # 冷启动 + WebView2 初始化要 13~26 秒，6 秒必然超时 → restart() 返回 False
        # → service 判定"宿主失败" → 回退 Edge 壳另起一套 /chat 完整页面。
        # 结果官方客户端、WebView2 宿主、Edge 壳三个页面同时在跑（两只猫、双份 Live2D、
        # CPU 打满，还会"服务器已断开"）。改成只负责把进程拉起来，ready 交给
        # _host_tick 每轮轮询，绝不阻塞停靠线程。
        return self.start(wait_ready=False)

    def stop(self) -> None:
        """关掉宿主。

        v0.3.1：**先关 stdin 再退出，绝不 Close()**。
        实测坑（2026-12-10）：Python 关管道时，如果宿主自己的读线程还挂在
        ``ReadLine`` 上，收尾会被拖到十几秒。所以顺序固定为：
        写 quit → 关 stdin（宿主读到 EOF）→ 等它自己退 → 不退才 terminate/kill。
        """
        self._stop = True
        self.stop_process()

    def stop_process(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._ready.clear()
            self._hwnd = 0
        if proc is None:
            return
        try:
            if proc.stdin:
                try:
                    # quit 命令 + 关 stdin 双保险：host 的 stdin 读线程看到 EOF 会
                    # 自己收摊；quit 则是显式请求。
                    try:
                        proc.stdin.write(b'{"cmd":"quit"}\n')
                        proc.stdin.flush()
                    except (OSError, ValueError):
                        pass
                    proc.stdin.close()
                except OSError:
                    pass
            if not self._wait_gone(proc, STOP_QUIT_GRACE):
                # 优雅退出没等到（施工单 v2 §4 的 quit/EOF 契约已经试过），
                # 再 terminate、再 kill。最后用"进程真的消失"来判定，
                # 不信 proc.wait()——实测 WebView2 的句柄回收能拖到二十多秒。
                self._log.info("host 未在 %.1fs 内自行退出，强制关闭", STOP_QUIT_GRACE)
                try:
                    proc.terminate()
                except (OSError, ValueError):
                    pass
                if not self._wait_gone(proc, STOP_TERM_GRACE):
                    try:
                        proc.kill()
                    except (OSError, ValueError):
                        pass
                    if not self._wait_gone(proc, KILL_GRACE):
                        self._log.warning("host 进程超时未退出（已 kill），交给系统回收")
        except (OSError, subprocess.SubprocessError):
            self._log.debug("关闭 host 失败", exc_info=True)

    @staticmethod
    def _wait_gone(proc: "subprocess.Popen", timeout: float) -> bool:
        """最多等 ``timeout`` 秒，返回进程是否已经退出（按 poll() 判定）。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return True
            time.sleep(0.05)
        return proc.poll() is not None

    # --- 命令 ---------------------------------------------------------
    def send(self, cmd: dict[str, Any]) -> bool:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            line = encode_command(cmd)
        except ValueError as exc:
            self.last_error = str(exc)
            return False
        try:
            proc.stdin.write((line + "\n").encode("utf-8"))
            proc.stdin.flush()
            return True
        except (OSError, ValueError) as exc:
            self.last_error = f"写命令失败：{exc}"
            self._log.debug(self.last_error, exc_info=True)
            return False

    def move(self, x: int, y: int, w: int, h: int) -> bool:
        return self.send({"cmd": "move", "x": x, "y": y, "w": w, "h": h})

    def show(self) -> bool:
        return self.send({"cmd": "show"})

    def hide(self) -> bool:
        return self.send({"cmd": "hide"})

    def theme(self, dark: bool) -> bool:
        return self.send({"cmd": "theme", "dark": bool(dark)})

    def zoom(self, factor: float) -> bool:
        return self.send({"cmd": "zoom", "factor": float(factor)})

    def select_provider(self, provider_id: str, port: int = 0) -> bool:
        return self.send({"cmd": "select_provider", "id": str(provider_id), "port": int(port)})

    def reload(self) -> bool:
        return self.send({"cmd": "reload"})

    def quit(self) -> bool:
        ok = self.send({"cmd": "quit"})
        self._stop = True
        return ok

    def describe(self) -> dict[str, Any]:
        return {
            "exe": self.host_exe,
            "alive": self.is_alive(),
            "ready": self.ready(),
            "hwnd": self._hwnd,
            "webview": self._webview,
            "starts": self._starts,
            "max_starts": self.max_starts,
            "pid": self._proc.pid if self._proc is not None else 0,
            "error": self.last_error,
        }

    # --- 读线程 -------------------------------------------------------
    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        stream = proc.stdout
        try:
            for raw in iter(stream.readline, b""):
                if self._stop:
                    break
                try:
                    line = raw.decode("utf-8", errors="replace")
                except Exception:                        # noqa: BLE001
                    continue
                event = parse_event(line)
                if event is None:
                    continue
                self._handle_event(event)
        except (OSError, ValueError):
            self._log.debug("host 读线程退出", exc_info=True)
        finally:
            self._ready.clear()
            self._log.info("host 读线程结束：进程已不在")

    def _handle_event(self, event: dict[str, Any]) -> None:
        evt = str(event.get("evt") or "")
        if evt == "ready":
            try:
                self._hwnd = int(event.get("hwnd") or 0)
            except (TypeError, ValueError):
                self._hwnd = 0
            self._webview = str(event.get("webview") or "")
            self._ready.set()
            self._log.info("host 就绪 hwnd=%s webview=%s providers=%s",
                           self._hwnd, self._webview, event.get("providers"))
        elif evt == "crashed":
            self.last_error = str(event.get("why") or "crashed")
            self._log.warning("host 报告崩溃：%s", self.last_error)
        with self._lock:
            self.events.append(event)
            if len(self.events) > 50:
                del self.events[: len(self.events) - 50]
        callback = self._on_event
        if callback is None:
            return
        try:
            callback(event)
        except Exception:                                # noqa: BLE001
            self._log.debug("host 事件回调异常", exc_info=True)

    def _drain_stderr(self) -> None:
        """host 的 stderr 是它自己的日志（winexe 没有控制台），转进我们的调试日志。"""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                text = raw.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._log.debug("host: %s", text)
        except (OSError, ValueError):
            pass
