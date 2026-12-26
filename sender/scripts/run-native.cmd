@echo off
REM Run the sender straight on this Windows machine - no Docker, no
REM WSL2, no Hyper-V, no nested virtualisation. Just Python.
REM
REM Double-click this, or from a prompt:  scripts\run-native.cmd
REM Anything you add is passed through:   scripts\run-native.cmd stop

setlocal
set "SCRIPT=%~dp0run_local.py"

where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py "%SCRIPT%" native %*
  goto :done
)

where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python "%SCRIPT%" native %*
  goto :done
)

echo.
echo   Python is not installed, or not on PATH.
echo.
echo   Install it with:   winget install Python.Python.3.12
echo   or from:           https://www.python.org/downloads/windows/
echo.
echo   Tick "Add python.exe to PATH" in the installer, then open a NEW
echo   window and run this again.
echo.
exit /b 1

:done
set "CODE=%ERRORLEVEL%"
REM Double-clicked rather than run from a prompt? Hold the window open
REM so the sign-in details can actually be read.
echo %CMDCMDLINE% | find /i "/c" >nul && pause
exit /b %CODE%
