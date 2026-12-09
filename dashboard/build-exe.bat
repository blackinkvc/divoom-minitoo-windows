@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Rebuilding MiniTooDashboard.exe ...
python -m pip install --quiet pyinstaller
python -m PyInstaller --noconfirm --clean --noconsole --onefile ^
  --icon "%~dp0minitoo.ico" --name "MiniTooDashboard" ^
  --add-data "%~dp0clock.html;." ^
  --add-data "%~dp0setup.html;." ^
  --add-data "%~dp0guide.html;." ^
  --hidden-import minitoo_update ^
  --distpath "%~dp0dist" --workpath "%~dp0build" --specpath "%~dp0build" ^
  "%~dp0minitoo_web.py"
echo.
if exist "%~dp0dist\MiniTooDashboard.exe" (
  echo Done: dist\MiniTooDashboard.exe
  echo Copy it to your Desktop as "MiniToo 看板.exe" to replace the old one.
) else (
  echo Build failed.
)
pause
