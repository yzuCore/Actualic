@echo off
rem Actualic's command line, e.g. scripts\actualic.bat doctor or scripts\actualic.bat module list.
rem Opened with nothing after it (double-clicked), it starts the shell, or lists the commands where
rem there's no shell, and keeps the window open.
setlocal
cd /d "%~dp0.."
set "PYTHON=py -3.14"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
if "%~1"=="" (
    rem Releases leave the control centre (and so the shell) out; there, list what this copy can do.
    if exist "management\control_centre\shell.py" (
        %PYTHON% -B -m management.cli shell
    ) else (
        %PYTHON% -B -m management.cli --help
    )
    echo.
    pause
    exit /b 0
)
%PYTHON% -B -m management.cli %*
exit /b %errorlevel%
