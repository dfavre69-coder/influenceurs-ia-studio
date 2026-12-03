@echo off
chcp 65001 >nul
title Reparation des videos
cd /d "%~dp0"
".venv\Scripts\python.exe" tools\reparer_videos.py
pause
