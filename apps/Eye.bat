@echo off
rem The Actualic eye by itself, filling the whole display in Windows Terminal.
where wt >nul 2>&1
if not errorlevel 1 if "%~1"=="" (
    start "" wt -F --title "Actualic Eye" cmd /c "%~f0" here
    exit /b 0
)
set "REST=%*"
if "%~1"=="here" set "REST="
call "%~dp0..\scripts\open-app.bat" "Actualic Eye" management.control_centre --eye %REST%
