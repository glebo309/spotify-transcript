@echo off
REM Windows launcher: double-click to run the fetcher in a console window.
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel% neq 0 (
  echo Python is not installed. Install it from https://www.python.org/downloads/ ^(tick "Add python to PATH"^) and try again.
  pause
  exit /b 1
)
python spotify_transcript.py
