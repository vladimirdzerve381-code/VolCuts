@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python не найден. Установите Python с python.org и поставьте галочку Add to PATH.
  pause
  exit /b
)
start "" pyw app.pyw
