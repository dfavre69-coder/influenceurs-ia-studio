@echo off
chcp 65001 >nul
title Influenceurs IA Studio - Installation
cd /d "%~dp0"
echo ============================================================
echo   Influenceurs IA Studio - installation
echo ============================================================

where python >nul 2>nul || (echo [ERREUR] Python 3.10+ introuvable. Installe-le depuis python.org & pause & exit /b 1)

if not exist ".venv\Scripts\python.exe" (
  echo [1/4] Creation de l'environnement .venv...
  python -m venv .venv || (echo [ERREUR] creation du venv & pause & exit /b 1)
)
echo [2/4] Installation des dependances...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q || (echo [ERREUR] pip & pause & exit /b 1)

echo [3/4] Verification des outils...
where ffmpeg >nul 2>nul && (echo   ffmpeg : OK) || (echo   ffmpeg : ABSENT - installe-le : winget install Gyan.FFmpeg)
set "CLAUDE_EXE="
for /f "delims=" %%C in ('.venv\Scripts\python.exe tools\claude_path.py 2^>nul') do set "CLAUDE_EXE=%%C"
if defined CLAUDE_EXE echo   Claude Code : OK - "%CLAUDE_EXE%" - les scripts seront ecrits par Claude (abonnement)
if not defined CLAUDE_EXE echo   Claude Code : absent - les scripts seront ecrits par Ollama
where ollama >nul 2>nul && (
  echo   Ollama : OK
  if defined CLAUDE_EXE (echo   Modele Ollama de secours non telecharge : Claude Code suffit) else (ollama list | findstr /i "gemma4:12b" >nul || (echo   Telechargement du modele gemma4:12b... & ollama pull gemma4:12b))
) || (echo   Ollama : ABSENT - necessaire pour ecrire les scripts : https://ollama.com)

echo [4/4] Detection de Qwen3-TTS et ComfyUI + modeles Z-Image Turbo...
".venv\Scripts\python.exe" tools\configurer.py

echo.
echo Installation terminee. Lance l'application avec lancer.bat
echo (au premier lancement : 60 influenceurs, 60 portraits et 60 voix sont crees,
echo  et l'animation labiale LTX-2.3 s'installe toute seule - environ 40 Go de modeles).
pause
