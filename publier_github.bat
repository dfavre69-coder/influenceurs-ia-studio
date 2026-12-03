@echo off
chcp 65001 >nul
title Publication GitHub - Influenceurs IA Studio
cd /d "%~dp0"
set REPO=influenceurs-ia-studio
where git >nul 2>nul || (echo [ERREUR] git introuvable & pause & exit /b 1)
where gh  >nul 2>nul || (echo [ERREUR] GitHub CLI ^(gh^) introuvable : winget install GitHub.cli & pause & exit /b 1)
gh auth status >nul 2>nul || gh auth login

if not exist LICENSE curl -sL https://www.apache.org/licenses/LICENSE-2.0.txt -o LICENSE

if not exist ".git" (
  git init -b main
  git add .
  git commit -m "Influenceurs IA Studio - premiere version"
  gh repo create %REPO% --public --source . --remote origin --push --description "60 influenceurs IA locaux : portraits ultra realistes, voix uniques et videos avec synchronisation labiale (ComfyUI, Qwen3-TTS, Ollama)"
) else (
  git add .
  git commit -m "Mise a jour %date% %time%"
  git push
)
echo.
echo Depot publie.
pause
