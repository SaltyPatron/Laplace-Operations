#Requires -Version 7
[CmdletBinding()]
param(
    [string]$Installation = $(if ($env:LAPLACE_DEVELOPMENT_INSTALLATION) { $env:LAPLACE_DEVELOPMENT_INSTALLATION } else { "$PSScriptRoot/installation.json" }),
    [string]$PolicyFile = '',
    [string]$Expires = ''
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../laplace.env.ps1"
. "$PSScriptRoot/credentials.ps1"
$config = Read-DevelopmentConfig $Installation
$keyInfo = Initialize-DevelopmentVerifierKey $config
$keyRing = Initialize-DevelopmentKeyRing
if (-not $PolicyFile) {
    $PolicyFile = Join-Path (Split-Path -Parent $keyRing) 'workloads.json'
}
$expiry = if ($Expires) { $Expires } else { [DateTimeOffset]::UtcNow.AddYears(1).ToString('o') }
if (Test-Path -LiteralPath $PolicyFile -PathType Leaf) {
    $existing = Get-Content -LiteralPath $PolicyFile -Raw | ConvertFrom-Json -DateKind String
    $active = @($existing.grants | Where-Object { $_.enabled -eq $true })
    if (-not $Expires -and $active.Count -eq 1 -and $active[0].expiresAt) {
        $expiry = [string]$active[0].expiresAt
    }
}
$argsList = @(
    '-3', (Join-Path $PSScriptRoot '../secrets/enroll-delivery.py'),
    '--local-policy', $PolicyFile,
    '--environment', 'development',
    '--public-key', $keyInfo.public_path,
    '--workspace', 'deployment-verification',
    '--owner', 'Laplace-Operations',
    '--purpose', 'deployment verification',
    '--scope', 'runtime.read',
    '--expires', $expiry
)
$null = Invoke-Program py $argsList -TimeoutSeconds 30
$null = Get-DevelopmentWorkloadAssertion $config $PolicyFile
Write-Host "Enrolled local RSA-2048 verifier key ($($keyInfo.kid)) and reconciled $PolicyFile."
