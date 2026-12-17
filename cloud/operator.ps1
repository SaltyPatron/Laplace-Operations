#Requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('acquire','release','status','inspect','plan','ingest','pin','provision-disk')][string]$Action,
    [ValidateNotNullOrEmpty()][string]$Snapshot,
    [switch]$Published,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]$')][string]$Bucket,
    [ValidateRange(1,360)][int]$Minutes = 30,
    [ValidatePattern('^[a-f0-9]{32}$')][string]$Lease,
    [string[]]$Source,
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
if ($Action -eq 'pin' -and (!$Snapshot -or !$Bucket)) { throw 'Pin needs a bucket name and a new local snapshot file' }
if ($Action -ne 'pin' -and $Bucket) { throw 'Bucket applies to pin. Plan and ingest use the bucket pinned in Snapshot.' }
if ($Action -ne 'pin' -and $Source) { throw 'Source applies to pin.' }
if ($Snapshot -and $Action -notin 'pin','plan','inspect','ingest') { throw 'Snapshot applies to pin, plan, inspect or ingest' }
if ($Published -and ($Snapshot -or $Action -notin 'plan','inspect','ingest')) {
    throw 'Use -Published only with plan, inspect or ingest and omit -Snapshot'
}
$sshArgs=@('-o','BatchMode=yes','-o','ConnectTimeout=10',$ControlHost)
if ($Action -eq 'provision-disk') {
    $source=[IO.File]::ReadAllText("$PSScriptRoot/../storage/cloud-disk.sh").Replace("`r`n","`n")
    Invoke-Program ssh ($sshArgs + "GCLOUD_BIN=$Gcloud bash -s -- $project $zone $instance") $source -TimeoutSeconds 180
    $source=(@('operation-lock.sh','storage/cloud-postgres.sh') | ForEach-Object {
        [IO.File]::ReadAllText("$PSScriptRoot/../$_").Replace("`r`n","`n")
    }) -join "`n"
    Invoke-Program ssh @('-o','BatchMode=yes','-o','ConnectTimeout=10',$instance,'sudo -n bash -s') $source -TimeoutSeconds 3600
    exit 0
}
if ($Snapshot -or $Published) {
    $program="$PSScriptRoot/../acceptance/cloud_corpus.py"
    if ($Published) { $arguments=@($Action,'--published') }
    else { $arguments=@($Action,'--snapshot',[IO.Path]::GetFullPath($Snapshot)) }
    if ($Bucket) {
        $bucketInfo=Invoke-Program ssh ($sshArgs + "$Gcloud storage buckets describe gs://$Bucket --format=json") | ConvertFrom-Json
        if ($bucketInfo.location -ne ($zone -replace '-[a-z]$','') -or $bucketInfo.location_type -ne 'region' -or
            $bucketInfo.default_storage_class -ne 'STANDARD' -or $bucketInfo.public_access_prevention -ne 'enforced' -or
            !$bucketInfo.uniform_bucket_level_access) { throw 'Expected a private regional Standard bucket in the VM region' }
        $program="$PSScriptRoot/publish.py"
        $arguments=@('--snapshot',[IO.Path]::GetFullPath($Snapshot),'--bucket',$Bucket,'--control',$ControlHost,'--gcloud',$Gcloud)
        foreach ($src in $Source) {
            foreach ($part in ($src -split ',' | Where-Object { $_.Trim() })) {
                $arguments += @('--source', $part.Trim())
            }
        }
    }
    if ($IsWindows) { & py -3 -B -X utf8 $program @arguments } else { & python3 -B $program @arguments }
    exit $LASTEXITCODE
}
if ($Action -in 'inspect','plan','ingest') {
    $program = "$PSScriptRoot/../installation/linux_job.py"
    if ($IsWindows) { & py -3 -B -X utf8 $program $Action } else { & python3 -B $program $Action }
    exit $LASTEXITCODE
}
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
