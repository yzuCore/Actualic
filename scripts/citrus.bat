@echo off
rem The Citrus Executor, for writing and testing Citrus scripts. Extra words pass through to "python -m citrus",
rem so "scripts\citrus.bat open citrus-scripts\mine.lua" opens that script.
cd /d "%~dp0.."
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY py -3.14 -c "" >nul 2>&1 && set "PY=py -3.14"
if not defined PY python -c "" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo Citrus needs Python 3.14 or newer: https://www.python.org/downloads/
    pause
    exit /b 1
)
%PY% -c "import textual, numpy, lupa" >nul 2>&1
if errorlevel 1 (
    echo The executor needs textual, numpy and lupa.
    choice /m "Install them now from config\requirements-console.txt and config\requirements-citrus.txt"
    if errorlevel 2 exit /b 1
    %PY% -m pip install -r config\requirements-console.txt -r config\requirements-citrus.txt || ( pause & exit /b 1 )
)
%PY% -B -m citrus %*
if errorlevel 1 pause
