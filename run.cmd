@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"

set "UNMARK_PY="
py -3 --version >nul 2>nul
if not errorlevel 1 set "UNMARK_PY=py -3"
if not defined UNMARK_PY (
  python --version >nul 2>nul
  if not errorlevel 1 set "UNMARK_PY=python"
)
if not defined UNMARK_PY (
  echo.
  echo Unmark needs Python 3.10 or newer, but neither "py -3" nor "python" could be run.
  echo Install Python from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

%UNMARK_PY% server\app.py %*
set "UNMARK_EXIT=%ERRORLEVEL%"
if not "%UNMARK_EXIT%"=="0" (
  echo.
  echo Unmark exited with code %UNMARK_EXIT%.
  pause
)
exit /b %UNMARK_EXIT%
