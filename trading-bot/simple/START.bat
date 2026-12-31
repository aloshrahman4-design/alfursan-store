@echo off
REM ASCII only on purpose: cmd.exe reads .bat in the OEM codepage, so Arabic
REM text here shows as mojibake. Everything the owner reads comes from Python,
REM which prints UTF-8 correctly once the codepage is switched.
chcp 65001 >nul 2>&1
title Trading Bot
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

set PY=
for %%P in (py python python3) do (
  if not defined PY (
    %%P -c "import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
    if not errorlevel 1 set PY=%%P
  )
)
if not defined PY (
  echo.
  echo   Python 3.9+ was not found.
  echo.
  echo   Install it from:  https://www.python.org/downloads/
  echo   IMPORTANT: tick "Add python.exe to PATH" during install,
  echo   then close this window and run START.bat again.
  echo.
  pause
  exit /b 1
)

%PY% setup.py %*
pause
