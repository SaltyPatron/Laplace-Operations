#Requires -Version 7
<#
  Laplace on Windows, from an empty server to a Laplace database ready to be loaded: deploy.sh's counterpart. The build,
  the independently prepared perf-caches, the grammars, the database with its extension and
  schema, and its status. No data is loaded here. Everything it does can be done again.
    pwsh -File deploy.ps1                                        the database laplace.env.ps1 names
    $env:LAPLACE_CONNINFO = '... dbname=NAME'; pwsh -File deploy.ps1   another database; made if the server does not have it
    pwsh -File deploy.ps1 drop                                   the database dropped first and made again, empty
    pwsh -File deploy.ps1 -Installed [drop]                       use the installed client and caches, without a build
  What it needs first: setup.ps1 run (the server, its settings, its access), and the data under LAPLACE_DATA. What each
  step said is kept in $LAPLACE_WORK\logs\deploy.
#>
param([string]$Drop = '',[switch]$Installed)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\laplace.env.ps1"
$subSchema = Join-Path $env:LAPLACE_SRC 'Laplace\db\schema'
if($Installed -or (Test-Path -LiteralPath $subSchema)){
    foreach($name in '10_substrate.sql','20_substrate_grants.sql'){
        $path=Join-Path $subSchema $name
        if(-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -eq 0){
            throw "Missing substrate SQL before deployment: $path"
        }
    }
}
function Clear-StaleIngestJournals {
    if (-not $env:LAPLACE_WORK) { return }
    $workRoot = $env:LAPLACE_WORK
    $dirs = [System.Collections.Generic.List[string]]::new()
    $dirs.Add((Join-Path $workRoot 'logs\ingest\runs'))
    foreach ($sub in @('clients', 'agents')) {
        $root = Join-Path $workRoot $sub
        if (Test-Path -LiteralPath $root -PathType Container) {
            foreach ($child in (Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue)) {
                if ($sub -eq 'clients') { $dirs.Add((Join-Path $child.FullName 'laplace\logs\ingest\runs')) }
                $dirs.Add((Join-Path $child.FullName 'logs\ingest\runs'))
            }
        }
    }
    foreach ($d in ($dirs | Select-Object -Unique)) {
        if (Test-Path -LiteralPath $d -PathType Container) {
            Get-ChildItem -LiteralPath $d -Filter '*.jsonl' -File -ErrorAction SilentlyContinue |
                Remove-Item -Force -ErrorAction SilentlyContinue
        }
    }
    try {
        $ingestDir = Join-Path $workRoot 'logs\ingest'
        New-Item -ItemType Directory -Path $ingestDir -Force | Out-Null
        [DateTimeOffset]::UtcNow.ToString('O') | Set-Content -LiteralPath (Join-Path $ingestDir '.db-epoch') -Encoding ascii
    } catch {}
}

if($Installed){
    . "$PSScriptRoot/installation/desktop-clients.ps1"
    . "$PSScriptRoot/installation/storage.ps1"
    $declared=Get-DesktopClientDeclaration
    $run=$null
    $receipt=@{host=$declared.host;database=$declared.database;operation=$(if($Drop -eq 'drop'){'recreate'}else{'migrate'});completed=$false}
    $operation=Enter-DesktopStorageOperation
    try{
        $run=Join-Path $env:LAPLACE_WORK ('operations/modular-database-'+[DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ'))
        $null=New-Item -ItemType Directory -Path $run
        if($Drop -and $Drop -ne 'drop'){throw 'The installed deployment accepts only an explicit drop or no drop.'}
        $profile=Read-StorageJson $declared.operator_client.configuration
        if(-not $profile -or [IO.Path]::GetFullPath($profile.installation) -ine [IO.Path]::GetFullPath($declared.installed_config)){throw 'The operator client does not select the declared modular installation.'}
        $selected=Read-StorageJson $profile.installation
        if($selected.host -ine $declared.host -or $selected.socket -ine $declared.socket -or $selected.database -cne $declared.database){throw 'The installed database differs from the declared modular target.'}
        $receipt.installation=$profile.installation;$receipt.release=$selected.release
        [string[]]$options=if($Drop -eq 'drop'){@('--drop')}else{@()}
        & pwsh -NoProfile -File "$PSScriptRoot/installation/Reset-PgExtensionPaths.ps1" -Database $selected.database 2>&1 | Tee-Object -FilePath (Join-Path $run 'pg-paths.log')
        if($LASTEXITCODE){throw "PostgreSQL extension path reset exited $LASTEXITCODE. See $run/pg-paths.log"}
        & py -3 "$PSScriptRoot/installation/deploy-client.py" --configuration $declared.operator_client.configuration --schema $subSchema --psql (Join-Path $env:LAPLACE_PG_DIR 'bin/psql.exe') @options 2>&1 | Tee-Object -FilePath (Join-Path $run 'deploy.log')
        if($LASTEXITCODE){throw "Installed database deployment exited $LASTEXITCODE. See $run/deploy.log"}
        if($Drop -eq 'drop'){ Clear-StaleIngestJournals }
        $receipt.completed=$true
    }finally{
        if($run -and (Test-Path -LiteralPath $run -PathType Container)){
            $receipt.finished_utc=[DateTime]::UtcNow.ToString('o');$receipt|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $run 'receipt.json')
            Write-Host "Receipt: $run/receipt.json"
        }
        Exit-DesktopStorageOperation -Operation $operation
    }
    return
}
$db = if ($env:LAPLACE_CONNINFO -match 'dbname=(\S+)') { $Matches[1] } else { 'default' }
$engineExe = Join-Path $env:LAPLACE_BUILD 'Laplace-Engine\icx-release\laplace.exe'
$psql = Join-Path $env:LAPLACE_PG_DIR 'bin\psql.exe'
# Refuse missing artifacts before changing the database, including an explicit drop.
$flags = if ($env:LAPLACE_FLAGS) { $env:LAPLACE_FLAGS } else { $env:LAPLACE_TIER0 -replace '\.bin$', '.flags' }
foreach ($artifact in @($env:LAPLACE_TIER0, $flags, "$flags.layout", $env:LAPLACE_HIGHWAY)) {
    if (-not (Test-Path -LiteralPath $artifact -PathType Leaf) -or (Get-Item -LiteralPath $artifact).Length -eq 0) {
        throw "missing deployment artifact: $artifact; prepare or install the perf-caches separately (README.md)"
    }
}
# deploy.ps1 drop: validate the target before building. Recreate only after the build and cache checks pass.
if ($Drop -and $Drop -ne 'drop') { throw 'Deployment accepts only an explicit drop or no drop.' }
if ($Drop -eq 'drop' -and (-not $db -or $db -in 'postgres','default','template0','template1')) { throw 'No application database selected for drop.' }
$log = Join-Path $env:LAPLACE_WORK ("logs\deploy\{0:yyyyMMddTHHmmssZ}" -f (Get-Date).ToUniversalTime()); New-Item -ItemType Directory -Force $log | Out-Null
function Step([string]$name, [scriptblock]$body) {
    ''; "=== $name   {0:HH:mm:ss}" -f (Get-Date).ToUniversalTime()
    $global:LASTEXITCODE = 0
    & $body 2>&1 | Where-Object { "$_" -notmatch '^OMP: ' } | Tee-Object -FilePath (Join-Path $log "$name.log")
    if ($LASTEXITCODE) { "=== $name did not finish; what it said is in $log\$name.log"; exit 1 }
}

# The build tree and server extension are shared across databases. Coordinate
# with setup and installed deployments under the same Windows storage lock.
. "$PSScriptRoot/installation/storage.ps1"
function Enter-DatabaseLock {
    try { [IO.File]::Open((Join-Path $env:LAPLACE_LOCKS "ingest-$db.lock"), 'OpenOrCreate', 'ReadWrite', 'None') }
    catch [IO.IOException] { "An ingest of $db is running." | Write-Warning; exit 3 }
}
New-Item -ItemType Directory -Force $env:LAPLACE_LOCKS | Out-Null
$operation = Enter-DesktopStorageOperation
$databaseLock = $null
try {
    # The tuner checks this lock itself before any restart. After tuning,
    # exclude new ingests for the entire build, migration and readback.
    (Enter-DatabaseLock).Dispose()
    Step tune-pg  { & pwsh.exe -NoProfile -File (Join-Path $PSScriptRoot 'tune-pg.ps1') }       # the server's settings: apply, reload, check. a drift fails the deploy
    $databaseLock = Enter-DatabaseLock
    Step build    { & pwsh.exe -NoProfile -File (Join-Path $PSScriptRoot 'build.ps1') install }
    Step highway-fingerprint { & $engineExe highway --fingerprint }
    if ($Drop -eq 'drop') {
        Step drop {
            "SELECT format('DROP DATABASE IF EXISTS %I WITH (FORCE)', :'db')`n\gexec" |
                & $psql -X -w ($env:LAPLACE_CONNINFO -replace 'dbname=\S+', 'dbname=postgres') -v ON_ERROR_STOP=1 -v "db=$db" -f -
        }
        Clear-StaleIngestJournals
    }
    Step pg-paths { & pwsh.exe -NoProfile -File (Join-Path $PSScriptRoot 'installation\Reset-PgExtensionPaths.ps1') -Database $db }
    Step deploy   { & $engineExe deploy --configure-server-cache }
    if (Test-Path -LiteralPath $subSchema) {
        Step substrate-schema { & $psql -X -w $env:LAPLACE_CONNINFO -v ON_ERROR_STOP=1 -1 -q -f (Join-Path $subSchema '10_substrate.sql') -f (Join-Path $subSchema '20_substrate_grants.sql') }
    }
    Step status   { & $engineExe status }
} finally {
    if ($databaseLock) { $databaseLock.Dispose() }
    Close-DesktopStorageOperation $operation
}
''; "=== done   {0:HH:mm:ss}   $log" -f (Get-Date).ToUniversalTime()
