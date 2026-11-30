@echo off
chcp 65001 >nul
title Install XTTS v2
cd /d "%~dp0"
python install_xtts.py
pause
