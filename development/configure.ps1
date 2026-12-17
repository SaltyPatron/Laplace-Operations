#Requires -Version 7
[CmdletBinding()]
param([string]$Installation = $(if ($env:LAPLACE_DEVELOPMENT_INSTALLATION) { $env:LAPLACE_DEVELOPMENT_INSTALLATION } else { "$PSScriptRoot/installation.json" }))
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../laplace.env.ps1"
. "$PSScriptRoot/../secrets/process.ps1"
. "$PSScriptRoot/credentials.ps1"
$config = Read-DevelopmentConfig $Installation
$windowsAuth = $config.PSObject.Properties['authentication'] -and $config.authentication -eq 'sspi'
$keyRing = Initialize-DevelopmentKeyRing
Write-Host "Persistent browser key ring: $keyRing"
if ($windowsAuth) {
    & "$PSScriptRoot/configure-windows.ps1" -Installation $Installation
} else {
    throw 'Non-SSPI remote development provisioning is unsupported; configure local Windows SSPI in development/installation.json.'
}
& "$PSScriptRoot/enroll.ps1" -Installation $Installation
