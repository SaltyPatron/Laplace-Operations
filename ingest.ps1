#Requires -Version 7
<# Compatibility entry point for the installed modular client's ingestion.
   Client selection owns the executable, database, recipes and perf-caches.
   Native ingestion owns its progress, source logs and database lifecycle.
   Use laplace bench separately when an operator requests a benchmark. #>
param(
    [Parameter(ValueFromRemainingArguments)][string[]]$Sources = @()
)
$ErrorActionPreference = 'Stop'
$laplace = Join-Path $env:LOCALAPPDATA 'Laplace/bin/laplace.cmd'
if (-not (Test-Path -LiteralPath $laplace -PathType Leaf)) {
    throw 'The modular client is not installed. Run setup.ps1 client for this host before ingestion.'
}
$isPreview = ($Sources -contains '--plan') -or ($Sources -contains '--no-load')
$isSourceMode = ($env:LAPLACE_SKIP_DATA_ENSURE -ne '1') -and (-not $isPreview)
if ($isSourceMode -and $Sources.Count -gt 0) {
    foreach ($tok in $Sources) {
        if ($tok.StartsWith('-') -or $tok.Contains('/') -or $tok.Contains('\') -or (Test-Path -LiteralPath $tok)) {
            $isSourceMode = $false
            break
        }
    }
}
if ($isSourceMode -and (Test-Path -LiteralPath "$PSScriptRoot/laplace.ps1" -PathType Leaf)) {
    $prevKnownOnly = $env:LAPLACE_ENSURE_KNOWN_ONLY
    try {
        $env:LAPLACE_ENSURE_KNOWN_ONLY = '1'
        & pwsh -NoProfile -File "$PSScriptRoot/laplace.ps1" data ensure -Target desktop @Sources
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } finally {
        $env:LAPLACE_ENSURE_KNOWN_ONLY = $prevKnownOnly
    }
}
$lockStream = $null
if (-not $isPreview) {
    $lockRoot = if ($env:LAPLACE_LOCKS) { $env:LAPLACE_LOCKS } elseif ($env:LAPLACE_WORK) { $env:LAPLACE_WORK } else { [IO.Path]::GetTempPath() }
    New-Item -ItemType Directory -Path $lockRoot -Force | Out-Null
    $dbName = 'default'
    if ($env:LAPLACE_CONNINFO -and $env:LAPLACE_CONNINFO -match 'dbname=([^\s]+)') { $dbName = $Matches[1] }
    $lockPath = Join-Path $lockRoot "ingest-$dbName.lock"
    try {
        $lockStream = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        $pidBytes = [Text.Encoding]::UTF8.GetBytes("$PID`n")
        $lockStream.SetLength(0)
        $lockStream.Write($pidBytes, 0, $pidBytes.Length)
        $lockStream.Flush()
    } catch [IO.IOException] {
        Write-Error "An ingest of $dbName is already running (lock held at $lockPath)."
        exit 3
    }
}
try {
    $ingestArgs = @('ingest')
    if ($Sources) { $ingestArgs += $Sources }
    & $laplace @ingestArgs
    exit $LASTEXITCODE
} finally {
    if ($lockStream) { $lockStream.Dispose() }
}
