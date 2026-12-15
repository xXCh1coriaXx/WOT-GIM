@echo off
cd /d "%~dp0"
if exist "%~dp0wot-gim.exe" (
  start "" "%~dp0wot-gim.exe" --tray
  exit /b 0
)
if exist "%~dp0rust\target\release\wot-gim.exe" (
  start "" "%~dp0rust\target\release\wot-gim.exe" --tray
  exit /b 0
)
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw -m unified.web_gui --desktop --tray
) else (
  python -m unified.web_gui --desktop --tray
)
