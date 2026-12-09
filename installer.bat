@echo off
chcp 65001 >nul
setlocal
set "SRC=%~dp0"
set "DEST=%LOCALAPPDATA%\DivoomMiniToo"
echo ================================================
echo   Divoom MiniToo 一键安装
echo ================================================
echo.

if not exist "%DEST%" mkdir "%DEST%" >nul

for %%F in (divoom.exe MiniTooDashboard.exe clock.html setup.html guide.html README-WINDOWS.md) do (
  if exist "%SRC%%%F" (
    copy /Y "%SRC%%%F" "%DEST%\%%F" >nul && echo   [OK] %%F
  ) else (
    echo   [--] %%F 不在这个文件夹里, 跳过
  )
)

echo.
echo   创建桌面快捷方式 ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$w=New-Object -ComObject WScript.Shell;" ^
  "$d=[Environment]::GetFolderPath('Desktop');" ^
  "$p=Join-Path $d 'MiniToo 看板.lnk';" ^
  "$s=$w.CreateShortcut($p);" ^
  "$s.TargetPath='%DEST%\MiniTooDashboard.exe';" ^
  "$s.WorkingDirectory='%DEST%';" ^
  "$s.IconLocation='%DEST%\MiniTooDashboard.exe,0';" ^
  "$s.Description='MiniToo 副屏看板';" ^
  "$s.Save();" ^
  "Write-Output ('   [OK] ' + $p);" ^
  "$q=Join-Path $d 'Divoom 推图.lnk';" ^
  "$t=$w.CreateShortcut($q);" ^
  "$t.TargetPath='%DEST%\divoom.exe';" ^
  "$t.Arguments='status';" ^
  "$t.WorkingDirectory='%DEST%';" ^
  "$t.Description='Divoom MiniToo 命令行推图';" ^
  "$t.Save();" ^
  "Write-Output ('   [OK] ' + $q)"

echo.
echo ================================================
echo   装好了。接下来:
echo.
echo   1. 双击桌面上的「MiniToo 看板」
echo   2. 浏览器会自动打开安装引导, 四步走完:
echo        配对蓝牙 -^> 测连接 -^> 选卡片 -^> 建快捷方式
echo   3. 以后双击同一个图标就是打开看板
echo.
echo   只想命令行推一张图: divoom.exe send 图片.png
echo   详细说明: %DEST%\README-WINDOWS.md
echo ================================================
echo.
pause
exit /b 0
