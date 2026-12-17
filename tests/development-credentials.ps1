#Requires -Version 7
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../development/credentials.ps1"
if (-not $IsWindows) { throw 'This acceptance check requires Windows DPAPI.' }
$directory=Join-Path ([IO.Path]::GetTempPath()) ('laplace-enrollment-' + [Guid]::NewGuid().ToString('N'))
$savedCreds=$env:LAPLACE_DEVELOPMENT_CREDENTIALS
$savedVerifier=$env:LAPLACE_DEVELOPMENT_VERIFIER_KEY
$env:LAPLACE_DEVELOPMENT_CREDENTIALS=Join-Path $directory 'fixture-local-secrets.dpapi'
$env:LAPLACE_DEVELOPMENT_VERIFIER_KEY=Join-Path $directory 'fixture-verifier.dpapi'
$config=[pscustomobject]@{client='fixture';authentication='sspi'}
$operatorToken=[Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
$secrets=@{
    'laplace-api'=@{operator_token=$operatorToken}
    identity=@{google_client_id='g-id';google_client_secret='g-sec';microsoft_client_id='m-id';microsoft_client_secret='m-sec'}
}
function Refused([scriptblock]$Action,[string]$Pattern) {
    try { & $Action } catch { if ($_.Exception.Message -notmatch $Pattern) { throw }; return }
    throw 'An unsafe credential operation was accepted.'
}
function FromBase64Url([string]$Value) {
    $padded = $Value.Replace('-','+').Replace('_','/')
    switch ($padded.Length % 4) { 2 { $padded += '==' } 3 { $padded += '=' } }
    [Convert]::FromBase64String($padded)
}
try {
    $data=Join-Path $directory 'data';$work=Join-Path $directory 'work'
    $legacy=Join-Path $work 'development/keys'
    $null=New-Item -ItemType Directory -Path $legacy -Force
    $oldKey=Join-Path $legacy 'key-existing.xml'
    Set-Content -LiteralPath $oldKey -Value 'existing protected key bytes'
    Set-Content -LiteralPath (Join-Path $legacy 'revocation-existing.xml') -Value 'existing revocation bytes'
    $keyArgs=@{DataRoot=$data;WorkRoot=$work;IisInstallation=(Join-Path $directory 'missing-installation.json')}
    $keys=Initialize-DevelopmentKeyRing @keyArgs
    if($keys -ne (Join-Path $data 'services/laplace-mono-api/state/keys')){throw 'Development keys selected a temporary path.'}
    if((Get-FileHash (Join-Path $keys 'key-existing.xml')).Hash -ne (Get-FileHash $oldKey).Hash -or
        -not (Test-Path -LiteralPath (Join-Path $keys 'revocation-existing.xml'))){throw 'Key-ring migration lost key or revocation bytes.'}
    $existing=Join-Path $keys 'key-serving.xml';Set-Content -LiteralPath $existing -Value 'serving key bytes'
    $keyHash=(Get-FileHash $existing).Hash
    $null=Initialize-DevelopmentKeyRing @keyArgs
    if((Get-FileHash $existing).Hash -ne $keyHash){throw 'Idempotent migration changed a serving key.'}
    Set-Content -LiteralPath (Join-Path $legacy 'key-serving.xml') -Value 'conflicting key ID'
    Refused {Initialize-DevelopmentKeyRing @keyArgs} 'Conflicting persistent key-ring file'
    if((Get-FileHash $existing).Hash -ne $keyHash){throw 'A key-ID conflict overwrote the serving key.'}
    $keyArgs.IisInstallation=Join-Path $directory 'iis.json'
    @{directory=(Join-Path $work 'installed-service')}|ConvertTo-Json|Set-Content -LiteralPath $keyArgs.IisInstallation
    Refused {Initialize-DevelopmentKeyRing @keyArgs} 'outside the disposable work root'

    # DPAPI local secrets round-trip, encryption, ACL, overwrite & host-binding refusal
    Write-DevelopmentLocalSecrets $config $secrets
    $actual=Get-DevelopmentSecrets $config
    if ($actual.'laplace-api'.operator_token -cne $operatorToken) { throw 'DPAPI local secrets round trip failed.' }
    if ((Get-Content $env:LAPLACE_DEVELOPMENT_CREDENTIALS -Raw).Contains($operatorToken)) { throw 'Operator token was saved as plaintext.' }
    $before=(Get-FileHash $env:LAPLACE_DEVELOPMENT_CREDENTIALS).Hash
    Refused { Write-DevelopmentLocalSecrets $config $secrets } 'already exists'
    if ((Get-FileHash $env:LAPLACE_DEVELOPMENT_CREDENTIALS).Hash -ne $before) { throw 'Existing local secrets changed.' }
    $otherConfig=[pscustomobject]@{client='another';authentication='sspi'}
    Refused { Read-DevelopmentLocalSecrets $otherConfig } 'does not match'

    # Local RSA-2048 verifier key generation, policy enrollment, and RS256 JWT signing + signature check
    $keyInfo = Initialize-DevelopmentVerifierKey $config
    if (-not $keyInfo.created) { throw 'Expected fresh verifier key creation.' }
    $keyInfo2 = Initialize-DevelopmentVerifierKey $config
    if ($keyInfo2.created -or $keyInfo2.kid -cne $keyInfo.kid) { throw 'Verifier key initialization was not idempotent.' }
    $policyPath = Join-Path $directory 'workloads.json'
    $expiry = [DateTimeOffset]::UtcNow.AddDays(1).ToString('o')
    $null = Invoke-Program py @('-3', (Join-Path $PSScriptRoot '../secrets/enroll-delivery.py'),
        '--local-policy', $policyPath, '--environment', 'development', '--public-key', $keyInfo.public_path,
        '--workspace', 'deployment-verification', '--owner', 'Laplace-Operations',
        '--scope', 'runtime.read', '--expires', $expiry) -TimeoutSeconds 30
    $jwt = Get-DevelopmentWorkloadAssertion $config $policyPath
    $parts = $jwt -split '\.'
    if ($parts.Count -ne 3) { throw 'Local verifier assertion is not a three-part JWT.' }
    $header = ([Text.Encoding]::UTF8.GetString((FromBase64Url $parts[0]))) | ConvertFrom-Json
    $payload = ([Text.Encoding]::UTF8.GetString((FromBase64Url $parts[1]))) | ConvertFrom-Json
    if ($header.alg -cne 'RS256' -or $header.kid -cne $keyInfo.kid) { throw 'Unexpected JWT header.' }
    if ($payload.iss -cne 'urn:laplace:local:development' -or $payload.aud -cne 'urn:laplace:development:verification' -or
        $payload.laplace_environment -cne 'development' -or $payload.laplace_role -cne 'laplace-development-verify') {
        throw 'Unexpected JWT payload claims.'
    }
    $rsa = [Security.Cryptography.RSA]::Create()
    try {
        $p = [Security.Cryptography.RSAParameters]::new()
        $p.Modulus = FromBase64Url $keyInfo.public_jwk.n
        $p.Exponent = FromBase64Url $keyInfo.public_jwk.e
        $rsa.ImportParameters($p)
        $ok = $rsa.VerifyData([Text.Encoding]::UTF8.GetBytes("$($parts[0]).$($parts[1])"), (FromBase64Url $parts[2]),
            [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)
        if (-not $ok) { throw 'Local RS256 assertion signature failed verification.' }
    } finally { $rsa.Dispose() }

    'corrupted ciphertext' | Set-Content -LiteralPath $env:LAPLACE_DEVELOPMENT_CREDENTIALS
    Refused { Read-DevelopmentLocalSecrets $config } 'Cannot decrypt'
    $env:LAPLACE_DEVELOPMENT_CREDENTIALS='relative.dpapi'
    Refused { Get-DevelopmentCredentialPath $config } 'must be absolute'
    Write-Host 'Persistent key-ring migration, DPAPI local secrets, local RSA-2048 JWT signing, and target binding passed.'
} finally {
    $env:LAPLACE_DEVELOPMENT_CREDENTIALS=$savedCreds
    $env:LAPLACE_DEVELOPMENT_VERIFIER_KEY=$savedVerifier
    if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($directory)) -ne [IO.Path]::GetTempPath().TrimEnd('\','/')){throw 'Invalid enrollment fixture cleanup root.'}
    if (Test-Path -LiteralPath $directory) { Remove-Item -LiteralPath $directory -Recurse -Force }
}
