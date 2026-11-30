@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"

echo ============================================
echo   Proactive assistant - OODA + pgvector
echo ============================================

REM --- 1. PostgreSQL: start the service if it is not running ---
sc query pg-assistant 2>nul | find "RUNNING" >nul
if errorlevel 1 (
    echo Starting service pg-assistant...
    net start pg-assistant
    if errorlevel 1 (
        echo ERROR: service pg-assistant did not start.
        echo Run this bat as Administrator, or start it manually:
        echo   Start-Service pg-assistant
        pause
        exit /b 1
    )
    timeout /t 5 /nobreak >nul
)
echo PostgreSQL: RUNNING

REM --- 2. Environment ---
set "ASSISTANT_DATABASE_URL=postgresql://assistant:assistant@127.0.0.1:5432/assistant"
set "PYTHONPATH=%ROOT%src"
set "PYTHONIOENCODING=utf-8"

REM --- 3. Check Python ---
where python >nul 2>&1
if errorlevel 1 (
    echo ERROR: python not found in PATH.
    pause
    exit /b 1
)

REM --- 4. Run CLI ---
echo.
python "%ROOT%src\assistant\main.py"
echo.
pause
