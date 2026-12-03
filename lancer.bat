@echo off
chcp 65001 >nul
title Influenceurs IA Studio
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Lance d'abord install.bat & pause & exit /b 1)
".venv\Scripts\python.exe" app.py
pause
