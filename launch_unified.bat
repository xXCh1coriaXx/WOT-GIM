@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw unified\web_gui.py --open --tray --auto-shutdown --idle-grace 3
) else (
  python unified\web_gui.py --open --tray --auto-shutdown --idle-grace 3
)
