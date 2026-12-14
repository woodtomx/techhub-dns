@echo off
setlocal
cd /d "%~dp0"
title TechHub DEV - Brother label setup
if exist ".venv\Scripts\python.exe" goto install
py -3.12 -m venv .venv
if not errorlevel 1 goto install
py -3 -m venv .venv
if not errorlevel 1 goto install
python -m venv .venv
if not errorlevel 1 goto install
if not exist "..\.venv\Scripts\python.exe" goto failed
"..\.venv\Scripts\python.exe" -m venv .venv
if errorlevel 1 goto failed
:install
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" label_agent.py setup
if errorlevel 1 goto failed
pause
exit /b 0
:failed
echo Setup did not finish. Check the message above and READ-ME-FIRST.txt.
pause
exit /b 1
