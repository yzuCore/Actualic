@echo off
rem Watch and manage the production and beta bots on the VPS.
call "%~dp0..\scripts\open-app.bat" "Actualic Control Centre" management.control_centre --vps %*
