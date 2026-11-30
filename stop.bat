@echo off
rem NESS Suite - stop (Windows). Stops a suite started by start.bat.
setlocal
cd /d "%~dp0"
set "PY="
call :findpy py -3
if not defined PY call :findpy python
if not defined PY call :findpy python3
if not defined PY (
  echo [ness] Python 3.10 or newer is required: https://www.python.org/downloads/
  pause
  exit /b 1
)
%PY% "%~dp0scripts\launch.py" stop
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%

:findpy
%* -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0
