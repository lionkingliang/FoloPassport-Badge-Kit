@echo off
cd /d "%~dp0"
if exist "%~dp0..\..\.venv\Scripts\pythonw.exe" (
  start "" "%~dp0..\..\.venv\Scripts\pythonw.exe" "%~dp0gui.py"
  exit /b 0
)
if exist "%~dp0.venv\Scripts\pythonw.exe" (
  start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0gui.py"
  exit /b 0
)
start "" pythonw.exe "%~dp0gui.py"
exit /b 0
