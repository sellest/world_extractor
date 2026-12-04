@echo off
rem Double-click to open the World Index dashboard.
cd /d "%~dp0"
where uv >nul 2>nul && goto run
rem uv's installer puts it here. A window opened before the install doesn't
rem have it on PATH yet, so look there too.
if exist "%USERPROFILE%\.local\bin\uv.exe" (
    set "PATH=%USERPROFILE%\.local\bin;%PATH%"
    goto run
)

echo World Index needs uv, which sets up Python and the dashboard's libraries.
echo It is not installed on this computer. It can be installed now from astral.sh:
echo     powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
echo.
set "answer="
set /p "answer=Install uv now? [Y/N] "
if /i not "%answer%"=="y" (
    echo Install it later with the command above, then run this file again.
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
if errorlevel 1 (
    echo The installation did not finish. Run the command above in PowerShell, then try again.
    pause
    exit /b 1
)
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul || (
    echo uv is installed but this window can't find it. Close it and run this file again.
    pause
    exit /b 1
)
echo.
echo uv is installed. The first start takes a minute while it sets up Python.

:run
uv run main.py
if errorlevel 1 pause
