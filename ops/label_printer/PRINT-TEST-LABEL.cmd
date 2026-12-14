@echo off
setlocal
cd /d "%~dp0"
title TechHub - local 4x6 test
if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" label_agent.py test
pause
exit /b
:setup
echo Run SETUP.cmd first.
pause
exit /b 1
