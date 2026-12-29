@echo off
setlocal
set "PYTHONPATH=%~dp0companion"
"%~dp0.venv\Scripts\python.exe" -m app %*
