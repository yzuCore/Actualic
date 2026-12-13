@echo off
setlocal
cd /d "%~dp0.."
if exist ".venv\Scripts\actualic-control-centre.exe" (
    start "" ".venv\Scripts\actualic-control-centre.exe" --bot-folder "%CD%" %*
    exit /b
)
py -3.14 -c "import actualic_control_centre" >nul 2>&1
if errorlevel 1 (
    echo Install the Actualic Control Centre app in your bot's Python environment first.
    echo For the included terminal app, open "Open Control Centre.bat" at the top of this checkout.
    pause
    exit /b 1
)
start "" pyw.exe -3.14 -B -m actualic_control_centre --bot-folder "%CD%" %*
