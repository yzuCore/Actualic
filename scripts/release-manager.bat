@echo off
cd /d "%~dp0.."
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -B -m management.control_centre --vps --releases %*
) else (
    py -3.14 -B -m management.control_centre --vps --releases %*
)
