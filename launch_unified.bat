@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0wot-gim.exe" (
  start "" "%~dp0wot-gim.exe" --tray %*
  exit /b 0
)

set "WOT_GIM_EXE=%~dp0rust\target\release\wot-gim.exe"
if not exist "%WOT_GIM_EXE%" (
  echo [WOT G.I.M] Native Rust host not built yet. Building release binary...
  python "%~dp0scripts\dev\build_rust.py"
  if errorlevel 1 (
    echo [WOT G.I.M] Build failed.
    pause
    exit /b 1
  )
)

start "" "%WOT_GIM_EXE%" --tray %*
endlocal
