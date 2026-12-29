#Requires -Version 7
<#
  Mirrors deploy.sh's reset_extension_paths safeguard for Windows PostgreSQL deployments.
  build.ps1 install places Laplace-postgres in $env:LAPLACE_PG_DIR ($system/$libdir).
  Rebind same-version module rebuilds while fallback directories remain resolvable.
  A change of version is activated by the Engine's transactional extension update.
  Reset cluster (ALTER SYSTEM) and database (ALTER DATABASE)
  extension_control_path and dynamic_library_path overrides so stale prefixes never shadow it.
#>
[CmdletBinding()]
param(
    [string]$Database = '',
    [string]$ConnInfo = ''
)
$ErrorActionPreference = 'Stop'
$operations = Split-Path -Parent $PSScriptRoot
if (-not $env:LAPLACE_PG_DIR -or -not $env:LAPLACE_CONNINFO) {
    . "$operations\laplace.env.ps1"
}

$psql = Join-Path $env:LAPLACE_PG_DIR 'bin\psql.exe'
if (-not (Test-Path -LiteralPath $psql -PathType Leaf)) {
    throw "Reset-PgExtensionPaths: psql.exe not found at $psql"
}

$baseConn = if ($ConnInfo) { $ConnInfo } else { $env:LAPLACE_CONNINFO }

$db = if ($Database -and $Database -ne 'default') {
    $Database
} elseif ($baseConn -match "dbname=(?:'([^']+)'|(\S+))") {
    if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
} else {
    'laplace'
}

$maintConn = if ($baseConn -match "dbname=(?:'[^']+'|\S+)") {
    $baseConn -replace "dbname=(?:'[^']+'|\S+)", 'dbname=postgres'
} else {
    "$baseConn dbname=postgres"
}
$quotedDb = $db.Replace("'", "\'")
$targetConn = if ($baseConn -match "dbname=(?:'[^']+'|\S+)") {
    $baseConn -replace "dbname=(?:'[^']+'|\S+)", "dbname='$quotedDb'"
} else {
    "$baseConn dbname='$quotedDb'"
}

function Invoke-PsqlFile([string]$Connection, [string]$Sql, [hashtable]$Variables = @{}, [switch]$TuplesOnly) {
    $tempFile = [IO.Path]::GetTempFileName()
    try {
        [IO.File]::WriteAllText($tempFile, $Sql, [Text.UTF8Encoding]::new($false))
        $psqlArgs = @('-X', $Connection, '-v', 'ON_ERROR_STOP=1')
        foreach ($entry in $Variables.GetEnumerator()) {
            $psqlArgs += @('-v', "$($entry.Key)=$($entry.Value)")
        }
        if ($TuplesOnly) { $psqlArgs += @('-A', '-t') } else { $psqlArgs += '-q' }
        $psqlArgs += @('-f', $tempFile)
        $output = & $psql @psqlArgs 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw "psql failed (exit $LASTEXITCODE): $($output -join "`n")"
        }
        return $output
    } finally {
        Remove-Item -LiteralPath $tempFile -ErrorAction SilentlyContinue
    }
}

$mod = $null
$requestedVersion = $null
$controlPath = Join-Path $env:LAPLACE_PG_DIR 'share\extension\laplace.control'
if (Test-Path -LiteralPath $controlPath -PathType Leaf) {
    $controlText = [IO.File]::ReadAllText($controlPath)
    if ($controlText -match "(?m)^\s*module_pathname\s*=\s*'([^']+)'") {
        $mod = $Matches[1]
    }
    if ($controlText -cnotmatch "(?m)^\s*default_version\s*=\s*'([a-f0-9]{16})'" -or -not $mod) {
        throw 'The installed Laplace control has no valid version and module.'
    }
    $requestedVersion=$Matches[1]
}

$dbExists = $false
if ($db -and $db -ne 'postgres') {
    $existsOut = Invoke-PsqlFile -Connection $maintConn -Sql "SELECT 1 FROM pg_database WHERE datname = :'db';" -Variables @{ db = $db } -TuplesOnly
    $dbExists = (($existsOut | ForEach-Object { "$_".Trim() }) -contains '1')
}

if ($mod -and $dbExists) {
    # Rebind existing C functions to the newly installed $libdir module BEFORE resetting
    # dynamic_library_path, so old type input functions (e.g. blake3_in in a prior deploy dir)
    # stay resolvable while laplace_restore_function_bindings() rewrites pg_proc.
    $libParts = [Collections.Generic.List[string]]::new()
    $libParts.Add('$libdir')
    $extraDirs = @()
    if ($env:LAPLACE_DEPLOY) { $extraDirs += (Join-Path $env:LAPLACE_DEPLOY 'lib') }
    if ($env:LAPLACE_PG_LIBDIRS) { $extraDirs += @($env:LAPLACE_PG_LIBDIRS -split ';' | Where-Object { $_.Trim() }) }
    foreach ($dir in $extraDirs) {
        try { $norm = ([IO.Path]::GetFullPath($dir).TrimEnd('\', '/')) -replace '\\', '/' } catch { continue }
        if ((Test-Path -LiteralPath $norm -PathType Container) -and ($libParts -notcontains $norm)) {
            $libParts.Add($norm)
        }
    }
    $sessionLibPath = ($libParts -join ';').Replace("'", "''")
    $rebindSql = "SET dynamic_library_path = '$sessionLibPath';" + [Environment]::NewLine +
        [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'rebind-current.sql'))
    Invoke-PsqlFile -Connection $targetConn -Sql $rebindSql -Variables @{ mod=$mod; requested_version=$requestedVersion } -TuplesOnly |
        ForEach-Object { if ("$_".Trim()) { Write-Host "$_" } }
}

$resetSql = @"
ALTER SYSTEM RESET extension_control_path;
ALTER SYSTEM RESET dynamic_library_path;
SELECT pg_reload_conf();
SELECT format('ALTER DATABASE %I RESET extension_control_path', datname) FROM pg_database WHERE datname = :'db' \gexec
SELECT format('ALTER DATABASE %I RESET dynamic_library_path', datname) FROM pg_database WHERE datname = :'db' \gexec
"@
$null = Invoke-PsqlFile -Connection $maintConn -Sql $resetSql -Variables @{ db = $db }
Write-Host "PostgreSQL extension paths reset (cluster + database '$db')."
