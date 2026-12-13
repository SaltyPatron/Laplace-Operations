#Requires -Version 7
param([string]$Python)
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../secrets/application-runtime.ps1"
$repository = Get-LaplaceRuntimeRepository
$runtime = Join-Path $repository 'deploy/linux/runtime'
$application = Join-Path $runtime 'application-runtime.py'
$sync = Join-Path $runtime 'database-sync.py'
$tuner = (Get-Item -LiteralPath "$PSScriptRoot/../tune-pg.sh").FullName
$config = (Get-Content -Raw -LiteralPath "$PSScriptRoot/../secrets/application-runtime-installation.json" | ConvertFrom-Json -AsHashtable).production
foreach ($operation in 'prepare','activate','resources') {
    $expected = @($application, $sync)
    if ($operation -eq 'resources') { $expected += $tuner }
    $sources = @(Get-ApplicationRuntimeFiles $repository $operation)
    if (Compare-Object $expected $sources -SyncWindow 0) { throw "Incorrect sources for $operation" }
}
if ((Get-LaplaceRuntimeSource database-role.py) -ne (Join-Path $runtime 'database-role.py')) {
    throw 'Provisioning selected a different checkout'
}
foreach ($operation in 'verify','resources-check') {
    $request = New-ApplicationRuntimeVerification $config $repository $operation
    $payload = $request.payload | ConvertFrom-Json
    if ($payload.source -cne [IO.File]::ReadAllText($application) -or $payload.phase -cne $operation) {
        throw "$operation must run the same program as installation"
    }
    $expectedTuner = if ($operation -eq 'resources-check') { [IO.File]::ReadAllText($tuner) }
    if ($payload.tuner -cne $expectedTuner) { throw "Incorrect runtime tuner for $operation" }
}
if (-not $Python) {
    $Python = if ($IsWindows) { & py -3 -c 'import sys;print(sys.executable)' } else { (Get-Command python3).Source }
}
$root=Join-Path ([IO.Path]::GetTempPath()) ('runtime-owner-'+[guid]::NewGuid().ToString('N'))
try{
    $owner=Join-Path $root 'deploy/linux/runtime/application-runtime.py'
    $null=New-Item -ItemType Directory -Path (Split-Path -Parent $owner) -Force
    @'
import json,sys
def main(argv, *, resource_tuner):
    assert argv in (["--phase","verify","--stdout-only"], ["--phase","resources-check","--stdout-only"])
    assert (resource_tuner is not None) == (argv[1] == "resources-check")
    if resource_tuner is not None:
        assert "tune_check()" in resource_tuner
    print(json.dumps({"configuration":json.load(sys.stdin),"owner":"fixture"}))
'@ | Set-Content -LiteralPath $owner
    $config=@{host='test-host';state='private state';value="quoting ' and \ and `" remain literal"}
    foreach($phase in 'verify','resources-check'){
    $request=New-ApplicationRuntimeVerification $config $root $phase
    if(($request.arguments[0..3] -join ',') -cne 'sudo,-n,python3,-c'){throw 'Verification requested an installation command.'}
    $result=Invoke-Program $Python @('-c',$request.arguments[-1]) $request.payload|ConvertFrom-Json
    if($result.owner -ne 'fixture' -or $result.configuration.value -cne $config.value){throw 'Canonical verifier source or configuration changed during transport.'}
    }
    foreach ($operation in 'prepare','activate','resources') {
        $refused = $false
        try { Get-ApplicationRuntimeFiles $root $operation | Out-Null }
        catch { if ($_.Exception.Message -notlike '*database-sync.py') { throw }; $refused = $true }
        if (-not $refused) { throw "$operation accepted an incomplete checkout" }
    }
    Remove-Item -LiteralPath $owner
    $refused=$false;try{New-ApplicationRuntimeVerification $config $root|Out-Null}catch{$refused=$true}
    if(-not $refused){throw 'Missing owner did not stop verification before SSH.'}
    'Runtime verification: canonical owner, exact arguments, literal payload, no remote installer transfer and absent-owner refusal passed.'
}finally{
    if([IO.Path]::GetDirectoryName($root) -ine [IO.Path]::GetTempPath().TrimEnd('\','/')){throw 'Invalid verification fixture cleanup root.'}
    Remove-Item -LiteralPath $root -Recurse -Force
}
