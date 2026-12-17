#Requires -Version 7
[CmdletBinding()]
param([string]$Installation = $(if ($env:LAPLACE_DEVELOPMENT_INSTALLATION) { $env:LAPLACE_DEVELOPMENT_INSTALLATION } else { "$PSScriptRoot/installation.json" }))
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../laplace.env.ps1"
. "$PSScriptRoot/credentials.ps1"
$config = Read-DevelopmentConfig $Installation
$secretsFile = Get-DevelopmentCredentialPath $config
$verifierFile = Get-DevelopmentVerifierKeyPath $config
$keyRing = Initialize-DevelopmentKeyRing
$policyFile = Join-Path (Split-Path -Parent $keyRing) 'workloads.json'
$receipt = [ordered]@{client=$config.client;checked_utc=[DateTime]::UtcNow.ToString('o');checks=@{};passed=$false}
$output = Join-Path $env:LAPLACE_WORK ('operations/desktop-enrollment-' + [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '.json')
try {
    Assert-DevelopmentPrivateFile $secretsFile
    Assert-DevelopmentPrivateFile $verifierFile
    $receipt.checks['encrypted-user-bound-files-with-private-acl'] = 'passed'
    $secrets = Get-DevelopmentSecrets $config
    if (-not $secrets.'laplace-api'.operator_token) { throw 'Local secrets bundle is missing laplace-api operator token.' }
    $receipt.checks['local-secrets-readable'] = 'passed'
    $receipt.record_count = $secrets.Count
    $material = Read-DevelopmentVerifierKey $config
    $assertion = Get-DevelopmentWorkloadAssertion $config $policyFile
    if ($assertion -cnotmatch '^[A-Za-z0-9_-]+[.][A-Za-z0-9_-]+[.][A-Za-z0-9_-]+$') {
        throw 'Local verifier did not produce a signed JWT assertion.'
    }
    $receipt.verifier_kid = $material.kid
    $receipt.checks['local-rsa-assertion-matches-policy'] = 'passed'
    $receipt.passed = $true
} finally {
    [void](New-Item -ItemType Directory -Path (Split-Path -Parent $output) -Force)
    $receipt | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $output
    $receipt | ConvertTo-Json -Depth 4
    Write-Host "Enrollment evidence: $output"
}
