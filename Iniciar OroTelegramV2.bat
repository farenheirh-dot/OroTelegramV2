@echo off
setlocal
set "PROJECT_DIR=%~dp0"
if exist "%PROJECT_DIR%telegram_listener.py" goto :located

rem Permite abrir este lanzador desde el Escritorio u otra carpeta.
set "PROJECT_DIR=%USERPROFILE%\Documents\Codex\2026-11-03\l\OroTelegramV2"
if not exist "%PROJECT_DIR%\telegram_listener.py" goto :missing

:located
cd /d "%PROJECT_DIR%"

if not exist ".venv\Scripts\python.exe" (
    echo Preparando OroTelegramV2 por primera vez...
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PROJECT_DIR%\setup.ps1"
    if errorlevel 1 goto :error
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PROJECT_DIR%\start.ps1"
if errorlevel 1 goto :error
exit /b 0

:missing
echo No encuentro la carpeta de OroTelegramV2:
echo %PROJECT_DIR%
echo Comprueba que el proyecto este en Documentos\Codex\2026-11-03\l\OroTelegramV2.
pause
exit /b 1

:error
echo.
echo OroTelegramV2 no pudo iniciarse. Revisa el mensaje anterior.
pause
exit /b 1

