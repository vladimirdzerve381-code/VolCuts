@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Устанавливаю нужные программы (один раз)...
py -m pip install numpy opencv-python faster-whisper yt-dlp streamlink chat-downloader
echo.
echo Готово. Если ffmpeg не установлен: winget install Gyan.FFmpeg
pause
