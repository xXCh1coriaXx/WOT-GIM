@echo off
title WOT G.I.M battle recorder
python -B "%~dp0record_battle.py" %*
if errorlevel 1 pause
