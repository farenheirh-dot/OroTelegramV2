$ErrorActionPreference = 'Stop'
$version = '2026.11.2'
$expectedSha256 = '555b46c85582461d189cac30d14ad05480d612613801be9f110b8ce08c5b2113'
$destination = Join-Path $PSScriptRoot 'cloudflared.exe'
$download = "https://github.com/cloudflare/cloudflared/releases/download/$version/cloudflared-windows-amd64.exe"

Write-Host "Descargando cloudflared $version desde GitHub oficial..."
Invoke-WebRequest -Uri $download -OutFile $destination
$actualSha256 = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualSha256 -ne $expectedSha256) {
    Remove-Item -LiteralPath $destination -Force
    throw "La verificación SHA-256 no coincide. Se eliminó el archivo descargado."
}
Write-Host "Descarga verificada."
