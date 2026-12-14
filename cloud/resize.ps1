#Requires -Version 7
# Preserve both disks. Recalculate PostgreSQL sizing for smaller machines. The host must be idle and production must be on staging.
[CmdletBinding()]
param([Parameter(Mandatory)][ValidateSet('c3-standard-8','c3-highmem-4','c3-standard-4')][string]$MachineType)
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../secrets/process.ps1"
$spec=Get-Content -Raw "$PSScriptRoot/installation.json" | ConvertFrom-Json
$project=$spec.LAPLACE_GCP_PROJECT
$zone=$spec.LAPLACE_CLOUD_ZONE
$vm=$spec.LAPLACE_CLOUD_INSTANCE
if ($vm -cne 'hart-cloud' -or $project -cnotmatch '^[a-z][a-z0-9-]+$' -or $zone -cnotmatch '^[a-z][a-z0-9-]+$') { throw 'Unexpected target' }
$transport=@('-o','ConnectTimeout=6','-o','BatchMode=yes')
function Invoke-CloudInstance([string]$Verb,[string]$Options='') {
    $command="google-cloud-sdk/bin/gcloud compute instances $Verb $vm --zone=$zone --project=$project --quiet $Options"
    Invoke-Program ssh ($transport+@('hart-server',$command)) -TimeoutSeconds 360
}
function Read-CloudMachine {
    $state=Invoke-CloudInstance describe "--format='json(status,machineType,disks)'" | ConvertFrom-Json
    $names=@($state.disks | ForEach-Object { ($_.source -split '/')[-1] } | Sort-Object)
    if (($names -join ',') -ne 'hart-cloud,hart-cloud-data' -or ($state.disks.type | Where-Object { $_ -ne 'PERSISTENT' })) { throw 'Unexpected attached volumes' }
    [pscustomobject]@{type=($state.machineType -split '/')[-1];state=$state.status}
}
$before=Read-CloudMachine
if ($before.state -ne 'RUNNING' -or $before.type -notin 'c3-standard-8','c3-highmem-4','c3-standard-4') { throw 'Expected the running C3 installation' }
if ($before.type -eq $MachineType) { return $before }
$check=& pwsh -NoProfile -File "$PSScriptRoot/../acceptance/cloud-off-serving.ps1" -InspectFallback | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$check.database.matched_session -or $check.database.host -ne 'hart-server') { throw 'Production fallback unconfirmed' }
$preflight=@'
set -e
[[ $(hostname -s) == hart-cloud ]]
! pgrep -x laplace >/dev/null || exit 1
! pgrep -x Runner.Worker >/dev/null || exit 1
flock -n /run/lock/laplace/host-resource.lock true
[[ $(psql -XwAtq -h /tmp -U laplace -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()") == 0 ]]
findmnt -nro UUID /data
systemctl is-active laplace-idle-stop.timer || true
'@
$prior=(Invoke-Program ssh ($transport+@($vm,'bash -s')) ($preflight.Replace("`r","")+"`n")).Trim().Split("`n")
if ($prior.Count -ne 2 -or $prior[0] -notmatch '^[a-f0-9-]{36}$' -or $prior[1] -notin 'active','inactive') { throw 'Unexpected host state' }
$ops='/repos/work/agents/Laplace/Laplace/Laplace/.ci-dependencies/Laplace-Operations'
function Invoke-CloudSizing([string]$Facts) {
    $hostScript=@"
set -euo pipefail
cd $ops
[[ `$(hostname -s) == hart-cloud ]]
[[ `$(findmnt -nro UUID /data) == $($prior[0]) ]]
sudo -n bash ./setup.sh locks
sudo -n env $Facts bash ./tune-pg.sh --plan | grep -E 'memory_kb|over_kb|shared_buffers|max_connections'
sudo -n env $Facts flock -n /run/lock/laplace/host-resource.lock bash ./tune-pg.sh
sudo -n env $Facts bash ./setup.sh kernel settings
"@
    Invoke-Program ssh ($transport+@($vm,'bash -s')) ($hostScript.Replace("`r","")+"`n") -TimeoutSeconds 300
}
if ($MachineType -eq 'c3-standard-4') {
    # Stage a smaller memory footprint before booting with half the RAM.
    $ram=(Invoke-Program ssh ($transport+@($vm,'grep ^MemTotal /proc/meminfo'))).Trim().Split(' ',[StringSplitOptions]::RemoveEmptyEntries)
    $targetKb=[math]::Floor([long]$ram[1]/2)
    Invoke-CloudSizing "TUNE_FACT_THREADS=4 TUNE_FACT_CORES=2 TUNE_FACT_RAM_KB=$targetKb"
}
Write-Host "Changing $vm from $($before.type) to $MachineType"
$failure=$null
$null=Invoke-CloudInstance stop
try {
    $null=Invoke-CloudInstance 'set-machine-type' "--machine-type=$MachineType"
    $null=Invoke-CloudInstance start
} catch {
    $failure=$_
    if ((Read-CloudMachine).state -eq 'TERMINATED') {
        $null=Invoke-CloudInstance 'set-machine-type' "--machine-type=$($before.type)"
        $null=Invoke-CloudInstance start
    }
}
$after=Read-CloudMachine
if ((!$failure -and $after.type -ne $MachineType) -or $after.state -ne 'RUNNING') { throw 'Machine type readback failed' }
$deadline=[DateTime]::UtcNow.AddMinutes(4)
do {
    try {
        $mounted=(Invoke-Program ssh ($transport+@($vm,'findmnt -nro UUID /data')) -TimeoutSeconds 12).Trim()
        if ($mounted) { break }
    } catch { Start-Sleep -Seconds 4 }
} while ([DateTime]::UtcNow -lt $deadline)
if ($mounted -cne $prior[0]) { throw 'Database volume missing or changed after restart' }
if ($prior[1] -eq 'inactive') { $null=Invoke-Program ssh ($transport+@($vm,'sudo -n systemctl stop laplace-idle-stop.timer')) }
Invoke-CloudSizing ''
Invoke-Program ssh ($transport+@($vm,'set -e; systemctl is-active pgdata.service; nproc; df -h /data; psql -XwAtq -h /tmp -U laplace -d laplace -c "select current_database(),laplace_isa(),laplace_fingerprint(),laplace_highway_fingerprint()"'))
$after

if ($failure) { throw $failure }
