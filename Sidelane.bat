@echo off
cd /d "%~dp0"
if exist "pythonw.exe" (
  start "" pythonw main.py gui
) else (
  python main.py gui
)
