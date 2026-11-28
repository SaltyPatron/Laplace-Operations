#Requires -Version 7
<#
  Mirrors deploy.sh's reset_extension_paths safeguard for Windows PostgreSQL deployments.
  build.ps1 install places Laplace-postgres in $env:LAPLACE_PG_DIR ($system/$libdir).
  Before resetting cluster/database path overrides, rebind existing laplace extension C
  functions to the newly installed module_pathname while fallback library directories remain
  resolvable; then idempotently reset cluster (ALTER SYSTEM) and database (ALTER DATABASE)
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

$defaultConn = "host=$env:LAPLACE_PGHOST port=$env:LAPLACE_PGPORT user=$env:LAPLACE_ROLE dbname=laplace"
$baseConn = if ($ConnInfo) { $ConnInfo } else { $env:LAPLACE_CONNINFO }
$operatorJson = Join-Path $PSScriptRoot ($env:COMPUTERNAME.ToLowerInvariant() + '-operator.json')
if ((-not $ConnInfo) -and (-not $baseConn -or $baseConn -eq $defaultConn) -and (Test-Path -LiteralPath $operatorJson -PathType Leaf)) {
    try {
        $op = Get-Content -LiteralPath $operatorJson -Raw | ConvertFrom-Json
        $localTarget = @($op.targets | Where-Object { $_.authentication -eq 'sspi' -and $_.host -ieq $env:COMPUTERNAME }) | Select-Object -First 1
        $rootCert = (Join-Path $op.state ($env:COMPUTERNAME.ToLowerInvariant() + '-postgresql.crt')) -replace '\\', '/'
        if ($localTarget -and (Test-Path -LiteralPath $rootCert -PathType Leaf)) {
            $baseConn = "host=$($localTarget.host) hostaddr=$($localTarget.hostaddr) port=$($localTarget.port) dbname=laplace user=$($op.role) sslmode=verify-full sslrootcert=$rootCert require_auth=sspi"
        }
    } catch { }
}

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
$controlPath = Join-Path $env:LAPLACE_PG_DIR 'share\extension\laplace.control'
if (Test-Path -LiteralPath $controlPath -PathType Leaf) {
    $controlText = [IO.File]::ReadAllText($controlPath)
    if ($controlText -match "(?m)^\s*module_pathname\s*=\s*'([^']+)'") {
        $mod = $Matches[1]
    }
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
    $rebindSql = @"
SET dynamic_library_path = '$sessionLibPath';
SELECT format(
  'CREATE OR REPLACE FUNCTION %I.laplace_restore_function_bindings() RETURNS void LANGUAGE c AS %L, %L; SELECT %I.laplace_restore_function_bindings();',
  n.nspname, :'mod', 'laplace_restore_function_bindings', n.nspname
)
FROM pg_extension e
JOIN pg_namespace n ON n.oid = e.extnamespace
WHERE e.extname = 'laplace' \gexec
"@
    $null = Invoke-PsqlFile -Connection $targetConn -Sql $rebindSql -Variables @{ mod = $mod }
}

$resetSql = @"
ALTER SYSTEM RESET extension_control_path;
ALTER SYSTEM RESET dynamic_library_path;
SELECT pg_reload_conf();
SELECT format('ALTER DATABASE %I RESET extension_control_path', datname) FROM pg_database WHERE datname = :'db' \gexec
SELECT format('ALTER DATABASE %I RESET dynamic_library_path', datname) FROM pg_database WHERE datname = :'db' \gexec
"@
$null = Invoke-PsqlFile -Connection $maintConn -Sql $resetSql -Variables @{ db = $db }
Write-Host "PostgreSQL extension paths reset (cluster + database '$db')$(if ($mod -and $dbExists) { "; rebound laplace functions to $mod" } else { '' })."
