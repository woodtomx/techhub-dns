@echo off
setlocal
cd /d "%~dp0"
title TechHub - 4x6 alignment
if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" label_agent.py alignment
pause
exit /b
:setup
echo Run SETUP.cmd first.
pause
exit /b 1
