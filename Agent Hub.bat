@echo off
title Agent Hub
cd /d "%~dp0"
call conda activate agent-hub
set PYTHONPATH=src
python -m hub.interfaces.web
if errorlevel 1 pause
