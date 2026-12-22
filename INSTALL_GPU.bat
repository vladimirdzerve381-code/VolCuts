@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Ставлю библиотеки для ускорения субтитров на видеокарте NVIDIA (около 1 ГБ, один раз)...
py -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
echo.
echo Готово. Запусти vod.bat как обычно. Если в логе снова будет cublas или CUDA - ничего страшного, программа сама перейдёт на процессор.
pause
