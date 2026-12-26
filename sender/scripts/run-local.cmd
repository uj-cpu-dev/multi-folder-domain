@echo off
REM Windows convenience: double-click or `scripts\run-local.cmd`.
REM Hands over to run_local.py, which is the one implementation.
setlocal
where py >nul 2>&1 && (py "%~dp0run_local.py" %* & exit /b %errorlevel%)
where python >nul 2>&1 && (python "%~dp0run_local.py" %* & exit /b %errorlevel%)
echo Stopped: Python is not on PATH, and it is needed to run this.
echo   winget install Python.Python.3.12
exit /b 1
