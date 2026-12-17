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
    [string]$RuntimeUser = 'laplace-api',
    [string]$Prefix = '/opt/laplace',
    [string]$MachineFile = '/etc/laplace/machine.env',
    [string]$VerificationBase = '',
    [string]$RootCertificate = '',
    [switch]$Select
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/process.ps1"
. "$PSScriptRoot/../installation/runtime-source.ps1"
function Sh([string]$Value) { "'" + $Value.Replace("'", "'\''") + "'" }
$roleSource = Get-LaplaceRuntimeSource -Name database-role.py
$null = [Net.IPAddress]::Parse($ClientAddress)
if ($Select -and -not $VerificationBase) {
    throw '-Select requires -VerificationBase (HTTPS or loopback API origin).'
}
$password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
$payload = @{
    database = $Database; role = $Role; password = $password; client_address = $ClientAddress
    psql = $PsqlPath; admin_socket = $AdminSocket; admin_role = $AdminRole; lock = $HostLock; port = $Port
}
$program = [Convert]::ToBase64String([IO.File]::ReadAllBytes($roleSource))
$command = "python3 -c 'import base64;exec(base64.b64decode(`"$program`"))'"
Invoke-Program ssh @('-o','BatchMode=yes','-o','ConnectTimeout=10',$DatabaseHost,$command) ($payload | ConvertTo-Json -Compress)
$syncPayload = @{
    substrate = @{
        database_host = $DatabaseHost
        port = $Port
        database = $Database
        role = $Role
        password = $password
    }
} | ConvertTo-Json -Compress
$syncArgs = @('sudo','-n','python3','/usr/local/libexec/laplace-database-sync.py',
    '--host',$ClientHost,'--user',$RuntimeUser,'--prefix',$Prefix,'--machine-file',$MachineFile,
    '--lock',$HostLock,'--credential-stdin')
if ($RootCertificate) { $syncArgs += @('--root-certificate',$RootCertificate) }
if ($Select) { $syncArgs += @('--select','--verification-base',$VerificationBase) }
Invoke-Program ssh @('-o','BatchMode=yes','-o','ConnectTimeout=10',$ClientHost,(($syncArgs | ForEach-Object { Sh $_ }) -join ' ')) $syncPayload -TimeoutSeconds 120
$payload = $null; $syncPayload = $null; $password = $null
Write-Output "Provisioned $Role on ${DatabaseHost}:${Port}/$Database and synchronized host-local credentials on $ClientHost."
