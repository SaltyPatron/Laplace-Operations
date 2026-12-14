#Requires -Version 7
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Results)
$ErrorActionPreference='Stop'
if(-not [IO.Path]::IsPathFullyQualified($Results)){throw 'Provide an absolute results directory.'}
$null=[IO.Directory]::CreateDirectory($Results)
$repo=(Resolve-Path "$PSScriptRoot/../../Laplace").Path
. "$repo/scripts/win/machine-env.ps1"
if($env:COMPUTERNAME -ine 'HART-DESKTOP'){throw 'Expected desktop development host.'}
$db='laplace_auth_test_'+[guid]::NewGuid().ToString('N')
$server=$env:COMPUTERNAME
$maintenance='laplace'
$pg=@('-h',$server,'-p','5432','-w')
$created=$false
try{
    createdb @pg --maintenance-db=$maintenance -T template0 $db
    if($LASTEXITCODE){throw 'Isolated application database unavailable.'}
    $created=$true
    $check=(psql @pg -X -At -d $db -c 'select current_database()')
    if($LASTEXITCODE -or $check -cne $db){throw 'Application test target mismatch.'}
    psql @pg -qX -v ON_ERROR_STOP=1 -d $db -f "$repo/db/schema/30_app.sql" >"$Results/fixture-install.log" 2>&1
    if($LASTEXITCODE){throw 'Application schema failed.'}
    $env:LAPLACE_TEST_APP_DB="Host=$server;Database=$db;Username=$env:USERNAME;SSL Mode=Require"
    $env:LAPLACE_APP_DB=$env:LAPLACE_TEST_APP_DB
    dotnet test "$repo/app/Laplace.Endpoints.OpenAICompat.Tests" -c Release --no-build --filter 'FullyQualifiedName~PlatformAccessDatabaseTests|FullyQualifiedName~PlatformOwnerDatabaseTests|FullyQualifiedName~BrowserIdentityTests.PostgresIdentityStore|FullyQualifiedName~BrowserIdentityTests.BrowserWorkspaceChecks' >"$Results/app-database.log" 2>&1
    if($LASTEXITCODE){throw 'Application database test failed.'}
    Get-Content "$Results/app-database.log" | Select-Object -Last 1
}finally{
    if($created -and $db -cmatch '^laplace_auth_test_[a-f0-9]{32}$'){
        dropdb @pg --maintenance-db=$maintenance $db
        if($LASTEXITCODE){throw "Could not dispose $db"}
    }
}
