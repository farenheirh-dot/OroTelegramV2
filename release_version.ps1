[CmdletBinding(DefaultParameterSetName = 'Nueva')]
param(
    [Parameter(Mandatory = $true, ParameterSetName = 'Nueva')]
    [string]$Version,

    [Parameter(Mandatory = $true, ParameterSetName = 'Nueva')]
    [string]$Cambios,

    [Parameter(Mandatory = $true, ParameterSetName = 'Restaurar')]
    [string]$Restaurar
)

$ErrorActionPreference = 'Stop'

function Invoke-Git {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    & git @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Falló Git: git $($Arguments -join ' ')"
    }
}

$root = (& git rev-parse --show-toplevel 2>$null)
if ($LASTEXITCODE -ne 0 -or -not $root) {
    throw 'Esta carpeta no está dentro del historial Git de OroTelegram.'
}
Set-Location -LiteralPath $root.Trim()

if ($PSCmdlet.ParameterSetName -eq 'Restaurar') {
    if ($Restaurar -notmatch '^\d+\.\d+(?:\.\d+)?$') {
        throw 'Escribe una versión como 1.0 o 1.5.'
    }
    $tag = "v$Restaurar"
    & git rev-parse -q --verify "refs/tags/$tag" *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "No existe la versión $tag. Consulta las versiones con: git tag --list"
    }
    $changes = @(& git status --porcelain)
    if ($changes.Count -gt 0) {
        throw 'Hay cambios sin guardar. Crea una versión o guárdalos antes de restaurar.'
    }
    $branch = "recuperacion-v$Restaurar"
    & git show-ref --verify --quiet "refs/heads/$branch"
    if ($LASTEXITCODE -eq 0) {
        throw "Ya existe la rama $branch. Para regresar a la versión actual usa: git switch main"
    }
    Invoke-Git -Arguments @('switch', '-c', $branch, $tag)
    Write-Host "Restaurada $tag en la rama $branch. Para volver a la versión actual: git switch main" -ForegroundColor Green
    exit 0
}

if ($Version -notmatch '^\d+\.\d+(?:\.\d+)?$') {
    throw 'Escribe una versión como 1.6 o 1.6.1.'
}
if ([string]::IsNullOrWhiteSpace($Cambios)) {
    throw 'Describe brevemente qué cambió en esta versión.'
}
$tag = "v$Version"
& git rev-parse -q --verify "refs/tags/$tag" *> $null
if ($LASTEXITCODE -eq 0) {
    throw "La versión $tag ya existe. Usa un número nuevo."
}

$versionFile = Join-Path $root 'VERSION'
$changelogFile = Join-Path $root 'CHANGELOG.md'
$date = Get-Date -Format 'yyyy-MM-dd'
$oldLog = if (Test-Path -LiteralPath $changelogFile) {
    Get-Content -LiteralPath $changelogFile -Raw -Encoding UTF8
} else {
    "# Historial de versiones`r`n"
}
$newEntry = "## $Version - $date`r`n`r`n- $Cambios`r`n`r`n"
[System.IO.File]::WriteAllText($versionFile, "$Version`r`n", [System.Text.UTF8Encoding]::new($false))
[System.IO.File]::WriteAllText($changelogFile, ($oldLog -replace '^# Historial de versiones\s*', "# Historial de versiones`r`n`r`n$newEntry"), [System.Text.UTF8Encoding]::new($false))

Invoke-Git -Arguments @('add', '-A')
& git diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    throw 'No hay cambios para guardar en esta versión.'
}
Invoke-Git -Arguments @('commit', '-m', "Release $tag")
Invoke-Git -Arguments @('tag', '-a', $tag, '-m', "OroTelegram $tag")
Write-Host "Versión $tag guardada. Para revisar las versiones: git tag --list" -ForegroundColor Green

