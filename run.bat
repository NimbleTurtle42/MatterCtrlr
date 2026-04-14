@echo off
setlocal
cd /d %~dp0

set VENV_PATH=.venv
set PYTHON_EXE=python

if not exist %VENV_PATH% (
    echo [1/4] Creation de l'environnement virtuel Python...
    %PYTHON_EXE% -m venv %VENV_PATH%
    if errorlevel 1 ( echo ERREUR: venv. & pause & exit /b 1 )
    echo [2/4] Installation des dependances Python...
    %VENV_PATH%\Scripts\python -m pip install -r requirements.txt
    if errorlevel 1 ( echo ERREUR: pip install. & pause & exit /b 1 )
) else (
    echo [1/4] Environnement Python OK.
    echo [2/4] OK.
)

if not exist "node_modules\@matter" (
    echo [3/4] Installation des dependances Node.js...
    where node >nul 2>&1
    if errorlevel 1 (
        echo ATTENTION: Node.js introuvable - telechargez sur https://nodejs.org
    ) else (
        npm install
        if errorlevel 1 ( echo ERREUR: npm install. & pause & exit /b 1 )
    )
) else (
    echo [3/4] Dependances Node.js OK.
)

echo [4/4] Demarrage du serveur Matter Hub...
echo      Acces : http://localhost:5000
%VENV_PATH%\Scripts\python app.py %*
if errorlevel 1 ( echo L'application a plante. & pause )
endlocal
