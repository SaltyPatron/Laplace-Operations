#Requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('acquire','release','status','inspect','plan','ingest')][string]$Action,
    [ValidateRange(1,360)][int]$Minutes = 30,
    [ValidatePattern('^[a-f0-9]{32}$')][string]$Lease,
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string]$ControlHost='hart-server',
    [ValidatePattern('^/[A-Za-z0-9/._-]+$')][string]$Gcloud='/home/ahart/google-cloud-sdk/bin/gcloud'
)
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../secrets/process.ps1"
$config=Get-Content "$PSScriptRoot/installation.json" -Raw | ConvertFrom-Json
$project=$config.LAPLACE_GCP_PROJECT
$instance=$config.LAPLACE_CLOUD_INSTANCE
$zone=$config.LAPLACE_CLOUD_ZONE
foreach ($name in $project,$instance,$zone) {
    if ($name -cnotmatch '^[a-z][a-z0-9-]+$') { throw 'Invalid cloud declaration' }
}
if ($Action -eq 'release' -and !$Lease) { throw 'Release needs the operator lease ID returned by acquire' }
if ($Action -ne 'acquire' -and $PSBoundParameters.ContainsKey('Minutes')) { throw 'Minutes applies to acquire' }
if ($Action -notin 'acquire','release' -and $Lease) { throw 'Lease selects an acquisition or release' }
if ($Action -in 'inspect','plan','ingest') {
    $program = "$PSScriptRoot/../installation/linux_job.py"
    if ($IsWindows) { & py -3 -B -X utf8 $program $Action } else { & python3 -B $program $Action }
    exit $LASTEXITCODE
}
$sshArgs=@('-o','BatchMode=yes','-o','ConnectTimeout=10',$ControlHost)
if ($Action -ne 'status') {
    if (!$Lease) { $Lease=[guid]::NewGuid().ToString('N') }
    Write-Host "Operator lease $Lease"
    $source=[IO.File]::ReadAllText("$PSScriptRoot/lease.sh").Replace("`r`n","`n")
    $bin=$Gcloud.Substring(0,$Gcloud.LastIndexOf('/'))
    $command="env PATH=$bin`:`$PATH OPERATOR_LEASE=$Lease PROJECT=$project INSTANCE=$instance ZONE=$zone OPERATION=$Action MINUTES=$Minutes bash -s"
    $null=Invoke-Program ssh ($sshArgs + $command) $source -TimeoutSeconds 240
}
$command="$Gcloud compute instances describe $instance --project=$project --zone=$zone --format='json(name,status,machineType,cpuPlatform,lastStartTimestamp)'"
$vm=Invoke-Program ssh ($sshArgs + $command) | ConvertFrom-Json
if ($vm.name -ne $instance -or ($Action -eq 'acquire' -and $vm.status -ne 'RUNNING')) { throw 'GCP readback failed' }
[ordered]@{operation=$Action; lease=$Lease; vm=$vm} | ConvertTo-Json -Depth 4
