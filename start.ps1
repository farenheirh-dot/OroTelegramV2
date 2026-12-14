$ErrorActionPreference = "Stop"
$readerFile = Join-Path $PSScriptRoot "telegram_listener.py"
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (Test-Path -LiteralPath $venvPython) {
    & $venvPython $readerFile
    exit $LASTEXITCODE
}

Write-Host "No está preparado el entorno. Ejecuta .\setup.ps1 primero." -ForegroundColor Yellow
Read-Host "Pulsa Enter para cerrar"

