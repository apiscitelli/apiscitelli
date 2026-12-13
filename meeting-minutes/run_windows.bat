@echo off
REM Double-click to start Meeting Minutes Maker on Windows.
cd /d "%~dp0"
if not exist .venv (
    echo First run: setting up, this takes a minute...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    .venv\Scripts\python -m pip install --quiet --upgrade pip
    .venv\Scripts\python -m pip install --quiet -r requirements.txt
)
start "" .venv\Scripts\pythonw minutes_app.py
