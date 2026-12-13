#Requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._-]*$')][string]$DatabaseHost,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._-]*$')][string]$ClientHost,
    [Parameter(Mandatory)][string]$ClientAddress,
    [Parameter(Mandatory)][ValidatePattern('^[a-z][a-z0-9_-]*$')][string]$Database,
    [Parameter(Mandatory)][string]$PsqlPath,
    [Parameter(Mandatory)][string]$AdminSocket,
    [Parameter(Mandatory)][ValidatePattern('^[a-z][a-z0-9_-]*$')][string]$AdminRole,
    [ValidateRange(1,65535)][int]$Port = 5432,
    [ValidatePattern('^[a-z][a-z0-9_-]*$')][string]$Role = 'laplace_runtime',
    [string]$HostLock = '/run/lock/laplace/host-resource.lock',
    [switch]$AllowTargetChange
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/process.ps1"
. "$PSScriptRoot/../installation/runtime-source.ps1"
$roleSource = Get-LaplaceRuntimeSource -Name database-role.py
$null = [Net.IPAddress]::Parse($ClientAddress)
$path = "kv/hosts/$ClientHost/substrate"
$names = Invoke-Program bao @('kv','list','-format=json',"kv/hosts/$ClientHost") | ConvertFrom-Json
if ('substrate' -notin @($names)) {
    $record = @{
        database_host = $DatabaseHost; database = $Database; role = $Role; port = $Port
        password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
    }
    $null = Invoke-Program bao @('kv','put','-cas=0',$path,'-') ($record | ConvertTo-Json -Compress)
}
$current = (Invoke-Program bao @('kv','get','-format=json',$path) | ConvertFrom-Json).data
$record = $current.data
$version = [int]$current.metadata.version
$selectionChanged = ($record.database_host -ne $DatabaseHost -or $record.database -ne $Database -or $record.role -ne $Role -or [int]$record.port -ne $Port)
if ($selectionChanged -and -not $AllowTargetChange) {
    throw 'Existing substrate credential names a different selection; refusing implicit replacement. Use secrets/substrate-reconciler.ps1 -Phase reconcile for automated RBAC target switching, or pass -AllowTargetChange explicitly.'
}
$payload = @{
    database = $Database; role = $Role; password = $record.password; client_address = $ClientAddress
    psql = $PsqlPath; admin_socket = $AdminSocket; admin_role = $AdminRole; lock = $HostLock; port = $Port
}
$program = [Convert]::ToBase64String([IO.File]::ReadAllBytes($roleSource))
$command = "python3 -c 'import base64;exec(base64.b64decode(`"$program`"))'"
Invoke-Program ssh @('-o','BatchMode=yes','-o','ConnectTimeout=10',$DatabaseHost,$command) ($payload | ConvertTo-Json -Compress)
if ($selectionChanged -and $AllowTargetChange) {
    $updated = @{
        database_host = $DatabaseHost; database = $Database; role = $Role; port = $Port
        password = $record.password
    }
    $null = Invoke-Program bao @('kv','put',"-cas=$version",$path,'-') ($updated | ConvertTo-Json -Compress)
    $updated = $null
}
$payload = $null; $record = $null; $current = $null
Write-Output "Substrate credential stored at $path; install it on the consumer before selecting this target."
