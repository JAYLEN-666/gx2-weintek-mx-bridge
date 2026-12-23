@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title GX2 - Weintek Modbus-MX Realtime Gateway (127.0.0.1:5020)

set "PYTHON_EXE=python"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
)
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

echo Starting Modbus TCP (127.0.0.1:5020) ^<^-^> MX Component V5 (GX Simulator2) Gateway...
echo Keep this window open while running EasyBuilder Pro Online Simulation.
echo.
"%PYTHON_EXE%" -m gx2_weintek_bridge --host 127.0.0.1 --port 5020 %*
pause
