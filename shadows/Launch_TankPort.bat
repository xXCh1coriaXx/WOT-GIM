@echo off
rem Run as a module from the repository root so the packages import without an install.
cd /d "%~dp0.."
start "TankPort" pythonw -m shadows.shadow_patcher_gui
