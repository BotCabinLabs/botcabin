@echo off
setlocal
rem BotCabin console launcher — works from any install path.
rem Prefer bundled runtime (offline package), then system python.
cd /d "%~dp0"

if exist "%~dp0runtime\pythonw.exe" (
    start "" "%~dp0runtime\pythonw.exe" "%~dp0scripts\configure_token.py"
    exit /b 0
)
if exist "%~dp0runtime\python.exe" (
    start "" "%~dp0runtime\python.exe" "%~dp0scripts\configure_token.py"
    exit /b 0
)
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%~dp0scripts\configure_token.py"
    exit /b 0
)
where python >nul 2>nul
if not errorlevel 1 (
    start "" python "%~dp0scripts\configure_token.py"
    exit /b 0
)
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" "%~dp0scripts\configure_token.py"
    exit /b 0
)
if exist "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" "%~dp0scripts\configure_token.py"
    exit /b 0
)
if exist "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" "%~dp0scripts\configure_token.py"
    exit /b 0
)

echo [error] Python not found. Please run install.bat first.
pause
exit /b 1
