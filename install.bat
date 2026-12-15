@echo off
rem BotCabin one-click install (ASCII only, goto flow, no nested blocks)
rem Python bootstrap: known locations -> PATH python -> python.org -> winget -> manual guidance.
rem v1.0.1: explicit-location scan first (WindowsApps store stub shadows PATH python and
rem prints nothing for "python --version"; all-users installs live under Program Files
rem and may be absent from per-user PATH). The python.org bundle silently no-ops when the
rem same version is already registered but its files were deleted without uninstalling,
rem so a bundle /repair pass restores the files before falling back to winget.
rem curl gets retry/timeout for slow links.
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY="
set "VER="

rem 离线完整包: 自带 runtime, 完全不依赖系统 Python(也不改 PATH)
if exist "%~dp0runtime\python.exe" (
    set "PY=%~dp0runtime\python.exe"
    goto :havepy
)

echo [1] checking existing python...
call :findpy
if defined PY goto :havepy

where python >nul 2>nul || goto :pyorg
for /f "tokens=2" %%v in ('python --version 2^>nul') do set "VER=%%v"
echo [2] detected version: "%VER%"
if "%VER:~0,2%"=="3." set "PY=python"
if "%VER:~0,2%"=="4." set "PY=python"
if defined PY goto :havepy

:pyorg
echo [3] downloading official python installer from python.org...
curl -L --retry 3 --connect-timeout 30 -o "%TEMP%\xzb-python-setup.exe" "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
echo [4] downloaded: %TEMP%\xzb-python-setup.exe
if not exist "%TEMP%\xzb-python-setup.exe" goto :winget
echo [5] installing python (silent, per-user)...
"%TEMP%\xzb-python-setup.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
echo [6] locating installed python...
call :findpy
if defined PY goto :havepy
echo [6b] python registered but files missing, running bundle repair...
"%TEMP%\xzb-python-setup.exe" /repair /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
call :findpy
if defined PY goto :havepy

:winget
echo [7] trying winget as fallback...
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
call :findpy
if defined PY goto :havepy

:nopython
echo [error] Python auto-install failed. Install from python.org manually,
echo         remember to check "Add python.exe to PATH", then run this again.
pause
exit /b 1

:havepy
echo [8] using python: "%PY%"
"%PY%" "%~dp0scripts\install_setup.py" %*
pause
exit /b 0

rem candidate order: per-user 3.12/3.13/3.11, then all-users 3.12/3.13/3.11
:findpy
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto :eof
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY goto :eof
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if defined PY goto :eof
if exist "%ProgramFiles%\Python312\python.exe" set "PY=%ProgramFiles%\Python312\python.exe"
if defined PY goto :eof
if exist "%ProgramFiles%\Python313\python.exe" set "PY=%ProgramFiles%\Python313\python.exe"
if defined PY goto :eof
if exist "%ProgramFiles%\Python311\python.exe" set "PY=%ProgramFiles%\Python311\python.exe"
if defined PY goto :eof
goto :eof
