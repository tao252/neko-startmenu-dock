# v0.3.0
"""dock.host —— 与 WebView2 宿主进程（NekoDockHost.exe）的通信层。

只做一件事：把 ``HostClient`` 暴露给 ``dock.service``。service 不 import 本模块的
内部实现，方便单测塞假宿主（施工单 v2 §3：Python 管时机，C# 管样子）。
"""

from .client import HostClient, encode_command, parse_event

__all__ = ["HostClient", "encode_command", "parse_event"]
