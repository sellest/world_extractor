@echo off
rem Double-click to open the World Index dashboard.
cd /d "%~dp0"
where uv >nul 2>nul || (
    echo uv is not installed. Install it with this command in PowerShell, then try again:
    echo     powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    pause
    exit /b 1
)
uv run main.py
if errorlevel 1 pause
