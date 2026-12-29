$ErrorActionPreference='Stop'
$env:COMPUTERNAME='HART-DESKTOP'
$entry=Join-Path $PSScriptRoot '../laplace.ps1'
function Plan([string]$Components,[switch]$Force,[string]$Package){
    $args=@('-NoProfile','-File',$entry,'deploy','desktop','-Components',$Components,'-Plan')
    if($Force){$args+='-Force'}
    if($Package){$args+=@('-Package',$Package)}
    $lines=@(& pwsh @args 2>&1)
    if($LASTEXITCODE){throw ($lines -join "`n")}
    $lines -join "`n"
}
$web=Plan web
if($web -match 'tune-pg|install-windows-client|Invoke-IisDatabase|ComponentSelection (?!web\b)'){
    throw 'Web delivery selected unrelated modular, PostgreSQL or migration work.'
}
$api=Plan 'api,cli'
if($api -notmatch 'Components: api, cli, web' -or $api -match 'tune-pg|install-windows-client'){
    throw 'API/CLI delivery did not select its frontend dependency independently.'
}
$engine=Plan engine
if($engine -notmatch 'Components: api, cli, migrations, modular, uci, web' -or
   $engine -notmatch 'install-windows-client' -or $engine -notmatch 'Build-IisPackage' -or
   $engine -match 'tune-pg|ExtensionOnly|Reset-PgExtensionPaths'){
    throw 'Engine delivery must update all ABI consumers without rebuilding the PostgreSQL extension.'
}
$modular=Plan modular -Force
if($modular -notmatch 'install-windows-client.*-Force' -or $modular -match 'Build-IisPackage|tune-pg'){
    throw 'Modular-only or explicit-force selection was lost.'
}
if($modular -notmatch 'Migrate the installed modular substrate'){
    throw 'Modular delivery selected a client without updating its substrate.'
}
if($modular -notmatch 'deploy-client\.py.*--schema .*[\\/]db[\\/]schema' -or
   $modular -notmatch 'Inputs: .*Laplace:db/schema/10_substrate.sql, Laplace:db/schema/20_substrate_grants.sql' -or
   $web -match 'Laplace:db/schema/10_substrate.sql'){
    throw 'The modular migration must select and fingerprint both schema files independently of web delivery.'
}
$all=Plan all
$postgres=Plan postgres
if ($postgres -notmatch 'Inputs: [^\r\n]*Laplace-postgres, Laplace-Engine, Laplace-Operations:build.ps1') {
    throw 'The extension compiler step must track the Engine source and firmware used to compile selectors.'
}
if($engine -notmatch 'Reconcile application and substrate from installed migrations' -or
   $modular -notmatch 'Reconcile database even when package inputs match' -or
   $web -match 'Reconcile application|Reconcile database'){
    throw 'Data reconciliation must follow selected migration owners even for unchanged inputs.'
}
if($postgres -notmatch 'install-windows-client.*-ConfigureDatabase' -or
   $postgres -notmatch 'rebind-current.sql' -or
   $postgres.IndexOf('Package modular Native') -ge $postgres.IndexOf('Migrate the installed modular substrate') -or
   $postgres.IndexOf('Migrate the installed modular substrate') -ge $postgres.IndexOf('Build selected components')){
    throw 'PostgreSQL delivery must reconcile the extension before publishing IIS consumers.'
}
if($all -notmatch 'tune-pg' -or $all -notmatch 'install-windows-client' -or $all -notmatch 'Build-IisPackage'){
    throw 'Full delivery lost a component owner.'
}
if($all -notmatch 'desktop-uci.ps1.*-Publish' -or $web -match 'desktop-uci.ps1'){
    throw 'UCI connector publication must follow UCI component selection and leave web-only delivery independent.'
}
# The Operations host installs and rebinds the extension. IIS starts the
# installed modular reader during publication and must see its new ABI.
$previous=-1
foreach ($step in 'Build and install Laplace PostgreSQL extension',
                  'Reset PostgreSQL extension paths and rebind functions',
                  'Package modular Native, Engine and MCP',
                  'Migrate the installed modular substrate',
                  'Build selected components, compose and activate IIS',
                  'Verify selected installed components') {
    $position=$all.IndexOf($step)
    if ($position -le $previous) { throw "Missing or out-of-order delivery step: $step" }
    $previous=$position
}
if($modular -notmatch 'install-windows-client.*-ConfigureDatabase' -or $all -notmatch 'install-windows-client.*-ConfigureDatabase'){
    throw 'The host deployment must select server-local caches before client compatibility verification.'
}
$prepared=Plan all -Package (Join-Path ([IO.Path]::GetTempPath()) 'prepared-package')
if($prepared -notmatch 'Publish-IisRuntime.ps1' -or $prepared -match 'Build-IisPackage|tune-pg|install-windows-client'){
    throw 'Prepared package activation selected a build or an unrelated installation.'
}
'Desktop component selection: web, API/CLI dependencies, isolated modular force and full delivery passed.'
