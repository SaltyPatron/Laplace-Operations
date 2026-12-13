#Requires -Version 7
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../secrets/process.ps1"
. "$PSScriptRoot/../installation/runtime-source.ps1"
$sites=(Get-Content "$PSScriptRoot/../network/environments.json" -Raw | ConvertFrom-Json).environments
$program="$PSScriptRoot/ingest_readback.py"
$source=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([IO.File]::ReadAllText($program)))
$helper=[IO.File]::ReadAllText((Join-Path (Get-LaplaceRuntimeRepository) 'scripts/platform-access-audit.py'))
$failed=$false
foreach ($site in $sites) {
    $payload=@{host=$site.host;origin=$site.browser_origin;audit=$helper}
    try {
        if ($site.name -eq 'desktop') {
            . "$PSScriptRoot/../development/credentials.ps1"
            $d=Get-Content "$PSScriptRoot/../development/installation.json" -Raw | ConvertFrom-Json
            if ($site.host -ine $env:COMPUTERNAME -or $site.browser_origin -ne 'https://dev.hartonomous.com') { throw 'Unexpected desktop installation' }
            $session=New-DevelopmentBaoSession $d
            try {
                $path=(Get-DevelopmentSecretPaths $d)['laplace-api'] -replace '^kv/','kv/data/'
                $payload.token=(Invoke-DevelopmentBao $d GET $path $session).data.data.operator_token
                if (!$payload.token) { throw 'No operator credential on desktop' }
                Invoke-Program py @('-3','-B','-X','utf8',$program) ($payload | ConvertTo-Json -Compress)
            } finally {
                $payload.Remove('token')
                $null=Invoke-DevelopmentBao $d POST 'auth/token/revoke-self' $session @{}
            }
        } else {
            if ("$($site.host) $($site.browser_origin)" -notin 'hart-server https://staging.hartonomous.com','hart-prod https://www.hartonomous.com') { throw 'Unexpected hosted installation' }
            $command="python3 -B -c 'import base64;exec(base64.b64decode(`"$source`"))'"
            if ($site.name -eq 'production') { $command="sudo -n -u laplace-runner $command" }
            $output=Invoke-Program ssh @('-o','BatchMode=yes',$site.host,$command) ($payload | ConvertTo-Json -Compress)
            $output
            if ((($output | ConvertFrom-Json -AsHashtable).ingress_status.Values | Where-Object { $_ -ne 200 })) {
                throw 'The local service returned records but the browser origin rejected the operator request.'
            }
        }
    } catch {
        $failed=$true
        Write-Warning "$($site.name) ingest readback failed. $($_.Exception.Message)"
    }
}
if ($failed) { exit 1 }
