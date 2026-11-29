#Requires -Version 7
<#
.SYNOPSIS
Scoped, least-privilege OpenBao RBAC control-plane service principal for automated
host substrate target reconciliation (enroll | reconcile | verify).

.DESCRIPTION
-Phase enroll:
  Uses an authenticated operator bao session once to write the least-privilege ACL
  policy (laplace-substrate-reconciler), configure the bound AppRole with
  token_no_default_policy=true, token_ttl=5m, token_max_ttl=10m, bind_secret_id=true,
  and store enrollment credentials privately (Windows DPAPI + private ACL or Unix 0600)
  without overwriting existing credentials or printing secret material.

-Phase reconcile:
  Authenticates strictly via the enrolled service-principal AppRole over HTTPS,
  reads the current KV-v2 record and version, verifies PostgreSQL authentication,
  grants, and public.laplace_fingerprint() on the target database BEFORE mutating KV,
  commits the target switch with KV-v2 optimistic concurrency (cas) while preserving
  the existing strong password unless -RotatePassword is explicitly passed, always
  revokes its token in finally, and optionally triggers database-sync.py --select on
  the declared consumer host.

-Phase verify:
  Performs positive and negative RBAC verification proving allowed substrate path
  access, HTTP 403 on forbidden paths (shared secrets, appdb, laplace-api,
  application-runtime, sys/*, auth/approle/*, undeclared hosts), and HTTP 403 after
  auth/token/revoke-self.
#>
[CmdletBinding()]
param(
    [ValidateSet('enroll', 'reconcile', 'verify')][string]$Phase = 'verify',
    [string]$ConfigurationPath = "$PSScriptRoot/substrate-reconciler.json",
    [string]$CredentialsPath = '',
    [string[]]$AllowedHosts = @(),
    [string]$ClientHost = '',
    [string]$DatabaseHost = '',
    [string]$Database = '',
    [string]$Role = '',
    [int]$Port = 0,
    [switch]$RotatePassword,
    [switch]$AllowCreate,
    [switch]$SyncConsumer,
    [switch]$DirectDatabaseVerify,
    [string]$VerificationHost = '',
    [string]$PsqlPath = 'psql',
    [string]$RootCertificate = ''
)

$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/process.ps1"

$script:ReconcilerPolicyName = 'laplace-substrate-reconciler'
$script:ReconcilerRoleName = 'laplace-substrate-reconciler'
$script:ReconcilerBaoTransport = $null
$script:ReconcilerDatabaseVerifier = $null
$script:ReconcilerConsumerSyncer = $null
$script:ReconcilerPrivateFileChecker = $null

function Format-PosixSingleQuoted([string]$Value) {
    "'" + $Value.Replace("'", "'\''") + "'"
}

function Assert-ReconcilerHostName([string]$HostName, [string]$Label = 'host') {
    if ([string]::IsNullOrWhiteSpace($HostName) -or
        $HostName -cnotmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$' -or
        $HostName.Contains('..')) {
        throw "Invalid $Label name."
    }
    $HostName
}

function Assert-ReconcilerIdentifier([string]$Value, [string]$Label) {
    if ([string]::IsNullOrWhiteSpace($Value) -or $Value -cnotmatch '^[a-z][a-z0-9_-]*$') {
        throw "Invalid $Label identifier."
    }
    $Value
}

function Assert-ReconcilerPort([int]$Value) {
    if ($Value -lt 1 -or $Value -gt 65535) {
        throw 'Database port must be between 1 and 65535.'
    }
    $Value
}

function Assert-ReconcilerPassword([string]$Value) {
    if ([string]::IsNullOrEmpty($Value) -or $Value -cnotmatch '^[0-9a-f]{64}$') {
        throw 'Substrate credential password must be a 64-character lowercase hexadecimal string.'
    }
    $Value
}

function Assert-ReconcilerFingerprint([string]$Value) {
    if ([string]::IsNullOrEmpty($Value) -or $Value -cnotmatch '^[0-9a-f]{64}$' -or $Value -eq ('0' * 64)) {
        throw 'Target substrate returned an invalid Tier-0 fingerprint.'
    }
    $Value
}

function Get-ReconcilerBaoAddress([string]$Address) {
    if ([string]::IsNullOrWhiteSpace($Address)) {
        throw 'The OpenBao address must be an HTTPS origin.'
    }
    $uri = $null
    if (-not [Uri]::TryCreate($Address, [UriKind]::Absolute, [ref]$uri) -or
        $uri.Scheme -ne 'https' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment -or $uri.AbsolutePath -ne '/') {
        throw 'The OpenBao address must be an HTTPS origin.'
    }
    $uri.AbsoluteUri.TrimEnd('/')
}

function Read-ReconcilerConfiguration([string]$Path = "$PSScriptRoot/substrate-reconciler.json") {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Substrate reconciler configuration not found: $Path"
    }
    $config = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json -AsHashtable
    $address = Get-ReconcilerBaoAddress ([string]$config.bao_address)
    if ([string]$config.policy_name -cne $script:ReconcilerPolicyName) {
        throw "Declared policy_name must be '$($script:ReconcilerPolicyName)'."
    }
    if ([string]$config.role_name -cne $script:ReconcilerRoleName) {
        throw "Declared role_name must be '$($script:ReconcilerRoleName)'."
    }
    $hosts = @($config.allowed_hosts | ForEach-Object { Assert-ReconcilerHostName ([string]$_) 'allowed_hosts' })
    if ($hosts.Count -eq 0) {
        throw 'Substrate reconciler configuration must declare at least one allowed host.'
    }
    $config.bao_address = $address
    $config.allowed_hosts = @($hosts | Select-Object -Unique)
    if (-not $config.ContainsKey('consumers') -or $null -eq $config.consumers) {
        $config.consumers = @{}
    }
    $config
}

function Get-ReconcilerEnrollmentPath([string]$ExplicitPath = '') {
    $candidate = if ($ExplicitPath) {
        $ExplicitPath
    } elseif ($env:LAPLACE_SUBSTRATE_RECONCILER_CREDENTIALS) {
        $env:LAPLACE_SUBSTRATE_RECONCILER_CREDENTIALS
    } elseif ($IsWindows) {
        Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Laplace/credentials/substrate-reconciler.json'
    } else {
        Join-Path ([Environment]::GetFolderPath('UserProfile')) '.config/laplace/substrate-reconciler.json'
    }
    if (-not [IO.Path]::IsPathFullyQualified($candidate)) {
        throw 'Reconciler enrollment credential path must be absolute.'
    }
    $full = [IO.Path]::GetFullPath($candidate)
    $repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\', '/')
    if ($full.StartsWith($repoRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or
        $full -ieq $repoRoot) {
        throw 'Refusing to store reconciler credentials inside the repository working tree.'
    }
    $full
}

function New-SubstrateReconcilerPolicy([string[]]$Hosts) {
    $validated = @($Hosts | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
        ForEach-Object { Assert-ReconcilerHostName $_ 'allowed_hosts' } |
        Select-Object -Unique)
    if ($validated.Count -eq 0) {
        throw 'At least one declared host is required to generate the reconciler policy.'
    }
    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add('# Least-privilege ACL for the Laplace substrate control-plane reconciler.')
    $lines.Add('# Explicit declared host substrate paths only; zero wildcards or unrelated mounts.')
    foreach ($hostName in $validated) {
        $lines.Add("path `"kv/data/hosts/$hostName/substrate`" {")
        $lines.Add('  capabilities = ["read", "create", "update"]')
        $lines.Add('}')
        $lines.Add("path `"kv/metadata/hosts/$hostName/substrate`" {")
        $lines.Add('  capabilities = ["read"]')
        $lines.Add('}')
    }
    $lines.Add('path "auth/token/lookup-self" {')
    $lines.Add('  capabilities = ["read"]')
    $lines.Add('}')
    $lines.Add('path "auth/token/revoke-self" {')
    $lines.Add('  capabilities = ["update"]')
    $lines.Add('}')
    $policy = ($lines -join "`n") + "`n"
    $null = Test-SubstrateReconcilerPolicyLeastPrivilege -PolicyHcl $policy -Hosts $validated
    $policy
}

function Test-SubstrateReconcilerPolicyLeastPrivilege {
    param(
        [Parameter(Mandatory)][string]$PolicyHcl,
        [Parameter(Mandatory)][string[]]$Hosts
    )
    $validated = @($Hosts | ForEach-Object { Assert-ReconcilerHostName $_ 'allowed_hosts' } | Select-Object -Unique)
    if ($validated.Count -eq 0) {
        throw 'Policy verification requires at least one declared host.'
    }
    $expected = @{}
    foreach ($hostName in $validated) {
        $expected["kv/data/hosts/$hostName/substrate"] = 'create,read,update'
        $expected["kv/metadata/hosts/$hostName/substrate"] = 'read'
    }
    $expected['auth/token/lookup-self'] = 'read'
    $expected['auth/token/revoke-self'] = 'update'

    $stripped = ($PolicyHcl -split "`r?`n" | Where-Object { $_ -notmatch '^\s*(#|$)' }) -join "`n"
    $blockPattern = [regex]'path\s+"([^"]+)"\s*\{\s*capabilities\s*=\s*\[([^\]]*)\]\s*\}'
    $matches = $blockPattern.Matches($stripped)
    if ($matches.Count -eq 0) {
        throw 'Policy contains no valid path capability blocks.'
    }
    $remaining = $blockPattern.Replace($stripped, '').Trim()
    if ($remaining.Length -ne 0) {
        throw 'Policy contains unexpected or unparseable HCL directives.'
    }
    $seen = @{}
    foreach ($match in $matches) {
        $path = $match.Groups[1].Value
        $rawCaps = $match.Groups[2].Value
        if ($path.Contains('*') -or $path.Contains('+')) {
            throw "Policy path must not contain wildcards: $path"
        }
        if ($path.StartsWith('sys/') -or $path.Contains('/shared/') -or
            $path.EndsWith('/appdb') -or $path.EndsWith('/laplace-api') -or
            $path.EndsWith('/application-runtime') -or $path.StartsWith('auth/approle/')) {
            throw "Policy grants access to a forbidden path: $path"
        }
        if (-not $expected.ContainsKey($path)) {
            throw "Policy grants access to an undeclared path: $path"
        }
        if ($seen.ContainsKey($path)) {
            throw "Policy declares duplicate path stanza: $path"
        }
        $caps = @([regex]::Matches($rawCaps, '"([^"]+)"') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
        $joined = $caps -join ','
        if ($joined -cne $expected[$path]) {
            throw "Policy capabilities for $path ('$joined') do not match least-privilege contract ('$($expected[$path])')."
        }
        $seen[$path] = $true
    }
    foreach ($requiredPath in $expected.Keys) {
        if (-not $seen.ContainsKey($requiredPath)) {
            throw "Policy is missing required path stanza: $requiredPath"
        }
    }
    $true
}

function Assert-ReconcilerWindowsAcl {
    param(
        [Parameter(Mandatory)]$Acl,
        [string[]]$AllowedSids = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-18')
    )
    if (-not $Acl.AreAccessRulesProtected) {
        throw 'The reconciler enrollment file inherits permissions.'
    }
    $rules = if ($Acl.PSObject.Properties['Access']) {
        @($Acl.Access)
    } else {
        @($Acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
    }
    if ($rules.Count -eq 0) {
        throw 'The reconciler enrollment file has no explicit access rules.'
    }
    foreach ($entry in $rules) {
        $sid = $entry.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        if ($sid -notin $AllowedSids) {
            throw 'The reconciler enrollment file permits an unrelated principal.'
        }
    }
}

function Assert-ReconcilerEnrollmentFilePrivate([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Reconciler enrollment file not found: $Path"
    }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Reconciler enrollment file must not be a symbolic link or reparse point.'
    }
    if ($null -ne $script:ReconcilerPrivateFileChecker) {
        & $script:ReconcilerPrivateFileChecker $Path
        return
    }
    if ($IsWindows) {
        Assert-ReconcilerWindowsAcl -Acl (Get-Acl -LiteralPath $Path)
    } else {
        $mode = [int][IO.File]::GetUnixFileMode($Path)
        if (($mode -band 0x3F) -ne 0) {
            throw 'The reconciler enrollment file must have mode 0600 (private to owner).'
        }
    }
}

function Write-ReconcilerEnrollment([string]$Path, [hashtable]$Enrollment) {
    $fullPath = Get-ReconcilerEnrollmentPath $Path
    if (Test-Path -LiteralPath $fullPath) {
        throw "Reconciler enrollment file already exists: $fullPath"
    }
    $directory = Split-Path -Parent $fullPath
    if ($directory) {
        [void](New-Item -ItemType Directory -Path $directory -Force)
    }
    $json = $Enrollment | ConvertTo-Json -Compress
    $payloadBytes = $null
    if ($IsWindows) {
        $secure = ConvertTo-SecureString $json -AsPlainText -Force
        try {
            $ciphertext = ConvertFrom-SecureString $secure
        } finally {
            $secure.Dispose()
        }
        $payloadBytes = [Text.Encoding]::UTF8.GetBytes($ciphertext)
        $stream = [IO.File]::Open($fullPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            $acl = [Security.AccessControl.FileSecurity]::new()
            $acl.SetAccessRuleProtection($true, $false)
            foreach ($sid in @(
                [Security.Principal.WindowsIdentity]::GetCurrent().User,
                [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
            )) {
                $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow'))
            }
            $stream.Write($payloadBytes, 0, $payloadBytes.Length)
            $stream.Flush($true)
            $stream.Dispose()
            [IO.FileSystemAclExtensions]::SetAccessControl([IO.FileInfo]::new($fullPath), $acl)
        } catch {
            $stream.Dispose()
            if (Test-Path -LiteralPath $fullPath) { Remove-Item -LiteralPath $fullPath -Force }
            throw
        } finally {
            $stream.Dispose()
        }
    } else {
        $payloadBytes = [Text.Encoding]::UTF8.GetBytes($json + "`n")
        $options = [IO.FileStreamOptions]::new()
        $options.Mode = [IO.FileMode]::CreateNew
        $options.Access = [IO.FileAccess]::Write
        $options.Share = [IO.FileShare]::None
        $options.UnixCreateMode = [IO.UnixFileMode]::UserRead -bor [IO.UnixFileMode]::UserWrite
        $stream = [IO.File]::Open($fullPath, $options)
        try {
            $stream.Write($payloadBytes, 0, $payloadBytes.Length)
            $stream.Flush($true)
        } catch {
            $stream.Dispose()
            if (Test-Path -LiteralPath $fullPath) { Remove-Item -LiteralPath $fullPath -Force }
            throw
        } finally {
            $stream.Dispose()
        }
    }
}

function Read-ReconcilerEnrollment([string]$Path, [string]$ExpectedAddress, [string]$ExpectedRole = $script:ReconcilerRoleName) {
    $fullPath = Get-ReconcilerEnrollmentPath $Path
    $address = Get-ReconcilerBaoAddress $ExpectedAddress
    if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
        throw "Reconciler enrollment file not found: $fullPath"
    }
    $item = Get-Item -LiteralPath $fullPath -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Reconciler enrollment file must not be a symbolic link or reparse point.'
    }
    $enrollment = $null
    if ($IsWindows) {
        $secure = $null
        try {
            $ciphertext = Get-Content -LiteralPath $fullPath -Raw
            $secure = ConvertTo-SecureString $ciphertext.Trim() -ErrorAction Stop
            $enrollment = ([Net.NetworkCredential]::new('', $secure)).Password | ConvertFrom-Json
        } catch {
            throw "Cannot decrypt the reconciler enrollment for this Windows user: $fullPath"
        } finally {
            if ($secure) { $secure.Dispose() }
        }
    } else {
        Assert-ReconcilerEnrollmentFilePrivate $fullPath
        try {
            $enrollment = Get-Content -LiteralPath $fullPath -Raw | ConvertFrom-Json
        } catch {
            throw "Cannot parse the reconciler enrollment file: $fullPath"
        }
    }
    if ($enrollment.version -ne 1 -or
        $enrollment.role -cne $ExpectedRole -or
        $enrollment.address -cne $address -or
        [string]::IsNullOrWhiteSpace([string]$enrollment.role_id) -or
        [string]::IsNullOrWhiteSpace([string]$enrollment.secret_id)) {
        throw 'The reconciler enrollment does not match the declared service principal or OpenBao address.'
    }
    $enrollment
}

function Invoke-ReconcilerBao {
    param(
        [Parameter(Mandatory)][string]$BaoAddress,
        [Parameter(Mandatory)][ValidateSet('GET', 'POST', 'PUT', 'DELETE')][string]$Method,
        [Parameter(Mandatory)][string]$Path,
        [string]$Token = '',
        $Body = $null
    )
    $origin = Get-ReconcilerBaoAddress $BaoAddress
    $cleanPath = $Path.TrimStart('/')
    if ($null -ne $script:ReconcilerBaoTransport) {
        return & $script:ReconcilerBaoTransport $origin $Method $cleanPath $Token $Body
    }
    $parameters = @{
        Uri = "$origin/v1/$cleanPath"
        Method = $Method
        TimeoutSec = 20
        MaximumRedirection = 0
    }
    if ($Token) {
        $parameters.Headers = @{ 'X-Vault-Token' = $Token }
    }
    if ($null -ne $Body) {
        $parameters.ContentType = 'application/json'
        $parameters.Body = $Body | ConvertTo-Json -Depth 6 -Compress
    }
    try {
        Invoke-RestMethod @parameters
    } catch {
        $status = 0
        if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
            $status = [int]$_.Exception.Response.StatusCode
        }
        $ex = [System.InvalidOperationException]::new("OpenBao $Method $cleanPath failed (HTTP $status).")
        $ex.Data['HttpStatusCode'] = $status
        throw $ex
    }
}

function Get-BaoErrorStatus($ErrorRecord) {
    $ex = $ErrorRecord.Exception
    if ($ex -and $ex.Data -and $ex.Data.Contains('HttpStatusCode')) {
        return [int]$ex.Data['HttpStatusCode']
    }
    if ($ex.Message -match 'HTTP (\d{3})') {
        return [int]$Matches[1]
    }
    0
}

function New-ReconcilerBaoSession([string]$BaoAddress, [string]$EnrollmentPath, [string]$RoleName = $script:ReconcilerRoleName) {
    $enrollment = Read-ReconcilerEnrollment -Path $EnrollmentPath -ExpectedAddress $BaoAddress -ExpectedRole $RoleName
    try {
        $response = Invoke-ReconcilerBao -BaoAddress $BaoAddress -Method POST -Path 'auth/approle/login' -Body @{
            role_id = $enrollment.role_id
            secret_id = $enrollment.secret_id
        }
        if (-not $response.auth -or [string]::IsNullOrWhiteSpace([string]$response.auth.client_token)) {
            throw 'OpenBao did not issue a reconciler service-principal token.'
        }
        [string]$response.auth.client_token
    } finally {
        $enrollment = $null
    }
}

function Revoke-ReconcilerBaoSession([string]$BaoAddress, [string]$Token) {
    if ([string]::IsNullOrWhiteSpace($Token)) { return }
    $null = Invoke-ReconcilerBao -BaoAddress $BaoAddress -Method POST -Path 'auth/token/revoke-self' -Token $Token -Body @{}
}

function Test-ReconcilerTargetDatabase {
    param(
        [Parameter(Mandatory)][string]$DatabaseHost,
        [Parameter(Mandatory)][int]$Port,
        [Parameter(Mandatory)][string]$Database,
        [Parameter(Mandatory)][string]$Role,
        [Parameter(Mandatory)][string]$Password,
        [string]$VerificationHost = '',
        [string]$PsqlPath = 'psql',
        [string]$RootCertificate = ''
    )
    $null = Assert-ReconcilerHostName $DatabaseHost 'database_host'
    $null = Assert-ReconcilerPort $Port
    $null = Assert-ReconcilerIdentifier $Database 'database'
    $null = Assert-ReconcilerIdentifier $Role 'role'
    $null = Assert-ReconcilerPassword $Password

    if ($null -ne $script:ReconcilerDatabaseVerifier) {
        $receipt = & $script:ReconcilerDatabaseVerifier @{
            database_host = $DatabaseHost
            port = $Port
            database = $Database
            role = $Role
            password = $Password
            verification_host = $VerificationHost
            psql = $PsqlPath
            root_certificate = $RootCertificate
        }
        return Assert-ReconcilerFingerprint ([string]$receipt)
    }

    $query = "SELECT current_user, current_database(), " +
        "pg_catalog.has_database_privilege(current_user, current_database(), 'CONNECT'), " +
        "pg_catalog.has_schema_privilege(current_user, 'public', 'USAGE'), " +
        "pg_catalog.has_function_privilege(current_user, 'public.laplace_fingerprint()', 'EXECUTE'), " +
        "public.laplace_fingerprint()"

    $line = ''
    if ($VerificationHost) {
        $null = Assert-ReconcilerHostName $VerificationHost 'verification_host'
        $remoteScript = @'
import json, os, subprocess, sys
p = json.load(sys.stdin)
env = dict(os.environ, PGPASSWORD=p["password"], PGSSLMODE="require", PGCONNECT_TIMEOUT="10")
if p.get("root_certificate"):
    if not os.path.isabs(p["root_certificate"]) or not os.path.isfile(p["root_certificate"]):
        raise SystemExit("Database verification requires an installed absolute root certificate path.")
    env["PGSSLMODE"] = "verify-full"
    env["PGSSLROOTCERT"] = p["root_certificate"]
result = subprocess.run(
    [p["psql"], "-X", "-w", "-h", p["database_host"], "-p", str(p["port"]),
     "-U", p["role"], "-d", p["database"], "-Atqc", p["query"]],
    env=env, text=True, capture_output=True, timeout=20
)
if result.returncode != 0:
    raise SystemExit("Target database verification failed: " + result.stderr.strip())
print(result.stdout.strip())
'@
        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remoteScript))
        $command = "python3 -c 'import base64;exec(base64.b64decode(`"$encoded`"))'"
        $payload = @{
            database_host = $DatabaseHost
            port = $Port
            database = $Database
            role = $Role
            password = $Password
            psql = $PsqlPath
            root_certificate = $RootCertificate
            query = $query
        }
        try {
            $line = (Invoke-Program ssh @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', $VerificationHost, $command) ($payload | ConvertTo-Json -Compress) -TimeoutSeconds 30).Trim()
        } finally {
            $payload = $null
        }
    } else {
        $info = [Diagnostics.ProcessStartInfo]::new($PsqlPath)
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardInput = $true
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        foreach ($arg in @('-X', '-w', '-h', $DatabaseHost, '-p', [string]$Port, '-U', $Role, '-d', $Database, '-Atqc', $query)) {
            $info.ArgumentList.Add($arg)
        }
        $info.Environment['PGPASSWORD'] = $Password
        $info.Environment['PGSSLMODE'] = if ($RootCertificate) { 'verify-full' } else { 'require' }
        $info.Environment['PGCONNECT_TIMEOUT'] = '10'
        if ($RootCertificate) {
            if (-not [IO.Path]::IsPathFullyQualified($RootCertificate) -or -not (Test-Path -LiteralPath $RootCertificate -PathType Leaf)) {
                throw 'Database verification requires an existing absolute root certificate path.'
            }
            $info.Environment['PGSSLROOTCERT'] = $RootCertificate
        }
        $process = [Diagnostics.Process]::Start($info)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(20000)) {
            $process.Kill($true)
            throw 'Target database verification timed out.'
        }
        if ($process.ExitCode -ne 0) {
            throw "Target database authentication or grant check failed: $($stderr.GetAwaiter().GetResult().Trim())"
        }
        $line = $stdout.GetAwaiter().GetResult().Trim()
    }

    $parts = $line -split '\|'
    if ($parts.Count -ne 6 -or
        $parts[0] -cne $Role -or
        $parts[1] -cne $Database -or
        $parts[2] -cne 't' -or
        $parts[3] -cne 't' -or
        $parts[4] -cne 't') {
        throw 'Target database role, CONNECT/USAGE/EXECUTE grants, or native receipt verification failed.'
    }
    Assert-ReconcilerFingerprint $parts[5]
}

function Build-ConsumerDatabaseSyncCommand {
    param(
        [Parameter(Mandatory)][string]$ClientHost,
        [Parameter(Mandatory)][hashtable]$ConsumerConfig,
        [Parameter(Mandatory)][string]$BaoAddress
    )
    $null = Assert-ReconcilerHostName $ClientHost 'client_host'
    $origin = Get-ReconcilerBaoAddress $BaoAddress
    foreach ($required in 'ssh_target', 'credentials', 'runtime_user', 'prefix', 'machine_file', 'host_lock', 'verification_base', 'database_sync') {
        if ([string]::IsNullOrWhiteSpace([string]$ConsumerConfig[$required])) {
            throw "Consumer sync declaration for $ClientHost is missing required field '$required'."
        }
    }
    $null = Assert-ReconcilerHostName ([string]$ConsumerConfig.ssh_target) 'consumer.ssh_target'
    if ([string]$ConsumerConfig.verification_base -notmatch '^(https://|http://127\.0\.0\.1:|http://localhost:)') {
        throw 'Consumer verification_base must be HTTPS or loopback HTTP.'
    }
    $argsList = [System.Collections.Generic.List[string]]::new()
    foreach ($token in @(
        'sudo', '-n', 'python3', [string]$ConsumerConfig.database_sync,
        '--host', $ClientHost,
        '--credentials', [string]$ConsumerConfig.credentials,
        '--user', [string]$ConsumerConfig.runtime_user,
        '--prefix', [string]$ConsumerConfig.prefix,
        '--machine-file', [string]$ConsumerConfig.machine_file,
        '--lock', [string]$ConsumerConfig.host_lock,
        '--bao-address', $origin,
        '--select',
        '--verification-base', [string]$ConsumerConfig.verification_base
    )) {
        $argsList.Add($token)
    }
    if ($ConsumerConfig.application_record) {
        $null = Assert-ReconcilerIdentifier ([string]$ConsumerConfig.application_record) 'application_record'
        $argsList.Add('--application-record')
        $argsList.Add([string]$ConsumerConfig.application_record)
    }
    if ($ConsumerConfig.root_certificate) {
        $argsList.Add('--root-certificate')
        $argsList.Add([string]$ConsumerConfig.root_certificate)
    }
    @{
        ssh_target = [string]$ConsumerConfig.ssh_target
        arguments = @($argsList)
        command = (@($argsList | ForEach-Object { Format-PosixSingleQuoted $_ }) -join ' ')
    }
}

function Invoke-SubstrateReconcilerEnroll {
    param(
        [Parameter(Mandatory)][hashtable]$Config,
        [Parameter(Mandatory)][string]$EnrollmentPath,
        [string[]]$OverrideHosts = @()
    )
    $hosts = if ($OverrideHosts.Count -gt 0) {
        @($OverrideHosts | ForEach-Object { Assert-ReconcilerHostName $_ 'allowed_hosts' } | Select-Object -Unique)
    } else {
        @($Config.allowed_hosts)
    }
    $address = Get-ReconcilerBaoAddress ([string]$Config.bao_address)
    $policyName = [string]$Config.policy_name
    $roleName = [string]$Config.role_name
    $tokenTtl = if ($Config.token_ttl) { [string]$Config.token_ttl } else { '5m' }
    $tokenMaxTtl = if ($Config.token_max_ttl) { [string]$Config.token_max_ttl } else { '10m' }
    $policy = New-SubstrateReconcilerPolicy -Hosts $hosts

    $fullEnrollmentPath = Get-ReconcilerEnrollmentPath $EnrollmentPath
    $alreadyEnrolled = Test-Path -LiteralPath $fullEnrollmentPath
    if ($alreadyEnrolled) {
        $null = Read-ReconcilerEnrollment -Path $fullEnrollmentPath -ExpectedAddress $address -ExpectedRole $roleName
    }

    $savedAddress = $env:BAO_ADDR
    try {
        $env:BAO_ADDR = $address
        $null = Invoke-Program bao @('policy', 'write', $policyName, '-') $policy
        $null = Invoke-Program bao @(
            'write', "auth/approle/role/$roleName",
            "token_policies=$policyName",
            'token_no_default_policy=true',
            "token_ttl=$tokenTtl",
            "token_max_ttl=$tokenMaxTtl",
            'bind_secret_id=true',
            'secret_id_ttl=0',
            'secret_id_num_uses=0'
        )
        $created = $false
        if (-not $alreadyEnrolled) {
            $roleId = (Invoke-Program bao @('read', '-format=json', "auth/approle/role/$roleName/role-id") | ConvertFrom-Json).data.role_id
            $issued = (Invoke-Program bao @('write', '-f', '-format=json', "auth/approle/role/$roleName/secret-id") | ConvertFrom-Json).data
            try {
                Write-ReconcilerEnrollment -Path $fullEnrollmentPath -Enrollment @{
                    version = 1
                    role = $roleName
                    address = $address
                    role_id = $roleId
                    secret_id = $issued.secret_id
                    secret_id_accessor = $issued.secret_id_accessor
                }
                $created = $true
            } catch {
                $null = Invoke-Program bao @(
                    'write', "auth/approle/role/$roleName/secret-id-accessor/destroy", '-'
                ) (@{ secret_id_accessor = $issued.secret_id_accessor } | ConvertTo-Json -Compress)
                throw
            } finally {
                $roleId = $null
                $issued = $null
            }
        }
        [ordered]@{
            phase = 'enroll'
            policy = $policyName
            role = $roleName
            bao_address = $address
            allowed_hosts = $hosts
            credentials_path = $fullEnrollmentPath
            enrollment_created = $created
            enrollment_preserved = $alreadyEnrolled
        }
    } finally {
        $env:BAO_ADDR = $savedAddress
    }
}

function Invoke-SubstrateReconcile {
    param(
        [Parameter(Mandatory)][hashtable]$Config,
        [Parameter(Mandatory)][string]$EnrollmentPath,
        [Parameter(Mandatory)][string]$ClientHost,
        [Parameter(Mandatory)][string]$DatabaseHost,
        [Parameter(Mandatory)][string]$Database,
        [string]$Role = '',
        [int]$Port = 0,
        [switch]$RotatePassword,
        [switch]$AllowCreate,
        [switch]$SyncConsumer,
        [switch]$DirectDatabaseVerify,
        [string]$VerificationHost = '',
        [string]$PsqlPath = 'psql',
        [string]$RootCertificate = ''
    )
    $targetClient = Assert-ReconcilerHostName $ClientHost 'client_host'
    if ($targetClient -notin @($Config.allowed_hosts)) {
        throw "Host '$targetClient' is not declared in allowed_hosts for $($Config.role_name)."
    }
    $targetDbHost = Assert-ReconcilerHostName $DatabaseHost 'database_host'
    $targetDb = Assert-ReconcilerIdentifier $Database 'database'
    if ($Role) { $null = Assert-ReconcilerIdentifier $Role 'role' }
    if ($Port -ne 0) { $null = Assert-ReconcilerPort $Port }

    $address = Get-ReconcilerBaoAddress ([string]$Config.bao_address)
    $roleName = [string]$Config.role_name
    $kvPath = "kv/data/hosts/$targetClient/substrate"

    $token = $null
    $tokenRevoked = $false
    $primaryFailed = $false
    $previousVersion = 0
    $newVersion = 0
    $cas = 0
    $kvUpdated = $false
    $passwordRotated = $false
    $nativeReceipt = ''
    $targetRole = ''
    $targetPort = 0
    $password = $null

    try {
        $token = New-ReconcilerBaoSession -BaoAddress $address -EnrollmentPath $EnrollmentPath -RoleName $roleName
        $existing = $null
        try {
            $existing = Invoke-ReconcilerBao -BaoAddress $address -Method GET -Path $kvPath -Token $token
        } catch {
            if ((Get-BaoErrorStatus $_) -eq 404 -and $AllowCreate) {
                $existing = $null
            } else {
                throw
            }
        }

        $existingData = $null
        if ($null -ne $existing -and $null -ne $existing.data -and $null -ne $existing.data.data) {
            $existingData = $existing.data.data
            $previousVersion = [int]$existing.data.metadata.version
            if ($previousVersion -lt 1) {
                throw "OpenBao returned an invalid KV-v2 version for $kvPath."
            }
            $cas = $previousVersion
            $targetRole = if ($Role) { $Role } else { Assert-ReconcilerIdentifier ([string]$existingData.role) 'role' }
            $targetPort = if ($Port -ne 0) { $Port } else { Assert-ReconcilerPort ([int]$existingData.port) }
            if ($RotatePassword) {
                $password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
                $passwordRotated = $true
            } else {
                $password = Assert-ReconcilerPassword ([string]$existingData.password)
            }
        } else {
            if (-not $AllowCreate) {
                throw "No existing substrate record found at $kvPath; pass -AllowCreate to initialize a new host record."
            }
            $cas = 0
            $targetRole = if ($Role) { $Role } else { 'laplace_runtime' }
            $targetPort = if ($Port -ne 0) { $Port } else { 5432 }
            $password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
            $passwordRotated = $true
        }

        $effectiveVerifyHost = if ($DirectDatabaseVerify) { '' } else { $VerificationHost }
        if (-not $DirectDatabaseVerify -and -not $effectiveVerifyHost -and $Config.consumers -and $Config.consumers.ContainsKey($targetClient) -and $Config.consumers[$targetClient].ssh_target) {
            $effectiveVerifyHost = [string]$Config.consumers[$targetClient].ssh_target
        }

        # Verify PostgreSQL authentication, grants, and native receipt BEFORE mutating OpenBao.
        $nativeReceipt = Test-ReconcilerTargetDatabase `
            -DatabaseHost $targetDbHost `
            -Port $targetPort `
            -Database $targetDb `
            -Role $targetRole `
            -Password $password `
            -VerificationHost $effectiveVerifyHost `
            -PsqlPath $PsqlPath `
            -RootCertificate $RootCertificate

        $unchanged = ($null -ne $existingData -and
            (-not $passwordRotated) -and
            ([string]$existingData.database_host -ceq $targetDbHost) -and
            ([string]$existingData.database -ceq $targetDb) -and
            ([string]$existingData.role -ceq $targetRole) -and
            ([int]$existingData.port -eq $targetPort))

        if ($unchanged) {
            $newVersion = $previousVersion
        } else {
            $writeBody = @{
                options = @{ cas = [int]$cas }
                data = @{
                    database_host = $targetDbHost
                    database = $targetDb
                    role = $targetRole
                    port = [int]$targetPort
                    password = $password
                }
            }
            try {
                $written = Invoke-ReconcilerBao -BaoAddress $address -Method POST -Path $kvPath -Token $token -Body $writeBody
            } catch {
                if ((Get-BaoErrorStatus $_) -eq 400) {
                    throw "KV-v2 optimistic concurrency conflict (cas=$cas) while updating $kvPath; retry after inspecting the current version."
                }
                throw
            } finally {
                $writeBody = $null
            }
            $newVersion = [int]$written.data.version
            if ($newVersion -ne ($previousVersion + 1)) {
                throw "Unexpected KV-v2 version after update of $kvPath (expected $($previousVersion + 1), got $newVersion)."
            }
            $kvUpdated = $true
        }

        # Revoke the short-lived reconciler token before triggering consumer sync.
        Revoke-ReconcilerBaoSession -BaoAddress $address -Token $token
        $tokenRevoked = $true
    } catch {
        $primaryFailed = $true
        throw
    } finally {
        $password = $null
        if ($token -and -not $tokenRevoked) {
            try {
                Revoke-ReconcilerBaoSession -BaoAddress $address -Token $token
                $tokenRevoked = $true
            } catch {
                if (-not $primaryFailed) { throw }
            }
        }
        $token = $null
    }

    $consumerSynced = $false
    if ($SyncConsumer) {
        if (-not $Config.consumers -or -not $Config.consumers.ContainsKey($targetClient)) {
            throw "No consumer sync declaration found for '$targetClient' in reconciler configuration."
        }
        $syncSpec = Build-ConsumerDatabaseSyncCommand -ClientHost $targetClient -ConsumerConfig $Config.consumers[$targetClient] -BaoAddress $address
        if ($null -ne $script:ReconcilerConsumerSyncer) {
            $null = & $script:ReconcilerConsumerSyncer $syncSpec
        } else {
            $null = Invoke-Program ssh @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', $syncSpec.ssh_target, $syncSpec.command) '' -TimeoutSeconds 120
        }
        $consumerSynced = $true
    }

    [ordered]@{
        phase = 'reconcile'
        client_host = $targetClient
        previous_version = $previousVersion
        new_version = $newVersion
        cas = $cas
        database_host = $targetDbHost
        database = $targetDb
        role = $targetRole
        port = $targetPort
        password_rotated = $passwordRotated
        target_verified = $true
        native_receipt = $nativeReceipt
        kv_updated = $kvUpdated
        consumer_synced = $consumerSynced
        token_revoked = $tokenRevoked
    }
}

function Invoke-SubstrateReconcilerVerify {
    param(
        [Parameter(Mandatory)][hashtable]$Config,
        [Parameter(Mandatory)][string]$EnrollmentPath,
        [string]$ClientHost = ''
    )
    $targetClient = if ($ClientHost) {
        Assert-ReconcilerHostName $ClientHost 'client_host'
    } else {
        [string]$Config.allowed_hosts[0]
    }
    if ($targetClient -notin @($Config.allowed_hosts)) {
        throw "Host '$targetClient' is not declared in allowed_hosts for $($Config.role_name)."
    }

    $address = Get-ReconcilerBaoAddress ([string]$Config.bao_address)
    $roleName = [string]$Config.role_name
    $policyName = [string]$Config.policy_name
    $allowedDataPath = "kv/data/hosts/$targetClient/substrate"
    $allowedMetadataPath = "kv/metadata/hosts/$targetClient/substrate"
    $forbiddenProbes = @(
        @{ method = 'GET'; path = 'kv/data/shared/laplace-auth'; body = $null },
        @{ method = 'GET'; path = "kv/data/hosts/$targetClient/appdb"; body = $null },
        @{ method = 'GET'; path = "kv/data/hosts/$targetClient/laplace-api"; body = $null },
        @{ method = 'GET'; path = "kv/data/hosts/$targetClient/application-runtime"; body = $null },
        @{ method = 'GET'; path = "sys/policies/acl/$policyName"; body = $null },
        @{ method = 'POST'; path = 'sys/capabilities-self'; body = @{ paths = @($allowedDataPath) } },
        @{ method = 'GET'; path = "auth/approle/role/$roleName"; body = $null },
        @{ method = 'GET'; path = 'kv/data/hosts/undeclared-host-probe/substrate'; body = $null }
    )

    $receipt = [ordered]@{
        phase = 'verify'
        client_host = $targetClient
        role = $roleName
        bao_address = $address
        checked_utc = [DateTime]::UtcNow.ToString('o')
        checks = [ordered]@{}
        passed = $false
    }

    $savedBaoToken = $env:BAO_TOKEN
    $token = $null
    $tokenRevoked = $false
    try {
        Assert-ReconcilerEnrollmentFilePrivate (Get-ReconcilerEnrollmentPath $EnrollmentPath)
        $receipt.checks['enrollment-private-storage'] = 'passed'

        # Verify strictly via AppRole login, independent of any operator BAO_TOKEN.
        $env:BAO_TOKEN = 'intentionally-invalid-operator-token'
        $token = New-ReconcilerBaoSession -BaoAddress $address -EnrollmentPath $EnrollmentPath -RoleName $roleName

        $lookup = (Invoke-ReconcilerBao -BaoAddress $address -Method GET -Path 'auth/token/lookup-self' -Token $token).data
        $policies = @($lookup.policies)
        if ([int]$lookup.ttl -gt 600 -or $policies.Count -ne 1 -or $policies[0] -cne $policyName) {
            throw "Unexpected reconciler token lifetime or policies (ttl=$($lookup.ttl), policies=$($policies -join ','))."
        }
        $receipt.checks['token-scoped-policy-and-ttl'] = 'passed'

        $dataRead = Invoke-ReconcilerBao -BaoAddress $address -Method GET -Path $allowedDataPath -Token $token
        $currentVersion = [int]$dataRead.data.metadata.version
        if ($currentVersion -lt 1 -or -not $dataRead.data.data.database_host -or -not $dataRead.data.data.database) {
            throw "Allowed substrate secret read did not return an initialized KV-v2 record at $allowedDataPath."
        }
        $metaRead = Invoke-ReconcilerBao -BaoAddress $address -Method GET -Path $allowedMetadataPath -Token $token
        if ([int]$metaRead.data.current_version -lt 1) {
            throw "Allowed substrate metadata read failed at $allowedMetadataPath."
        }
        $receipt.checks['allowed-substrate-read-and-metadata'] = 'passed'

        # Zero-mutation write-capability probe: with currentVersion >= 1, CAS=0 passes ACL
        # (update capability) and is rejected by KV-v2 CAS with HTTP 400 (never 403, never 200).
        $casProbeStatus = 0
        try {
            $null = Invoke-ReconcilerBao -BaoAddress $address -Method POST -Path $allowedDataPath -Token $token -Body @{
                options = @{ cas = 0 }
                data = @{}
            }
            throw "Unexpected HTTP 200 on cas=0 write probe against version $currentVersion."
        } catch {
            $casProbeStatus = Get-BaoErrorStatus $_
            if ($casProbeStatus -ne 400) {
                throw "Expected HTTP 400 (ACL update permitted, CAS rejected) on $allowedDataPath; received HTTP $casProbeStatus."
            }
        }
        $receipt.checks['allowed-substrate-update-capability-zero-mutation'] = 'passed'

        foreach ($probe in $forbiddenProbes) {
            $blocked = $false
            try {
                $null = Invoke-ReconcilerBao -BaoAddress $address -Method $probe.method -Path $probe.path -Token $token -Body $probe.body
            } catch {
                $status = Get-BaoErrorStatus $_
                if ($status -ne 403) {
                    throw "Expected HTTP 403 on forbidden path $($probe.method) $($probe.path); received HTTP $status."
                }
                $blocked = $true
            }
            if (-not $blocked) {
                throw "Forbidden path was unexpectedly accessible: $($probe.method) $($probe.path)"
            }
        }
        $receipt.checks['forbidden-paths-http-403'] = 'passed'

        Revoke-ReconcilerBaoSession -BaoAddress $address -Token $token
        $tokenRevoked = $true

        foreach ($postRevokePath in @($allowedDataPath, 'auth/token/lookup-self')) {
            $blocked = $false
            try {
                $null = Invoke-ReconcilerBao -BaoAddress $address -Method GET -Path $postRevokePath -Token $token
            } catch {
                $status = Get-BaoErrorStatus $_
                if ($status -ne 403) {
                    throw "Expected HTTP 403 after revoke-self on $postRevokePath; received HTTP $status."
                }
                $blocked = $true
            }
            if (-not $blocked) {
                throw "Revoked reconciler token was still accepted on $postRevokePath."
            }
        }
        $receipt.checks['revoked-token-http-403'] = 'passed'
        $receipt.passed = $true
        $receipt
    } finally {
        if ($token -and -not $tokenRevoked) {
            try { Revoke-ReconcilerBaoSession -BaoAddress $address -Token $token } catch { }
        }
        $token = $null
        $env:BAO_TOKEN = $savedBaoToken
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }

$config = Read-ReconcilerConfiguration -Path $ConfigurationPath
$resolvedCredentials = Get-ReconcilerEnrollmentPath $CredentialsPath

$result = switch ($Phase) {
    'enroll' {
        Invoke-SubstrateReconcilerEnroll -Config $config -EnrollmentPath $resolvedCredentials -OverrideHosts $AllowedHosts
    }
    'reconcile' {
        if (-not $ClientHost -or -not $DatabaseHost -or -not $Database) {
            throw 'Reconcile phase requires -ClientHost, -DatabaseHost, and -Database.'
        }
        Invoke-SubstrateReconcile `
            -Config $config `
            -EnrollmentPath $resolvedCredentials `
            -ClientHost $ClientHost `
            -DatabaseHost $DatabaseHost `
            -Database $Database `
            -Role $Role `
            -Port $Port `
            -RotatePassword:$RotatePassword `
            -AllowCreate:$AllowCreate `
            -SyncConsumer:$SyncConsumer `
            -DirectDatabaseVerify:$DirectDatabaseVerify `
            -VerificationHost $VerificationHost `
            -PsqlPath $PsqlPath `
            -RootCertificate $RootCertificate
    }
    'verify' {
        Invoke-SubstrateReconcilerVerify -Config $config -EnrollmentPath $resolvedCredentials -ClientHost $ClientHost
    }
}

$result | ConvertTo-Json -Depth 6
