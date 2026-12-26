@echo off
setlocal
cd /d "%~dp0.."
set "PYTHON=py -3.14"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
if "%~1"=="" (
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
