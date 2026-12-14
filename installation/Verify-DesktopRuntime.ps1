#Requires -Version 7
[CmdletBinding()]
param([string]$SourcePath,[string]$Installation=$env:LAPLACE_IIS_INSTALLATION,[switch]$Browser)
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../laplace.env.ps1"
. "$PSScriptRoot/../development/credentials.ps1"
if(-not $SourcePath){$SourcePath=Join-Path $env:LAPLACE_SRC 'Laplace'}
if(-not $Installation){$Installation=$env:LAPLACE_IIS_INSTALLATION}
$verifier=Join-Path $SourcePath 'deploy/windows/Verify-IisApplication.ps1'
if(-not(Test-Path -LiteralPath $verifier -PathType Leaf)){throw 'The monorepo installed-runtime verifier is absent.'}
$config=Read-DevelopmentConfig "$PSScriptRoot/../development/installation.json"
$iis=Get-Content -LiteralPath $Installation -Raw|ConvertFrom-Json
if($config.database_host -ine $iis.database.host -or $config.substrate_database -ne $iis.database.substrate_database -or
   $config.application_database -ne $iis.database.application_database){throw 'Development credentials and installed IIS databases select different targets.'}
if($Browser -and -not [IO.Path]::IsPathFullyQualified($env:LAPLACE_ACCEPTANCE_RESULTS)){
    throw 'The browser check requires a registered acceptance result directory.'
}
& $verifier -Installation $Installation -ReceiptDirectory $env:LAPLACE_ACCEPTANCE_RESULTS -Browser:$Browser
