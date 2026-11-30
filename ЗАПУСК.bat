@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Lyci

cd /d "%~dp0"

REM --- PostgreSQL for proactive memory (optional) ---
sc query pg-assistant >nul 2>&1
if not errorlevel 1 (
    sc query pg-assistant | find "RUNNING" >nul
    if errorlevel 1 net start pg-assistant >nul 2>&1
)

set "LYCI_EXE=%CD%\ui\src-tauri\target\release\lyci-desktop.exe"
if exist "%LYCI_EXE%" (
    start "" "%LYCI_EXE%"
    exit /b 0
)

echo Lyci Desktop is not built yet.
echo Starting the backend and opening the browser UI...

start "Lyci backend" /min cmd /c "python lyci_assistant\server.py"

set "PORT=8765"

REM Порт читаем на каждой итерации: пока backend стартует, он занимает первый
REM свободный порт из 8765-8784, и старое значение из runtime.json врёт.
for /l %%I in (1,1,60) do (
    for /f "usebackq delims=" %%P in (`python -c "import json,os;print(json.load(open(os.path.join(os.environ['LOCALAPPDATA'],'Lyci','runtime.json'),encoding='utf-8'))['port'])" 2^>nul`) do set "PORT=%%P"
    curl -s --max-time 2 -o nul "http://127.0.0.1:!PORT!/api/health"
    if not errorlevel 1 goto open
    timeout /t 1 /nobreak >nul
)

echo Backend did not respond in 60 seconds. Check Python and the log:
echo %LOCALAPPDATA%\Lyci\logs
pause
exit /b 1

:open
start "" "http://127.0.0.1:%PORT%/"
exit /b 0
