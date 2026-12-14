@echo off
setlocal
set "START_SCRIPT=%~dp0start.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%START_SCRIPT%"
if errorlevel 1 (
    echo.
    echo OroTelegram no pudo iniciarse. Revisa el mensaje anterior.
    pause
)
endlocal

