@echo off
chcp 65001 >nul
setlocal
set "DEST=%LOCALAPPDATA%\DivoomMiniToo"
if not exist "%DEST%" mkdir "%DEST%"
copy /Y "%~dp0divoom.exe" "%DEST%\divoom.exe" >nul
if errorlevel 1 goto fail

set "DESKTOP=%USERPROFILE%\Desktop"
if not exist "%DESKTOP%" set "DESKTOP=%APPDATA%\Microsoft\Windows\Start Menu\Programs"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=New-Object -ComObject WScript.Shell; ^
   $l=$s.CreateShortcut('%DESKTOP%\Divoom MiniToo.lnk'); ^
   $l.TargetPath='%DEST%\divoom.exe'; ^
   $l.Arguments='status'; ^
   $l.WorkingDirectory='%DEST%'; ^
   $l.Description='Divoom MiniToo sender'; ^
   $l.Save()"

echo.
echo [OK] divoom.exe  ->  %DEST%
echo [OK] shortcut    ->  %DESKTOP%\Divoom MiniToo.lnk
echo.
echo Next steps:
echo   1. Pair "Divoom MiniToo-Audio" in Windows Bluetooth settings
echo   2. Find its MAC in Bluetooth settings -^> Devices -^> Properties
echo   3. set DIVOOM_MAC=XX:XX:XX:XX:XX:XX
echo   4. divoom.exe ports
echo.
pause
exit /b 0

:fail
echo [FAIL] copy failed. Put installer.bat and divoom.exe in the same folder.
pause
exit /b 1
