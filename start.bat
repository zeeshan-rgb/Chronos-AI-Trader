@echo off
REM ============================================================
REM  CHRONOS TERMINAL  —  Quick Launcher
REM  Double-click this file to activate the venv and run the app
REM ============================================================

cd /d "%~dp0"
echo Activating virtual environment...
call "%~dp0.venv\Scripts\activate.bat"

echo.
echo ============================================================
echo   CHRONOS TERMINAL  -^>  http://localhost:8000
echo   Virtual environment: .venv (Python 3.11.9)
echo ============================================================
echo.

REM Run the app
"%~dp0.venv\Scripts\python.exe" run.py

pause
