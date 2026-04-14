@echo off
setlocal
cd /d %~dp0

set VENV_PATH=.venv
set PYTHON_EXE=python

if not exist %VENV_PATH% (
    echo [1/3] Creation de l'environnement virtuel Python...
    %PYTHON_EXE% -m venv %VENV_PATH%
    if errorlevel 1 ( echo ERREUR: venv. & pause & exit /b 1 )
    echo [2/3] Installation des dependances Python...
    %VENV_PATH%\Scripts\python -m pip install -r requirements.txt
    if errorlevel 1 ( echo ERREUR: pip install. & pause & exit /b 1 )
) else (
    echo [1/3] Environnement Python OK.
    echo [2/3] OK.
)

if not exist "node_modules\@matter" (
    echo [3/3] Installation des dependances Node.js...
    where node >nul 2>&1
    if errorlevel 1 (
        echo ATTENTION: Node.js introuvable - telechargez sur https://nodejs.org
    ) else (
        npm install
        if errorlevel 1 ( echo ERREUR: npm install. & pause & exit /b 1 )
    )
) else (
    echo [3/3] Dependances Node.js OK.
)

:: Give the process a recognisable name in Task Manager
if not exist "%VENV_PATH%\Scripts\MatterCtrlr.exe" (
    copy "%VENV_PATH%\Scripts\pythonw.exe" "%VENV_PATH%\Scripts\MatterCtrlr.exe" >nul
)

echo Demarrage Matter Hub dans le systray...
start "" %VENV_PATH%\Scripts\MatterCtrlr.exe tray.py
endlocal
