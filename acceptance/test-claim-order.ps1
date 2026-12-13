#Requires -Version 7
# Exercise the installed generation and optional transaction-only fixtures.
[CmdletBinding()]
param([switch]$Fixture, [switch]$Measure)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../laplace.env.ps1"
$psql = Join-Path $env:LAPLACE_PG_DIR 'bin/psql.exe'
$engine = Join-Path $env:LAPLACE_BUILD 'Laplace-Engine/icx-release/laplace.exe'
$env:Path = "$env:LAPLACE_PG_DIR/bin;$env:LAPLACE_ICU_DIR/bin64;$env:Path"
$connection = $env:LAPLACE_CONNINFO
if (!$connection -or $connection -notmatch '(?:^|\s)dbname=laplace(?:\s|$)') {
    throw 'Select the local development laplace database with a keyword connection.'
}
if ($env:COMPUTERNAME -ine 'HART-DESKTOP' -or $connection -notmatch '(?:^|\s)host=HART-DESKTOP(?:\s|$)') {
    throw 'This test runs on the local Windows development server.'
}
function Invoke-ClaimCheckSql([string] $Target, [string[]] $Options) {
    & $psql -XqwAt -v ON_ERROR_STOP=1 -d $Target @Options
    if ($LASTEXITCODE) { throw "Claim qualification failed ($LASTEXITCODE)" }
}
$generation = "SELECT probin,proparallel,proconfig FROM pg_proc WHERE proname='laplace_claims_each' GROUP BY 1,2,3 ORDER BY 1"
if (!$Fixture) {
    Invoke-ClaimCheckSql $connection @('-c',$generation)
    $options = @('-f',"$PSScriptRoot/claim_order.sql")
    if ($Measure) { $options = @('-v','measure=1') + $options }
    Invoke-ClaimCheckSql $connection $options
    return
}
# CREATE must succeed in this invocation before the finally block can own
# the new database. No active session is evicted during cleanup.
$name = 'lp_claims_' + [Guid]::NewGuid().ToString('N')
$fixtureConn = $connection -replace 'dbname=laplace\b',"dbname=$name"
$prior = $env:PGOPTIONS
Invoke-ClaimCheckSql $connection @('-c',"CREATE DATABASE $name")
try {
    & $engine deploy --prepare -d $fixtureConn
    if ($LASTEXITCODE) { throw 'Could not prepare the isolated extension fixture.' }
    Invoke-ClaimCheckSql $fixtureConn @('-c',$generation)
    foreach ($memory in '64kB','8MB') {
        Write-Host "Checking isolated claims with work_mem=$memory"
        $env:PGOPTIONS = "$prior -c work_mem=$memory"
        foreach ($fixtureName in 'claims','held_files') {
            Invoke-ClaimCheckSql $fixtureConn @('-f',"$PSScriptRoot/../../Laplace-postgres/tests/sql/$fixtureName.sql")
        }
    }
} finally {
    $env:PGOPTIONS = $prior
    Invoke-ClaimCheckSql $connection @('-c',"DROP DATABASE $name")
}
