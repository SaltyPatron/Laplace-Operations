#Requires -Version 7
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../secrets/substrate-reconciler.ps1"

function Assert($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Refused([scriptblock]$Action, [string]$Pattern) {
    try {
        $null = & $Action
    } catch {
        if ($_.Exception.Message -notmatch $Pattern) {
            throw "Unexpected error message '$($_.Exception.Message)'; expected pattern '$Pattern'."
        }
        return
    }
    throw "Unsafe operation was unexpectedly accepted (expected error matching '$Pattern')."
}

function New-MockBaoError([string]$Method, [string]$Path, [int]$Status) {
    $ex = [System.InvalidOperationException]::new("OpenBao $Method $Path failed (HTTP $Status).")
    $ex.Data['HttpStatusCode'] = $Status
    $ex
}

$work = Join-Path ([IO.Path]::GetTempPath()) ('laplace-substrate-reconciler-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path $work -Force)
$savedCredEnv = $env:LAPLACE_SUBSTRATE_RECONCILER_CREDENTIALS
$savedTransport = $script:ReconcilerBaoTransport
$savedDbVerifier = $script:ReconcilerDatabaseVerifier
$savedSyncer = $script:ReconcilerConsumerSyncer
$savedPrivateFileChecker = $script:ReconcilerPrivateFileChecker

try {
    # 1. Declarative manifest validation
    $manifestPath = Join-Path $PSScriptRoot '../secrets/substrate-reconciler.json'
    $manifest = Read-ReconcilerConfiguration -Path $manifestPath
    Assert ($manifest.bao_address -ceq 'https://openbao.hartonomous.com') 'Manifest bao_address mismatch.'
    Assert ($manifest.policy_name -ceq 'laplace-substrate-reconciler') 'Manifest policy_name mismatch.'
    Assert ($manifest.role_name -ceq 'laplace-substrate-reconciler') 'Manifest role_name mismatch.'
    Assert ($manifest.token_ttl -ceq '5m' -and $manifest.token_max_ttl -ceq '10m') 'Manifest token TTL bounds mismatch.'
    Assert ('hart-prod' -in @($manifest.allowed_hosts)) 'Manifest must declare hart-prod in allowed_hosts.'

    # 2. Policy least-privilege validation (positive + negative)
    $policy = New-SubstrateReconcilerPolicy -Hosts $manifest.allowed_hosts
    Assert ($policy -is [string]) 'New-SubstrateReconcilerPolicy must return a single HCL string.'
    Assert (-not $policy.Contains('*') -and -not $policy.Contains('+')) 'Generated policy must not contain wildcards.'
    Assert (-not ($policy -match 'kv/(data|metadata)/shared/')) 'Generated policy must never grant shared secret access.'
    Assert (-not ($policy -match '\bsys/')) 'Generated policy must never grant sys/* access.'
    Assert (-not ($policy -match 'auth/approle/')) 'Generated policy must never grant auth/approle/* access.'
    Assert (-not ($policy -match '/(appdb|laplace-api|application-runtime)"')) 'Generated policy must never grant non-substrate host secrets.'
    Assert (-not ($policy -match '"(delete|sudo|list)"')) 'Generated policy must never grant delete, sudo, or list.'
    Assert (Test-SubstrateReconcilerPolicyLeastPrivilege -PolicyHcl $policy -Hosts $manifest.allowed_hosts) 'Generated policy failed least-privilege self-check.'

    $forbiddenPolices = @(
        @{ name = 'shared-wildcard'; hcl = $policy + "`npath `"kv/data/shared/*`" { capabilities = [`"read`"] }`n"; pat = 'wildcards|forbidden' },
        @{ name = 'sys-wildcard'; hcl = $policy + "`npath `"sys/*`" { capabilities = [`"read`"] }`n"; pat = 'wildcards|forbidden' },
        @{ name = 'sys-capabilities'; hcl = $policy + "`npath `"sys/capabilities-self`" { capabilities = [`"update`"] }`n"; pat = 'forbidden' },
        @{ name = 'auth-wildcard'; hcl = $policy + "`npath `"auth/*`" { capabilities = [`"read`"] }`n"; pat = 'wildcards|forbidden' },
        @{ name = 'host-appdb'; hcl = $policy + "`npath `"kv/data/hosts/hart-prod/appdb`" { capabilities = [`"read`"] }`n"; pat = 'forbidden' },
        @{ name = 'host-laplace-api'; hcl = $policy + "`npath `"kv/data/hosts/hart-prod/laplace-api`" { capabilities = [`"read`"] }`n"; pat = 'forbidden' },
        @{ name = 'host-app-runtime'; hcl = $policy + "`npath `"kv/data/hosts/hart-prod/application-runtime`" { capabilities = [`"read`"] }`n"; pat = 'forbidden' },
        @{ name = 'undeclared-host'; hcl = $policy + "`npath `"kv/data/hosts/evil-host/substrate`" { capabilities = [`"read`"] }`n"; pat = 'undeclared' },
        @{ name = 'delete-capability'; hcl = $policy.Replace('"update"]', '"update", "delete"]'); pat = 'least-privilege' }
    )
    foreach ($bad in $forbiddenPolices) {
        Refused { Test-SubstrateReconcilerPolicyLeastPrivilege -PolicyHcl $bad.hcl -Hosts $manifest.allowed_hosts } $bad.pat
    }

    # 3. Enrollment private storage, DPAPI/ACL, overwrite refusal, path boundaries
    $credPath = Join-Path $work 'reconciler-creds.json'
    $testAddress = 'https://openbao.fixture.invalid'
    $enrollment = @{
        version = 1
        role = 'laplace-substrate-reconciler'
        address = $testAddress
        role_id = [Guid]::NewGuid().ToString()
        secret_id = [Guid]::NewGuid().ToString()
        secret_id_accessor = [Guid]::NewGuid().ToString()
    }
    Write-ReconcilerEnrollment -Path $credPath -Enrollment $enrollment
    $loaded = Read-ReconcilerEnrollment -Path $credPath -ExpectedAddress $testAddress
    Assert ($loaded.role_id -ceq $enrollment.role_id -and $loaded.secret_id -ceq $enrollment.secret_id) 'Enrollment round-trip mismatch.'
    if ($IsWindows) {
        $rawText = Get-Content -LiteralPath $credPath -Raw
        Assert (-not $rawText.Contains($enrollment.secret_id)) 'Windows enrollment stored secret_id in plaintext.'
        Assert (-not $rawText.Contains($enrollment.role_id)) 'Windows enrollment stored role_id in plaintext.'
        # Validate Windows ACL policy logic directly (protected + owner/SYSTEM only; reject inheritance or extra principals).
        $goodAcl = [Security.AccessControl.FileSecurity]::new()
        $goodAcl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User, [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
            $goodAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow'))
        }
        Assert-ReconcilerWindowsAcl -Acl $goodAcl

        $inheritingAcl = [Security.AccessControl.FileSecurity]::new()
        $inheritingAcl.SetAccessRuleProtection($false, $false)
        $inheritingAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.WindowsIdentity]::GetCurrent().User, 'FullControl', 'Allow'))
        Refused { Assert-ReconcilerWindowsAcl -Acl $inheritingAcl } 'inherits permissions'

        $broadAcl = [Security.AccessControl.FileSecurity]::new()
        $broadAcl.SetAccessRuleProtection($true, $false)
        $broadAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.WindowsIdentity]::GetCurrent().User, 'FullControl', 'Allow'))
        $broadAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new('S-1-1-0'), 'Read', 'Allow'))
        Refused { Assert-ReconcilerWindowsAcl -Acl $broadAcl } 'unrelated principal'
    } else {
        $mode = [int][IO.File]::GetUnixFileMode($credPath)
        Assert (($mode -band 0x3F) -eq 0) 'Unix enrollment file must be mode 0600.'
    }
    $beforeHash = (Get-FileHash -LiteralPath $credPath).Hash
    Refused { Write-ReconcilerEnrollment -Path $credPath -Enrollment $enrollment } 'already exists'
    Assert ((Get-FileHash -LiteralPath $credPath).Hash -eq $beforeHash) 'Refused overwrite modified existing enrollment.'
    Refused { Read-ReconcilerEnrollment -Path $credPath -ExpectedAddress 'https://other.invalid' } 'does not match'
    Refused { Read-ReconcilerEnrollment -Path $credPath -ExpectedAddress $testAddress -ExpectedRole 'other-role' } 'does not match'
    Refused { Get-ReconcilerEnrollmentPath 'relative/creds.json' } 'must be absolute'
    Refused { Get-ReconcilerEnrollmentPath (Join-Path $PSScriptRoot '../secrets/leak.json') } 'inside the repository'

    $corruptPath = Join-Path $work 'corrupt.json'
    Write-ReconcilerEnrollment -Path $corruptPath -Enrollment $enrollment
    Set-Content -LiteralPath $corruptPath -Value 'not-valid-ciphertext-or-json'
    Refused { Read-ReconcilerEnrollment -Path $corruptPath -ExpectedAddress $testAddress } 'Cannot (decrypt|parse)'

    # 4. Strict parameter validation
    Refused { Get-ReconcilerBaoAddress 'http://openbao.hartonomous.com' } 'HTTPS origin'
    Refused { Get-ReconcilerBaoAddress 'https://openbao.hartonomous.com/v1' } 'HTTPS origin'
    Refused { Get-ReconcilerBaoAddress 'https://user@openbao.hartonomous.com' } 'HTTPS origin'
    Refused { Get-ReconcilerBaoAddress 'https://openbao.hartonomous.com/?x=1' } 'HTTPS origin'
    foreach ($badHost in @('', '../etc', 'hart*', 'hart+', 'hart/prod', 'hart prod')) {
        Refused { Assert-ReconcilerHostName $badHost } 'Invalid host'
    }
    foreach ($badId in @('', 'Laplace', '1bad', 'a;drop', 'a b')) {
        Refused { Assert-ReconcilerIdentifier $badId 'database' } 'Invalid database'
    }
    Refused { Assert-ReconcilerPort 0 } 'between 1 and 65535'
    Refused { Assert-ReconcilerPort 65536 } 'between 1 and 65535'
    Refused { Assert-ReconcilerFingerprint ('0' * 64) } 'invalid Tier-0 fingerprint'
    Refused { Assert-ReconcilerFingerprint 'not-hex' } 'invalid Tier-0 fingerprint'

    # 5. Mock OpenBao + DB verifier for reconcile and negative RBAC verify
    $initialPassword = ('a1b2c3d4' * 8)
    $validFingerprint = ('f0e1d2c3' * 8)
    $testConfig = @{
        bao_address = $testAddress
        policy_name = 'laplace-substrate-reconciler'
        role_name = 'laplace-substrate-reconciler'
        token_ttl = '5m'
        token_max_ttl = '10m'
        allowed_hosts = @('hart-prod', 'hart-server')
        consumers = @{
            'hart-prod' = @{
                ssh_target = 'hart-prod'
                credentials = '/etc/laplace/runtime-approle.json'
                runtime_user = 'laplace-api'
                prefix = '/opt/laplace'
                machine_file = '/etc/laplace/machine.env'
                host_lock = '/run/lock/laplace/host-resource.lock'
                application_record = 'application-runtime'
                verification_base = 'https://api.hartonomous.com'
                database_sync = '/usr/local/libexec/laplace-database-sync.py'
            }
        }
    }

    $state = @{
        kvVersion = 3
        kvData = @{
            database_host = 'hart-server'
            database = 'laplace-mono'
            role = 'laplace_runtime'
            port = 5432
            password = $initialPassword
        }
        tokenSeq = 0
        activeTokens = @{}
        revokedTokens = @{}
        events = [System.Collections.Generic.List[string]]::new()
        simulateCasConflict = $false
        leakForbiddenPath = ''
        injectDefaultPolicy = $false
        ignoreRevocation = $false
    }

    $script:ReconcilerBaoTransport = {
        param($origin, $method, $path, $token, $body)
        $state.events.Add("bao:$method`:$path")
        if ($method -eq 'POST' -and $path -eq 'auth/approle/login') {
            if ($body.role_id -cne $enrollment.role_id -or $body.secret_id -cne $enrollment.secret_id) {
                throw (New-MockBaoError $method $path 400)
            }
            $state.tokenSeq++
            $tok = "hvs.fixture-reconciler-$($state.tokenSeq)"
            $state.activeTokens[$tok] = $true
            return [pscustomobject]@{ auth = [pscustomobject]@{ client_token = $tok } }
        }
        if (-not $token -or (-not $state.activeTokens.ContainsKey($token) -and -not $state.ignoreRevocation)) {
            throw (New-MockBaoError $method $path 403)
        }
        if ($method -eq 'POST' -and $path -eq 'auth/token/revoke-self') {
            $state.activeTokens.Remove($token) | Out-Null
            $state.revokedTokens[$token] = $true
            return $null
        }
        if ($method -eq 'GET' -and $path -eq 'auth/token/lookup-self') {
            $policies = if ($state.injectDefaultPolicy) { @('default', 'laplace-substrate-reconciler') } else { @('laplace-substrate-reconciler') }
            return [pscustomobject]@{ data = [pscustomobject]@{ policies = $policies; ttl = 300 } }
        }
        if ($state.leakForbiddenPath -and $path -ceq $state.leakForbiddenPath) {
            return [pscustomobject]@{ data = [pscustomobject]@{ data = [pscustomobject]@{ leaked = 'yes' } } }
        }
        if ($path -ceq 'kv/data/hosts/hart-prod/substrate') {
            if ($method -eq 'GET') {
                return [pscustomobject]@{
                    data = [pscustomobject]@{
                        data = [pscustomobject]$state.kvData
                        metadata = [pscustomobject]@{ version = $state.kvVersion }
                    }
                }
            }
            if ($method -eq 'POST') {
                if ($null -eq $body.options -or $null -eq $body.options.cas) {
                    throw (New-MockBaoError $method $path 400)
                }
                if ($state.simulateCasConflict -or [int]$body.options.cas -ne $state.kvVersion) {
                    throw (New-MockBaoError $method $path 400)
                }
                $state.kvVersion++
                $state.kvData = @{
                    database_host = [string]$body.data.database_host
                    database = [string]$body.data.database
                    role = [string]$body.data.role
                    port = [int]$body.data.port
                    password = [string]$body.data.password
                }
                return [pscustomobject]@{ data = [pscustomobject]@{ version = $state.kvVersion } }
            }
        }
        if ($method -eq 'GET' -and $path -ceq 'kv/metadata/hosts/hart-prod/substrate') {
            return [pscustomobject]@{ data = [pscustomobject]@{ current_version = $state.kvVersion } }
        }
        # Default deny -> HTTP 403
        throw (New-MockBaoError $method $path 403)
    }

    $dbVerifyCalls = [System.Collections.Generic.List[hashtable]]::new()
    $failDbVerify = $false
    $script:ReconcilerDatabaseVerifier = {
        param($probe)
        $state.events.Add("db:$($probe.database_host):$($probe.database):$($probe.role)")
        $dbVerifyCalls.Add($probe)
        if ($failDbVerify) { throw 'Simulated PostgreSQL grant/fingerprint failure.' }
        return $validFingerprint
    }

    $syncCalls = [System.Collections.Generic.List[hashtable]]::new()
    $script:ReconcilerConsumerSyncer = {
        param($spec)
        Assert ($state.activeTokens.Count -eq 0) 'Reconciler token must already be revoked before consumer sync executes.'
        $state.events.Add("sync:$($spec.ssh_target)")
        $syncCalls.Add($spec)
        return '{"selection_updated":true}'
    }

    # 5a. Undeclared client host is refused before touching OpenBao
    Refused {
        Invoke-SubstrateReconcile -Config $testConfig -EnrollmentPath $credPath -ClientHost 'undeclared-host' -DatabaseHost 'hart-server' -Database 'laplace'
    } 'not declared in allowed_hosts'
    Assert ($state.events.Count -eq 0) 'Undeclared host should fail before contacting OpenBao.'

    # 5b. Happy path target switch (laplace-mono -> laplace), preserves password, DB check before KV write, CAS=3, revokes token, triggers consumer sync
    $receipt = Invoke-SubstrateReconcile -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' -DatabaseHost 'hart-server' -Database 'laplace' -SyncConsumer
    Assert ($receipt.previous_version -eq 3 -and $receipt.new_version -eq 4 -and $receipt.cas -eq 3) 'Reconcile CAS/version transition mismatch.'
    Assert ($receipt.kv_updated -and -not $receipt.password_rotated -and $receipt.target_verified -and $receipt.consumer_synced -and $receipt.token_revoked) 'Reconcile flags mismatch.'
    Assert ($state.kvData.database -ceq 'laplace' -and $state.kvData.password -ceq $initialPassword) 'Reconcile must update database and preserve existing strong password.'
    Assert ($state.activeTokens.Count -eq 0 -and $state.revokedTokens.Count -eq 1) 'Reconciler token was not revoked.'
    $dbIdx = $state.events.IndexOf('db:hart-server:laplace:laplace_runtime')
    $writeIdx = $state.events.IndexOf('bao:POST:kv/data/hosts/hart-prod/substrate')
    $revokeIdx = $state.events.IndexOf('bao:POST:auth/token/revoke-self')
    $syncIdx = $state.events.IndexOf('sync:hart-prod')
    Assert ($dbIdx -ge 0 -and $writeIdx -gt $dbIdx) 'Database verification must run BEFORE KV write.'
    Assert ($revokeIdx -gt $writeIdx -and $syncIdx -gt $revokeIdx) 'Token must be revoked after KV write and before consumer sync.'
    Assert ($syncCalls.Count -eq 1 -and ('--select' -in $syncCalls[0].arguments) -and ('--application-record' -in $syncCalls[0].arguments)) 'Consumer sync command missing --select or --application-record.'
    $receiptJson = $receipt | ConvertTo-Json -Depth 6
    Assert (-not $receiptJson.Contains($initialPassword) -and -not $receiptJson.Contains($enrollment.secret_id)) 'Reconcile receipt leaked secret material.'

    # 5c. Idempotent re-run skips redundant KV write, still verifies DB and revokes token
    $state.events.Clear()
    $idem = Invoke-SubstrateReconcile -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' -DatabaseHost 'hart-server' -Database 'laplace'
    Assert (-not $idem.kv_updated -and $idem.previous_version -eq 4 -and $idem.new_version -eq 4 -and $idem.token_revoked) 'Idempotent reconcile should not bump KV version.'
    Assert (-not ($state.events -contains 'bao:POST:kv/data/hosts/hart-prod/substrate')) 'Idempotent reconcile unexpectedly issued a KV write.'
    Assert ($state.activeTokens.Count -eq 0) 'Token leaked after idempotent reconcile.'

    # 5d. Explicit -RotatePassword rotates to new 64-hex password with CAS=4
    $rot = Invoke-SubstrateReconcile -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' -DatabaseHost 'hart-server' -Database 'laplace' -RotatePassword
    Assert ($rot.password_rotated -and $rot.kv_updated -and $rot.cas -eq 4 -and $rot.new_version -eq 5) 'Password rotation CAS/version mismatch.'
    Assert ($state.kvData.password -cne $initialPassword -and $state.kvData.password -match '^[0-9a-f]{64}$') 'Rotated password must be a new 64-hex secret.'
    Assert ($dbVerifyCalls[-1].password -ceq $state.kvData.password) 'DB verification must test the new rotated password before committing.'
    Assert ($state.activeTokens.Count -eq 0) 'Token leaked after password rotation.'

    # 5e. DB verification failure aborts BEFORE KV write and STILL revokes token
    $state.events.Clear()
    $failDbVerify = $true
    Refused {
        Invoke-SubstrateReconcile -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' -DatabaseHost 'hart-server' -Database 'laplace_next'
    } 'Simulated PostgreSQL'
    $failDbVerify = $false
    Assert ($state.kvVersion -eq 5 -and $state.kvData.database -ceq 'laplace') 'Failed DB check mutated KV state.'
    Assert (-not ($state.events -contains 'bao:POST:kv/data/hosts/hart-prod/substrate')) 'KV write was attempted after DB check failure.'
    Assert ($state.events -contains 'bao:POST:auth/token/revoke-self' -and $state.activeTokens.Count -eq 0) 'Token was NOT revoked in finally after DB failure.'

    # 5f. CAS conflict (HTTP 400) fails loud and STILL revokes token
    $state.events.Clear()
    $state.simulateCasConflict = $true
    Refused {
        Invoke-SubstrateReconcile -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' -DatabaseHost 'hart-server' -Database 'laplace_v2'
    } 'optimistic concurrency conflict \(cas=5\)'
    $state.simulateCasConflict = $false
    Assert ($state.kvVersion -eq 5 -and $state.kvData.database -ceq 'laplace') 'CAS conflict mutated KV state.'
    Assert ($state.events -contains 'bao:POST:auth/token/revoke-self' -and $state.activeTokens.Count -eq 0) 'Token was NOT revoked in finally after CAS conflict.'

    # 6. Negative RBAC verification (positive + failure detection)
    $script:ReconcilerPrivateFileChecker = { param($p) Assert (Test-Path -LiteralPath $p -PathType Leaf) 'Missing credential file.' }
    $verify = Invoke-SubstrateReconcilerVerify -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod'
    Assert ($verify.passed -eq $true) 'Negative RBAC verification failed against least-privilege mock.'
    Assert ($verify.checks['forbidden-paths-http-403'] -eq 'passed') 'Forbidden path 403 check did not pass.'
    Assert ($verify.checks['revoked-token-http-403'] -eq 'passed') 'Post-revocation 403 check did not pass.'
    Assert ($state.activeTokens.Count -eq 0) 'Verify left an active token behind.'

    # Verify catches overly broad policy (shared secret readable)
    $state.leakForbiddenPath = 'kv/data/shared/laplace-auth'
    Refused { Invoke-SubstrateReconcilerVerify -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' } 'unexpectedly accessible.*shared/laplace-auth'
    $state.leakForbiddenPath = ''
    Assert ($state.activeTokens.Count -eq 0) 'Verify leaked token after catching forbidden-path regression.'

    # Verify catches default policy attached to AppRole token
    $state.injectDefaultPolicy = $true
    Refused { Invoke-SubstrateReconcilerVerify -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' } 'Unexpected reconciler token lifetime or policies'
    $state.injectDefaultPolicy = $false
    Assert ($state.activeTokens.Count -eq 0) 'Verify leaked token after catching default-policy regression.'

    # Verify catches unrevoked token still accepted after revoke-self
    $state.ignoreRevocation = $true
    Refused { Invoke-SubstrateReconcilerVerify -Config $testConfig -EnrollmentPath $credPath -ClientHost 'hart-prod' } 'Revoked reconciler token was still accepted'
    $state.ignoreRevocation = $false

    # 7. Static checks on enroll AppRole hardening & provision-database.ps1 safety
    $reconcilerSource = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../secrets/substrate-reconciler.ps1') -Raw
    Assert ($reconcilerSource.Contains('token_no_default_policy=true')) 'Enroll must set token_no_default_policy=true.'
    Assert ($reconcilerSource.Contains('bind_secret_id=true')) 'Enroll must set bind_secret_id=true.'
    Assert ($reconcilerSource.Contains('auth/token/revoke-self')) 'Reconciler must revoke tokens via auth/token/revoke-self.'

    $provisionSource = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../secrets/provision-database.ps1') -Raw
    Assert ($provisionSource.Contains('Existing substrate credential names a different selection; refusing implicit replacement.')) 'provision-database.ps1 lost default implicit-replacement refusal.'
    Assert ($provisionSource.Contains('substrate-reconciler.ps1')) 'provision-database.ps1 refusal should point operators to substrate-reconciler.ps1.'
    Assert ($provisionSource.Contains('[switch]$AllowTargetChange')) 'provision-database.ps1 should expose explicit -AllowTargetChange.'
    Assert ($provisionSource.Contains('-cas=$version')) 'provision-database.ps1 target change must use KV-v2 CAS.'

    Write-Host 'PASS substrate reconciler RBAC least-privilege policy, private enrollment, parameter validation, DB-before-KV CAS reconciliation, token revocation, negative RBAC 403 probes, and provision-database.ps1 safety.'
} finally {
    $env:LAPLACE_SUBSTRATE_RECONCILER_CREDENTIALS = $savedCredEnv
    $script:ReconcilerBaoTransport = $savedTransport
    $script:ReconcilerDatabaseVerifier = $savedDbVerifier
    $script:ReconcilerConsumerSyncer = $savedSyncer
    $script:ReconcilerPrivateFileChecker = $savedPrivateFileChecker
    if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($work)) -ne [IO.Path]::GetTempPath().TrimEnd('\', '/')) {
        throw 'Invalid reconciler test fixture cleanup root.'
    }
    if (Test-Path -LiteralPath $work) {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}
