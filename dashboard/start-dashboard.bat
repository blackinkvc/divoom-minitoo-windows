@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo   MiniToo Dashboard - starting local server...
echo.
python minitoo_web.py
echo.
echo   Server stopped.
pause
