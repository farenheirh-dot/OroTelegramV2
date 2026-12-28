@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Preparando el puente de MT5 por primera vez...
  py -3 -m venv .venv
  if errorlevel 1 goto error
  call .venv\Scripts\python.exe -m pip install --upgrade pip
  if errorlevel 1 goto error
  call .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 goto error
)

if not exist "cloudflared.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Descargar Cloudflare Tunnel.ps1"
  if errorlevel 1 goto error
)

start "OroTradeWidget · MT5 Bridge" ".venv\Scripts\python.exe" "%~dp0bridge.py"
timeout /t 2 /nobreak >nul
echo.
echo El puente MT5 se abrió en otra ventana. Copia de allí el token de acceso.
echo El enlace HTTPS de Cloudflare aparecerá debajo; pégalo como dirección en la app Android.
echo Este enlace temporal cambiará la próxima vez que inicies el túnel.
echo.
"%~dp0cloudflared.exe" tunnel --url http://127.0.0.1:8765
echo.
echo El túnel se detuvo. Cierra también la ventana del puente MT5 cuando termines.
pause
exit /b 0

:error
echo No se pudo preparar el acceso remoto. Revisa el error anterior.
pause
exit /b 1
