@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Publication GitHub - Influenceurs IA Studio
cd /d "%~dp0"
set "REPO=influenceurs-ia-studio"

rem ---- 0. On publie bien Influenceurs IA Studio (et pas un autre projet dezippe ici par erreur)
if not exist "app.py" goto :pas_le_bon
if not exist "core\jobs.py" goto :pas_le_bon
if exist "filmstudio\production.py" goto :pas_le_bon

rem ---- 1. git et GitHub CLI : installes automatiquement s'ils manquent (winget)
where git >nul 2>nul || (
  echo git introuvable : installation...
  winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
  set "PATH=!PATH!;%ProgramFiles%\Git\cmd"
)
where gh >nul 2>nul || (
  echo GitHub CLI introuvable : installation...
  winget install --id GitHub.cli -e --source winget --accept-package-agreements --accept-source-agreements
  set "PATH=!PATH!;%ProgramFiles%\GitHub CLI"
)
where git >nul 2>nul || goto :manque
where gh  >nul 2>nul || goto :manque

rem ---- 2. Connexion a GitHub (une seule fois par machine)
gh auth status >nul 2>nul || gh auth login --web --git-protocol https
gh auth setup-git >nul 2>nul
set "LOGIN="
for /f "delims=" %%U in ('gh api user -q .login') do set "LOGIN=%%U"
if not defined LOGIN goto :erreur
git config user.name  >nul 2>nul || git config --global user.name "%LOGIN%"
git config user.email >nul 2>nul || git config --global user.email "%LOGIN%@users.noreply.github.com"
if not exist LICENSE curl -sL https://www.apache.org/licenses/LICENSE-2.0.txt -o LICENSE

rem ---- 3. Depot GitHub : toujours LOGIN/influenceurs-ia-studio, quel que soit celui que ce dossier visait avant
gh repo view "%LOGIN%/%REPO%" >nul 2>nul || (
  echo Creation du depot %LOGIN%/%REPO%...
  gh repo create "%REPO%" --public --description "60 influenceurs IA locaux : portraits ultra realistes, voix uniques, videos et voyages dans le temps" || goto :erreur
)
set "URL=https://github.com/%LOGIN%/%REPO%.git"
if not exist ".git" git init -b main >nul

rem ---- Reparations : verrou oublie par un git interrompu, fusion ou rebase restes en plan.
rem      On efface seulement l'etat de git : les fichiers du dossier ne sont jamais touches.
tasklist /fi "imagename eq git.exe" 2>nul | find /i "git.exe" >nul || (if exist ".git\index.lock" del /f /q ".git\index.lock")
for %%F in (MERGE_HEAD MERGE_MSG MERGE_MODE AUTO_MERGE CHERRY_PICK_HEAD REVERT_HEAD) do if exist ".git\%%F" del /f /q ".git\%%F"
if exist ".git\rebase-merge" rmdir /s /q ".git\rebase-merge"
if exist ".git\rebase-apply" rmdir /s /q ".git\rebase-apply"
rem      Fichiers abimes par une fusion ratee (marques de conflit) : on refuse de les publier.
set "CONFLIT="
if exist ".venv\Scripts\python.exe" for /f "delims=" %%F in ('.venv\Scripts\python.exe tools\conflits.py') do set "CONFLIT=%%F"
if defined CONFLIT goto :conflit
git remote get-url origin >nul 2>nul && git remote set-url origin "%URL%" || git remote add origin "%URL%"

rem ---- 4. Le depot recoit EXACTEMENT le contenu de ce dossier : on se place sur son historique
rem      (sans rien recuperer dans le dossier), puis on enregistre l'etat du dossier par-dessus.
rem Depot vide ou recree : on oublie l'ancienne copie locale de son historique
rem Toujours sur la branche main (une operation git interrompue peut laisser HEAD « detache »)
git symbolic-ref HEAD refs/heads/main
git config core.autocrlf false
git ls-remote --exit-code origin main >nul 2>nul || git update-ref -d refs/remotes/origin/main >nul 2>nul
git fetch origin main >nul 2>nul
git rev-parse --verify origin/main >nul 2>nul
if not errorlevel 1 (
  git reset --soft origin/main || goto :erreur
)
git add -A || goto :erreur
git diff --cached --quiet && (echo Rien de nouveau a publier.) || (git commit -q -m "Mise a jour %date% %time%" || goto :erreur)
git push -u origin HEAD:refs/heads/main || goto :erreur
rem ---- Verification : le depot doit maintenant etre exactement a l'etat de ce dossier
git fetch origin main >nul 2>nul
for /f %%H in ('git rev-parse HEAD') do set "LOCAL=%%H"
for /f %%H in ('git rev-parse origin/main') do set "DISTANT=%%H"
if not "%LOCAL%"=="%DISTANT%" goto :erreur

echo.
echo Depot publie : https://github.com/%LOGIN%/%REPO%
pause
exit /b 0

:pas_le_bon
echo.
echo [ERREUR] Ce dossier ne contient pas Influenceurs IA Studio (app.py ou core\ manquant,
echo          ou fichiers de Film Studio presents). Rien n'a ete publie.
echo          Lance publier_github.bat depuis le dossier d'Influenceurs IA Studio.
pause
exit /b 1

:conflit
echo.
echo [ERREUR] Fichier abime par une fusion git ratee : %CONFLIT%
echo          Dezippe a nouveau la derniere version d'Influenceurs IA Studio dans ce dossier,
echo          supprime les dossiers qui n'en font pas partie (filmstudio, tests, docs...), puis relance.
pause
exit /b 1

:manque
echo.
echo git ou GitHub CLI vient d'etre installe : ferme cette fenetre et relance publier_github.bat.
pause
exit /b 1

:erreur
echo.
echo [ERREUR] La publication a echoue (voir les messages ci-dessus).
pause
exit /b 1
