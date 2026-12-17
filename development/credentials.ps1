#Requires -Version 7
. "$PSScriptRoot/../secrets/process.ps1"

function Read-DevelopmentConfig([string]$Installation) {
    $c = Get-Content -LiteralPath $Installation -Raw | ConvertFrom-Json
    if (-not $env:LAPLACE_DEVELOPMENT_INSTALLATION -and $c.PSObject.Properties['authentication'] -and $c.authentication -eq 'sspi' -and $c.database_host -ine $env:COMPUTERNAME) {
        . "$PSScriptRoot/../laplace.env.ps1"
        $hostLower = $env:COMPUTERNAME.ToLowerInvariant()
        $c.client = $hostLower
        $c.database_host = $env:COMPUTERNAME
        $c.port = [int]$env:LAPLACE_PGPORT
        $c.psql = (Join-Path $env:LAPLACE_PG_DIR 'bin/psql.exe') -replace '\\', '/'
        $c.admin_role = $env:USERNAME
        $c.root_certificate = (Join-Path $env:LOCALAPPDATA "Laplace/pgadmin/$hostLower-postgresql.crt") -replace '\\', '/'
        $c.windows_identities = @("$env:COMPUTERNAME\$env:USERNAME", "IIS APPPOOL\laplace-mono")
        if($c.uci){$c.windows_identities+=('IIS APPPOOL\'+$c.uci.service)}
    }
    $c
}

function Initialize-DevelopmentKeyRing {
    param([string]$DataRoot=$env:LAPLACE_DATA_ROOT,[string]$WorkRoot=$env:LAPLACE_WORK,
          [string]$IisInstallation=$env:LAPLACE_IIS_INSTALLATION)
    foreach($path in $DataRoot,$WorkRoot){
        if(-not [IO.Path]::IsPathFullyQualified($path)){throw 'Development data and work roots must be absolute.'}
    }
    $service=Join-Path $DataRoot 'services/laplace-mono-api'
    if($IisInstallation -and (Test-Path -LiteralPath $IisInstallation)){
        $installed=Get-Content -LiteralPath $IisInstallation -Raw|ConvertFrom-Json
        if(-not [IO.Path]::IsPathFullyQualified([string]$installed.directory)){throw 'The IIS service directory must be absolute.'}
        $service=$installed.directory
    }
    $destination=[IO.Path]::GetFullPath((Join-Path $service 'state/keys'))
    $work=[IO.Path]::GetFullPath($WorkRoot).TrimEnd('\','/')
    if($destination -ieq $work -or $destination.StartsWith($work+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){
        throw 'Persistent development keys must be outside the disposable work root.'
    }
    $legacy=Join-Path $work 'development/keys'
    foreach($path in $destination,$legacy){
        for($itemPath=$path;$itemPath;$itemPath=[IO.Path]::GetDirectoryName($itemPath)){
            if((Test-Path -LiteralPath $itemPath) -and ((Get-Item -LiteralPath $itemPath -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)){
                throw "Key-ring migration cannot traverse a reparse point: $itemPath"
            }
        }
    }
    $files=if(Test-Path -LiteralPath $legacy -PathType Container){@(Get-ChildItem -LiteralPath $legacy -Filter '*.xml' -File)}else{@()}
    # Preflight the entire merge: never replace a serving key or partially
    # accept an inconsistent key ID. Preserve revocation XML alongside keys.
    foreach($file in $files){
        $target=Join-Path $destination $file.Name
        if(($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ((Test-Path -LiteralPath $target) -and ((Get-Item -LiteralPath $target -Force).Attributes -band [IO.FileAttributes]::ReparsePoint))){throw 'Key-ring files must not be reparse points.'}
        if((Test-Path -LiteralPath $target) -and (Get-FileHash -LiteralPath $target).Hash -ne (Get-FileHash -LiteralPath $file.FullName).Hash){
            throw "Conflicting persistent key-ring file: $($file.Name)"
        }
    }
    $null=New-Item -ItemType Directory -Path $destination -Force
    foreach($file in $files){
        $target=Join-Path $destination $file.Name
        if(-not (Test-Path -LiteralPath $target)){[IO.File]::Copy($file.FullName,$target,$false)}
        if((Get-FileHash -LiteralPath $target).Hash -ne (Get-FileHash -LiteralPath $file.FullName).Hash){throw "Key-ring copy verification failed: $($file.Name)"}
    }
    return $destination
}

function ConvertTo-Base64Url([byte[]]$Bytes) {
    [Convert]::ToBase64String($Bytes).TrimEnd('=').Replace('+','-').Replace('/','_')
}

function Get-DevelopmentCredentialPath($Config) {
    if ($Config.client -notmatch '^[a-z][a-z0-9-]*$') { throw 'Invalid development client name.' }
    if ($env:LAPLACE_DEVELOPMENT_CREDENTIALS) {
        if (-not [IO.Path]::IsPathFullyQualified($env:LAPLACE_DEVELOPMENT_CREDENTIALS)) { throw 'LAPLACE_DEVELOPMENT_CREDENTIALS must be absolute.' }
        return $env:LAPLACE_DEVELOPMENT_CREDENTIALS
    }
    Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) "Laplace/credentials/$($Config.client)-local-secrets.dpapi"
}

function Get-DevelopmentVerifierKeyPath($Config) {
    if ($Config.client -notmatch '^[a-z][a-z0-9-]*$') { throw 'Invalid development client name.' }
    if ($env:LAPLACE_DEVELOPMENT_VERIFIER_KEY) {
        if (-not [IO.Path]::IsPathFullyQualified($env:LAPLACE_DEVELOPMENT_VERIFIER_KEY)) { throw 'LAPLACE_DEVELOPMENT_VERIFIER_KEY must be absolute.' }
        return $env:LAPLACE_DEVELOPMENT_VERIFIER_KEY
    }
    Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) "Laplace/credentials/$($Config.client)-verifier.dpapi"
}

function Get-DevelopmentVerifierPublicKeyPath($Config) {
    $privatePath = Get-DevelopmentVerifierKeyPath $Config
    if ($privatePath.EndsWith('.dpapi', [StringComparison]::OrdinalIgnoreCase)) {
        return $privatePath.Substring(0, $privatePath.Length - 6) + '.pub.json'
    }
    return $privatePath + '.pub.json'
}

function Assert-DevelopmentPrivateFile([string]$Path) {
    if (-not $IsWindows) { throw 'Desktop credentials use Windows user-bound DPAPI.' }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Missing protected desktop credential file: $Path" }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Protected credential file must not be a reparse point: $Path" }
    $acl = Get-Acl -LiteralPath $Path
    $allowed = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-18')
    if (-not $acl.AreAccessRulesProtected) { throw "Protected credential file inherits permissions: $Path" }
    foreach ($entry in $acl.Access) {
        if ($entry.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin $allowed) {
            throw "Protected credential file permits an unrelated principal: $Path"
        }
    }
}

function Write-DevelopmentProtectedJson([string]$Path, $Payload) {
    if (-not $IsWindows) { throw 'Desktop credentials use Windows user-bound DPAPI.' }
    if (-not [IO.Path]::IsPathFullyQualified($Path)) { throw 'Protected credential path must be absolute.' }
    [void](New-Item -ItemType Directory -Path (Split-Path -Parent $Path) -Force)
    $secure = ConvertTo-SecureString ($Payload | ConvertTo-Json -Depth 8 -Compress) -AsPlainText -Force
    try { $ciphertext = ConvertFrom-SecureString $secure } finally { $secure.Dispose() }
    # CreateNew preserves existing secrets. DPAPI binds ciphertext to this
    # user, and the file ACL excludes other unprivileged local accounts.
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $acl = [Security.AccessControl.FileSecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User,
            [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow'))
        }
        $bytes = [Text.Encoding]::UTF8.GetBytes($ciphertext)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
        $stream.Dispose()
        [IO.FileSystemAclExtensions]::SetAccessControl([IO.FileInfo]::new($Path), $acl)
    } catch {
        $stream.Dispose()
        if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
        throw
    } finally { $stream.Dispose() }
}

function Read-DevelopmentProtectedJson([string]$Path) {
    Assert-DevelopmentPrivateFile $Path
    $secure = $null
    try {
        $ciphertext = Get-Content -LiteralPath $Path -Raw
        $secure = ConvertTo-SecureString $ciphertext.Trim() -ErrorAction Stop
        ([Net.NetworkCredential]::new('', $secure)).Password | ConvertFrom-Json
    } catch {
        throw "Cannot decrypt the protected desktop credential file for this Windows user: $Path"
    } finally {
        if ($secure) { $secure.Dispose() }
    }
}

function Read-DevelopmentLocalSecrets($Config) {
    $path = Get-DevelopmentCredentialPath $Config
    $bundle = Read-DevelopmentProtectedJson $path
    if ($bundle.version -ne 1 -or $bundle.host -cne $Config.client) {
        throw 'The local desktop secrets bundle does not match the declared installation.'
    }
    $bundle
}

function Write-DevelopmentLocalSecrets($Config, [hashtable]$Secrets) {
    $path = Get-DevelopmentCredentialPath $Config
    $payload = [ordered]@{
        version = 1
        host = $Config.client
        updated_utc = [DateTime]::UtcNow.ToString('o')
    }
    foreach ($key in $Secrets.Keys) {
        if ($key -in 'version','host','updated_utc') { continue }
        $payload[$key] = $Secrets[$key]
    }
    Write-DevelopmentProtectedJson $path $payload
}

function Get-DevelopmentSecrets($Config) {
    $bundle = Read-DevelopmentLocalSecrets $Config
    if (-not $bundle.'laplace-api' -or -not $bundle.'laplace-api'.operator_token) {
        throw 'Development operator credential is missing from the local DPAPI store.'
    }
    $records = @{
        'laplace-api' = $bundle.'laplace-api'
        identity = $bundle.identity
    }
    if (-not $Config.PSObject.Properties['authentication'] -or $Config.authentication -ne 'sspi') {
        if (-not $bundle.substrate -or -not $bundle.appdb) {
            throw 'Non-SSPI development requires substrate and appdb records in the local DPAPI store.'
        }
        $records.substrate = $bundle.substrate
        $records.appdb = $bundle.appdb
    }
    $records
}

function Read-DevelopmentVerifierKey($Config) {
    $path = Get-DevelopmentVerifierKeyPath $Config
    $material = Read-DevelopmentProtectedJson $path
    if ($material.version -ne 1 -or -not $material.kid -or -not $material.privateKeyPem -or -not $material.publicJwk -or
        $material.publicJwk.kty -cne 'RSA' -or $material.publicJwk.alg -cne 'RS256' -or $material.publicJwk.kid -cne $material.kid) {
        throw 'The local desktop verifier key material is incomplete or invalid.'
    }
    $material
}

function Initialize-DevelopmentVerifierKey($Config) {
    $privatePath = Get-DevelopmentVerifierKeyPath $Config
    $publicPath = Get-DevelopmentVerifierPublicKeyPath $Config
    if (Test-Path -LiteralPath $privatePath -PathType Leaf) {
        $existing = Read-DevelopmentVerifierKey $Config
        $jwkJson = ($existing.publicJwk | ConvertTo-Json -Depth 4) + "`n"
        if (-not (Test-Path -LiteralPath $publicPath -PathType Leaf)) {
            [IO.File]::WriteAllText($publicPath, $jwkJson)
        }
        return [pscustomobject]@{ private_path=$privatePath; public_path=$publicPath; kid=$existing.kid; public_jwk=$existing.publicJwk; created=$false }
    }
    $rsa = [Security.Cryptography.RSA]::Create(2048)
    try {
        $params = $rsa.ExportParameters($false)
        $kid = [Guid]::NewGuid().ToString('N')
        $jwk = [ordered]@{
            kty = 'RSA'
            use = 'sig'
            alg = 'RS256'
            kid = $kid
            n = ConvertTo-Base64Url $params.Modulus
            e = ConvertTo-Base64Url $params.Exponent
        }
        $pem = $rsa.ExportPkcs8PrivateKeyPem()
        Write-DevelopmentProtectedJson $privatePath ([ordered]@{
            version = 1
            kid = $kid
            privateKeyPem = $pem
            publicJwk = $jwk
        })
        [IO.File]::WriteAllText($publicPath, ($jwk | ConvertTo-Json -Depth 4) + "`n")
        return [pscustomobject]@{ private_path=$privatePath; public_path=$publicPath; kid=$kid; public_jwk=$jwk; created=$true }
    } finally {
        $rsa.Dispose()
    }
}

function Get-DevelopmentWorkloadAssertion($Config, [string]$PolicyFile) {
    if (-not (Test-Path -LiteralPath $PolicyFile -PathType Leaf)) {
        throw 'Workload policy missing. Run ./laplace.ps1 enroll-development to initialize the local verifier key and policy.'
    }
    $policy = Get-Content -LiteralPath $PolicyFile -Raw | ConvertFrom-Json -DateKind String
    $expectedIssuer = "urn:laplace:local:$($policy.environment)"
    if ($policy.issuer -cne $expectedIssuer -or
        $policy.role -cnotmatch '^laplace-[a-zA-Z0-9._-]+-verify$' -or
        -not $policy.signingKey -or -not $policy.signingKey.kid) {
        throw 'Workload policy does not declare a matching local RSA signing key.'
    }
    $nowUtc = [DateTimeOffset]::UtcNow
    $active = @($policy.grants | Where-Object {
        $_.enabled -eq $true -and [DateTimeOffset]::Parse($_.expiresAt) -gt $nowUtc
    })
    if ($active.Count -ne 1) {
        throw 'Workload policy requires exactly one active, unexpired verification grant.'
    }
    $material = Read-DevelopmentVerifierKey $Config
    if ($material.kid -cne $policy.signingKey.kid -or
        $material.publicJwk.n -cne $policy.signingKey.n -or
        $material.publicJwk.e -cne $policy.signingKey.e) {
        throw 'Local verifier private key does not match the public signingKey in workloads.json.'
    }
    $now = $nowUtc.ToUnixTimeSeconds()
    $headerJson = ([ordered]@{ alg='RS256'; typ='JWT'; kid=$material.kid }) | ConvertTo-Json -Compress
    $payloadJson = ([ordered]@{
        iss = $policy.issuer
        aud = $policy.audience
        sub = $active[0].subject
        laplace_environment = $policy.environment
        laplace_role = $policy.role
        iat = $now
        nbf = $now
        exp = $now + 300
        jti = [Guid]::NewGuid().ToString()
    }) | ConvertTo-Json -Compress
    $signingInput = (ConvertTo-Base64Url ([Text.Encoding]::UTF8.GetBytes($headerJson))) + '.' +
        (ConvertTo-Base64Url ([Text.Encoding]::UTF8.GetBytes($payloadJson)))
    $rsa = [Security.Cryptography.RSA]::Create()
    try {
        $rsa.ImportFromPem($material.privateKeyPem)
        $sig = $rsa.SignData([Text.Encoding]::UTF8.GetBytes($signingInput),
            [Security.Cryptography.HashAlgorithmName]::SHA256,
            [Security.Cryptography.RSASignaturePadding]::Pkcs1)
        return $signingInput + '.' + (ConvertTo-Base64Url $sig)
    } finally {
        $rsa.Dispose()
    }
}

function Invoke-DevelopmentVerification($Config, $PolicyFile, $SourcePath, $BaseUrl, $StateFile) {
    $child = @{
        LAPLACE_API_KEY = $null
        LAPLACE_API_KEY_FILE = $null
        LAPLACE_OPERATOR_TOKEN = $null
        LAPLACE_DB = $null
        LAPLACE_APP_DB = $null
        LAPLACE_VERIFICATION_TOKEN = Get-DevelopmentWorkloadAssertion $Config $PolicyFile
    }
    foreach ($name in [Environment]::GetEnvironmentVariables().Keys) {
        if ($name -like 'LAPLACE_AUTH_*_CLIENT_SECRET') { $child[$name] = $null }
    }
    $null = Invoke-Program py @('-3', (Join-Path $SourcePath 'scripts/verify-application-release.py'),
        '--base', $BaseUrl, '--state-file', $StateFile, '--timeout-seconds', '60') -TimeoutSeconds 90 -Environment $child
}
