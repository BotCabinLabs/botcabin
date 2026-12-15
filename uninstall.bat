@echo off
chcp 65001 >nul
title BotCabin 卸载
echo 即将卸载 BotCabin(守护/自启/连接器/旧版残留),安装目录会改名备份,可逆。
choice /c YN /m "确认卸载请按 Y,取消按 N"
if errorlevel 2 exit /b 1
cd /d "%~dp0"

set "PY="
if exist "%~dp0runtime\python.exe" set "PY=%~dp0runtime\python.exe"
if defined PY goto :run
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if defined PY goto :run
if exist "%ProgramFiles%\Python312\python.exe" set "PY=%ProgramFiles%\Python312\python.exe"
if defined PY goto :run
if exist "%ProgramFiles%\Python313\python.exe" set "PY=%ProgramFiles%\Python313\python.exe"
if defined PY goto :run
if exist "%ProgramFiles%\Python311\python.exe" set "PY=%ProgramFiles%\Python311\python.exe"
if not defined PY goto :nopython

:run
"%PY%" "%~dp0scripts\uninstall.py" %*
pause
exit /b 0

:nopython
echo [error] Python not found. Please delete the install folder manually,
echo         or reinstall BotCabin and run uninstall again.
pause
exit /b 1
