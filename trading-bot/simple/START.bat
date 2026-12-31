@echo off
REM ASCII only on purpose: cmd.exe reads .bat in the OEM codepage, so Arabic
REM text here shows as mojibake. Everything the owner reads comes from Python.
chcp 65001 >nul 2>&1
title Trading Bot
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

REM The MetaTrader5 package ships wheels for 3.9 to 3.14 only, so a machine with
REM a newer Python installed must not be handed one. Ask for a known-good
REM version first and fall back to whatever is there, which setup.py then checks
REM and explains rather than letting pip fail with something unreadable.
set PY=
for %%V in (3.14 3.13 3.12 3.11 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>&1
    if not errorlevel 1 set PY=py -%%V
  )
)
if not defined PY (
  for %%P in (py python python3) do (
    if not defined PY (
      %%P -c "import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
      if not errorlevel 1 set PY=%%P
    )
  )
)
if not defined PY (
  echo.
  echo   Python 3.9-3.14 was not found.
  echo.
  echo   If you have the Python install manager, run:   py install 3.14
  echo   Otherwise get it from:  https://www.python.org/downloads/
  echo   and tick "Add python.exe to PATH" during install.
  echo.
  pause
  exit /b 1
)

%PY% setup.py %*
pause
