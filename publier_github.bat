@echo off
chcp 65001 >nul
setlocal EnableExtensions
title Publication GitHub - Influenceurs IA Studio
cd /d "%~dp0"
set REPO=influenceurs-ia-studio

rem ---- git et GitHub CLI : installés automatiquement s'ils manquent (winget)
rem (pas de blocs entre parentheses ici : un PATH contenant « (x86) » les casserait)
where git >nul 2>nul && goto :git_ok
echo git introuvable : installation...
winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
set "PATH=%PATH%;%ProgramFiles%\Git\cmd"
:git_ok
where gh >nul 2>nul && goto :gh_ok
echo GitHub CLI introuvable : installation...
winget install --id GitHub.cli -e --source winget --accept-package-agreements --accept-source-agreements
set "PATH=%PATH%;%ProgramFiles%\GitHub CLI"
:gh_ok
where git >nul 2>nul || (echo [ERREUR] git toujours introuvable : ferme cette fenetre et relance publier_github.bat & pause & exit /b 1)
where gh  >nul 2>nul || (echo [ERREUR] gh toujours introuvable : ferme cette fenetre et relance publier_github.bat & pause & exit /b 1)

rem ---- connexion à GitHub (une seule fois par machine)
gh auth status >nul 2>nul || gh auth login --web --git-protocol https
gh auth setup-git >nul 2>nul
git config user.name  >nul 2>nul || for /f "delims=" %%U in ('gh api user -q .login') do git config --global user.name "%%U"
git config user.email >nul 2>nul || for /f "delims=" %%U in ('gh api user -q .login') do git config --global user.email "%%U@users.noreply.github.com"

if not exist LICENSE curl -sL https://www.apache.org/licenses/LICENSE-2.0.txt -o LICENSE

if exist ".git" goto :update

git init -b main
rem Le dépôt existe déjà sur GitHub (publié depuis une autre machine) ? On s'y raccroche sans rien écraser.
gh repo view %REPO% >nul 2>nul && goto :attach

git add .
git commit -m "Influenceurs IA Studio - premiere version"
gh repo create %REPO% --public --source . --remote origin --push --description "60 influenceurs IA locaux : portraits ultra realistes, voix uniques et videos avec synchronisation labiale (ComfyUI, Qwen3-TTS, Ollama)"
goto :done

:attach
for /f "delims=" %%U in ('gh repo view %REPO% --json url -q .url') do set "URL=%%U"
echo Depot existant : %URL%
git remote add origin "%URL%.git"
git fetch origin main || (echo [ERREUR] recuperation du depot impossible & pause & exit /b 1)
git reset --soft origin/main
git branch --set-upstream-to=origin/main main >nul 2>nul

:update
git add .
git commit -m "Mise a jour %date% %time%" || echo Rien de nouveau a publier.
git pull --rebase origin main >nul 2>nul
git push -u origin main || (echo [ERREUR] envoi vers GitHub impossible & pause & exit /b 1)

:done
echo.
echo Depot publie.
pause
