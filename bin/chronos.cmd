@echo off
REM The "chronos" command. Works from any folder once this folder is on PATH.
setlocal
if /i "%~1"=="start" goto start
echo Usage:  chronos start               open Chronos in the browser
echo         chronos start --no-browser  start it without opening a page
echo Stop it with Ctrl+C in the window where it runs.
if "%~1"=="" exit /b 0
exit /b 1

:start
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Python environment not found in "%CD%\.venv". See README.md.
  exit /b 1
)
".venv\Scripts\python.exe" run.py %2 %3
exit /b %ERRORLEVEL%
