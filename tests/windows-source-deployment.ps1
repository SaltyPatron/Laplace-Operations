#Requires -Version 7
# Read back a source deployment on an enrolled Windows development host.
# Run in a fresh pwsh process. No database or grammar writes.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$ops = Split-Path -Parent $PSScriptRoot
$declaration = Join-Path $ops ('installation/' + $env:COMPUTERNAME.ToLowerInvariant() + '-operator.json')
$operator = Get-Content -LiteralPath $declaration -Raw | ConvertFrom-Json -AsHashtable
$target = @($operator.targets | Where-Object { $_['authentication'] -eq 'sspi' -and $_.host -eq $env:COMPUTERNAME })
if ($target.Count -ne 1) { throw 'Expected one local SSPI target.' }
. "$ops/laplace.env.ps1"
$connection = $env:LAPLACE_CONNINFO
if ($connection -notmatch '\bsslmode=verify-full\b' -or $connection -notmatch '\brequire_auth=sspi\b') {
    throw 'The source deployment did not select the enrolled operator.'
}
# Re-enter from a shell where setup left the former loopback default.
$env:LAPLACE_CONNINFO = "host=$env:LAPLACE_PGHOST port=$env:LAPLACE_PGPORT user=$env:LAPLACE_ROLE dbname=laplace"
. "$ops/laplace.env.ps1"
if ($env:LAPLACE_CONNINFO -cne $connection) { throw 'Retry selected a different connection.' }
try {
    $custom = 'host=alternate.invalid port=5433 user=reader dbname=other'
    $env:LAPLACE_CONNINFO = $custom
    . "$ops/laplace.env.ps1"
    if ($env:LAPLACE_CONNINFO -cne $custom) { throw 'Explicit target was overridden.' }
} finally { $env:LAPLACE_CONNINFO = $connection }

$psql = Join-Path $env:LAPLACE_PG_DIR 'bin/psql.exe'
$sql = @'
SELECT current_database(), current_user, system_user, ssl, current_setting('data_directory'),
       current_setting('server_version_num')::int / 10000, installed_version = default_version
FROM pg_stat_ssl CROSS JOIN pg_available_extensions
WHERE pid = pg_backend_pid() AND name = 'laplace';
'@
$actual = & $psql -X -w $connection -v ON_ERROR_STOP=1 -Atq -c $sql
$expected = "laplace|$($operator.role)|$($target[0].authentication_identity)|t|$($target[0].data)|18|t"
if ($LASTEXITCODE -or $actual -ine $expected) { throw "Unexpected database readback: $actual" }
Write-Output 'Verified local PostgreSQL 18, SSPI, TLS and the installed extension version.'

$exe = Join-Path $env:LAPLACE_BUILD 'Laplace-Engine/icx-release/laplace.exe'
$selection = & $exe --where | ConvertFrom-Json
if ($LASTEXITCODE -or [IO.Path]::GetFullPath($selection.resolved.grammars) -ine [IO.Path]::GetFullPath($env:LAPLACE_GRAMMARS)) {
    throw 'Source executable selected another grammar directory.'
}
$inventory = Get-Content -LiteralPath (Join-Path $env:LAPLACE_GRAMMARS 'grammars.json') -Raw | ConvertFrom-Json
# import_type and psql_identifier_variable are provided by Engine patches.
# TSX comes from the same upstream repository as the patched TypeScript.
$cases = @(
    @('typescript', 'type T = import("./m").T;', 'import_type'),
    @('tsx', 'const el = <span>Hello</span>;', 'jsx_element'),
    @('postgres', 'SELECT * FROM @extschema@.example;', 'psql_identifier_variable'),
    @('python', 'def square(n): return n * n', 'function_definition')
)
$probe = [IO.Path]::GetTempFileName()
try {
    foreach ($case in $cases) {
        $grammar, $inputText, $node = $case
        if ($grammar -notin $inventory.grammars) { throw "Missing grammar in the build inventory: $grammar" }
        [IO.File]::WriteAllText($probe, $inputText)
        $tree = (& $exe tree -g $grammar -n 64 $probe) -join [Environment]::NewLine
        if ($LASTEXITCODE -or -not $tree.Contains("($node)") -or $tree -match '\((ERROR|MISSING)') {
            throw "Unexpected $grammar tree for $inputText"
        }
        Write-Output "Verified $grammar node $node."
    }
} finally { [IO.File]::Delete($probe) }
