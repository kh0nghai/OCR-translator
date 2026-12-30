@echo off
cd /d "%~dp0"
if not exist .venv python -m venv .venv
fc /b requirements.txt .venv\installed.txt >nul 2>&1
if errorlevel 1 (
  echo Dang cai thu vien moi, vui long cho vai phut...
  .venv\Scripts\python.exe -m pip install -q -r requirements.txt && copy /y requirements.txt .venv\installed.txt >nul
)
start "" .venv\Scripts\pythonw.exe app.py
