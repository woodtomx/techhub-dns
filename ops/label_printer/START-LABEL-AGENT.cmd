@echo off
setlocal
cd /d "%~dp0"
title TechHub DEV - Brother sandbox labels - keep open
if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" -u label_agent.py run
pause
exit /b
:setup
echo Run SETUP.cmd first.
pause
exit /b 1
