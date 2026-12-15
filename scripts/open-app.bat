@echo off
rem Opens one of Actualic's apps: open-app.bat "Name" module [options]. The files in apps\ call this.
setlocal
cd /d "%~dp0.."
set "NAME=%~1"
title %NAME%
set "ARGS="
:next
shift
if "%~1"=="" goto python
set ARGS=%ARGS% %1
goto next

:python
set "PYTHON="
if exist ".venv\Scripts\python.exe" set PYTHON=".venv\Scripts\python.exe"
if not defined PYTHON if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set PYTHON="%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not defined PYTHON (
    py -3.14 -c "" >nul 2>&1
    if not errorlevel 1 set "PYTHON=py -3.14"
)
if not defined PYTHON (
    echo %NAME% needs Python 3.14. Install it from python.org, then open this again.
    pause
    exit /b 1
)
%PYTHON% -c "import discord, dotenv, numpy, psutil, rich, textual" >nul 2>&1
if errorlevel 1 (
    echo %NAME% needs a few Python packages that aren't installed yet.
    choice /c YN /m "Install them now"
    if errorlevel 2 exit /b 1
    %PYTHON% -m pip install -r config\requirements.txt -r config\requirements-console.txt
    if errorlevel 1 (
        echo The packages couldn't be installed. The lines above say why.
        pause
        exit /b 1
    )
)
%PYTHON% -B -m %ARGS%
if errorlevel 1 (
    echo.
    echo %NAME% closed because of a problem. The lines above say what happened.
    pause
    exit /b 1
)
exit /b 0
