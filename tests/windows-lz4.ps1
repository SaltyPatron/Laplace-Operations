#Requires -Version 7
[CmdletBinding()]
param([string]$Library, [string]$BuildDirectory)
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../toolchain/windows/devshell.ps1"
if(-not $Library){$Library=if($env:LAPLACE_LZ4_TEST_DLL){$env:LAPLACE_LZ4_TEST_DLL}else{Join-Path $env:LAPLACE_PG_DIR 'bin/lz4.dll'}}
if(-not $BuildDirectory){$BuildDirectory=Join-Path $env:LAPLACE_WORK ('verification/lz4-'+[guid]::NewGuid().ToString('N'))}
$null=New-Item -ItemType Directory -Force -Path $BuildDirectory
$savedTemp=$env:TEMP; $savedTmp=$env:TMP
Push-Location $BuildDirectory
try {
    # Intel icx inherits the owner of $env:TEMP into its per-invocation temp dir ACL,
    # which locks out non-elevated runs if $BuildDirectory was created elevated.
    if(-not $env:TEMP -or -not (Test-Path -LiteralPath $env:TEMP -PathType Container)){ $env:TEMP=$BuildDirectory }
    if(-not $env:TMP -or -not (Test-Path -LiteralPath $env:TMP -PathType Container)){ $env:TMP=$env:TEMP }
    $exe=Join-Path $BuildDirectory 'lz4-roundtrip.exe'
    & icx /nologo /MD /Od (Join-Path $PSScriptRoot 'lz4-roundtrip.c') "/Fe:$exe"
    if($LASTEXITCODE){throw 'LZ4 regression probe compilation failed.'}
    Write-Output "LZ4 SHA256: $((Get-FileHash -LiteralPath $Library).Hash)"
    & $exe $Library $Library (Join-Path $PSScriptRoot 'lz4-index-expression.txt')
    if($LASTEXITCODE){throw "LZ4 byte-exact regression failed for $Library"}
} finally { $env:TEMP=$savedTemp; $env:TMP=$savedTmp; Pop-Location }
