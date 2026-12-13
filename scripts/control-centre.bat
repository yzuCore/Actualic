@echo off
rem The animated control centre. Add --vps for the deployed bots or --demo for simulated data;
rem --shell for the line-based shell, --record to record, --replay <file> to play a recording back.
cd /d "%~dp0.."
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -B -m management.control_centre %*
) else (
    py -3.14 -B -m management.control_centre %*
)
