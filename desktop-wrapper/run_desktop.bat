@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw freefall_windows_desktop.py
) else (
  python freefall_windows_desktop.py
)
