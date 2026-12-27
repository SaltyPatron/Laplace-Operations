#Requires -Version 7
<#
  Windows counterpart of package.sh: build one Laplace CMake repository once per source revision and dependency set,
  install it as its CMake package, and print the prefix (the last line of output).
    pwsh -File package.ps1 NAME SOURCE [VARIABLE=VALUE...]     each a CMake cache setting (-DVARIABLE=VALUE; written
    without the -D, which pwsh -File would split at a drive letter's colon)
  Prefix: $LAPLACE_BUILD\packages\NAME\<commit>[-dirty-<source digest>]-<toolchain and settings digest>.
  Keep this selection and two previous installations.
#>
param([Parameter(Mandatory)][string]$PackageName, [Parameter(Mandatory)][string]$PackageSource,
      [Parameter(ValueFromRemainingArguments)][string[]]$PackageSettings = @())
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\laplace.env.ps1"
if (-not ($env:VSCMD_VER -and (Get-Command icx.exe -ErrorAction SilentlyContinue)) -and (Test-Path $env:LAPLACE_DEVSHELL)) { . $env:LAPLACE_DEVSHELL *> $null }
if (-not ($env:VSCMD_VER -and (Get-Command icx.exe -ErrorAction SilentlyContinue))) { Write-Error "no developer shell: $env:LAPLACE_DEVSHELL (LAPLACE_DEVSHELL) must provide icx and the MSVC environment"; exit 1 }
$PackageSource = (Resolve-Path $PackageSource).Path
$revisionTool = Join-Path $PSScriptRoot 'installation/source_revision.py'
$key = & python -B $revisionTool package $PackageSource @PackageSettings
if ($LASTEXITCODE -or -not $key) { throw "Cannot identify package inputs in $PackageSource" }
$contract = ($key -split '-')[-1]
$packages = Join-Path $env:LAPLACE_BUILD "packages\$PackageName"; $prefix = Join-Path $packages $key
if (-not (Get-ChildItem (Join-Path $prefix 'lib\cmake\*\*Config.cmake') -ErrorAction SilentlyContinue)) {
    # A CMake build tree belongs to one absolute source directory. Worktrees
    # with the same leaf name must never reconfigure each other's Ninja files.
    $sourceKey = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData(
        [Text.Encoding]::UTF8.GetBytes($PackageSource.ToLowerInvariant())))
    $build = Join-Path $env:LAPLACE_BUILD "package-builds\$PackageName\$sourceKey"
    $mark = Join-Path $build '.contract'
    $fresh = @()
    if (-not (Test-Path -LiteralPath $mark) -or (Get-Content -LiteralPath $mark -Raw) -ne $contract) { $fresh = @('--fresh') }
    & cmake.exe @fresh -S $PackageSource -B $build -G Ninja "-DCMAKE_TOOLCHAIN_FILE=$PSScriptRoot\toolchain\laplace.cmake" "-DLAPLACE_MATH=$env:LAPLACE_MATH" -DCMAKE_BUILD_TYPE=RelWithDebInfo "-DLAPLACE_OPERATIONS=$PSScriptRoot" @($PackageSettings | ForEach-Object { "-D$_" }) | Write-Host
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    Set-Content -LiteralPath $mark -Value $contract -NoNewline
    & cmake.exe --build $build | Write-Host
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    if (Test-Path -LiteralPath $prefix) { throw "Incomplete CMake package at $prefix" }
    if (Test-Path -LiteralPath "$prefix.partial") {
        $partial = Get-Item -LiteralPath "$prefix.partial"
        if ($partial.LinkType -or $partial.Parent.FullName -ne (Resolve-Path -LiteralPath $packages).Path) { throw "Unexpected staging directory $partial" }
        Remove-Item -LiteralPath $partial.FullName -Recurse -Force
    }
    & cmake.exe --install $build --prefix "$prefix.partial" | Out-Null
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    $after = & python -B $revisionTool package $PackageSource @PackageSettings
    if ($LASTEXITCODE -or $after -cne $key) { throw "Package inputs changed during build in $PackageSource" }
    Move-Item -LiteralPath "$prefix.partial" -Destination $prefix
}
& python -B $revisionTool retain $prefix
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$prefix
