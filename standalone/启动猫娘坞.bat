@echo off
chcp 65001 >nul
setlocal
set "HERE=%~dp0"
set "PY=%LOCALAPPDATA%\Python\bin\pythonw.exe"
if not exist "%PY%" set "PY=pythonw.exe"

if not exist "%HERE%run" mkdir "%HERE%run"
if exist "%HERE%run\stop.flag" del /q "%HERE%run\stop.flag" >nul 2>&1

start "" "%PY%" "%HERE%neko_dock.py"
echo 猫娘坞已在后台启动（日志：standalone\logs\dock.log）
timeout /t 2 >nul