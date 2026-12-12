@echo off
chcp 65001 >nul
setlocal
set "HERE=%~dp0"
if not exist "%HERE%run" mkdir "%HERE%run"

type nul > "%HERE%run\stop.flag"
echo 已发送停止指令，正在收尾（会把面板放回原位）...
timeout /t 3 >nul

if exist "%HERE%run\dock.pid" (
    echo 还没退出干净，强制结束。
    set /p PID=<"%HERE%run\dock.pid"
    taskkill /PID %PID% /F >nul 2>&1
    del /q "%HERE%run\dock.pid" >nul 2>&1
)
echo 已停止。