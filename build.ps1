#Requires -Version 7
<#
  Build Laplace on Windows: Laplace-Native once, installed as the CMake package LaplaceNative, then the extension and
  the engine against it (build.sh, native-package.sh).
    pwsh -File build.ps1            build both
    pwsh -File build.ps1 install    include external grammars and install the extension into PostgreSQL's directories, by rename
  The builds run in the developer shell (LAPLACE_DEVSHELL) under the floating-point contract (toolchain\laplace.cmake,
  LAPLACE_MATH). A build tree keeps the flags it was configured with, so one made under another contract is made fresh.
#>
param([string]$Step = '', [switch]$ExtensionOnly, [switch]$EngineOnly)
$ErrorActionPreference = 'Stop'
if ($EngineOnly -and ($ExtensionOnly -or $Step)) { throw 'EngineOnly builds the Engine and its Native dependencies.' }
. "$PSScriptRoot\laplace.env.ps1"
# The shell reuses loaded MSVC/oneAPI environments and resolves the build tools,
# including Python, even when invoked from a Visual Studio terminal.
if (Test-Path $env:LAPLACE_DEVSHELL) { . $env:LAPLACE_DEVSHELL *> $null }
if (-not ($env:VSCMD_VER -and (Get-Command icx.exe -ErrorAction SilentlyContinue))) { Write-Error "no developer shell: $env:LAPLACE_DEVSHELL (LAPLACE_DEVSHELL) must provide icx and the MSVC environment"; exit 1 }
$contract = ((Get-Content (Join-Path $PSScriptRoot 'toolchain\determinism.tsv') | Where-Object { $_ -match '^[a-z]' }) -join "`n")
$env:PATH = "$env:LAPLACE_PG_DIR\bin;$env:LAPLACE_ICU_DIR\bin64;$env:PATH"   # libpq and ICU, for the engine when it runs

# Keep source builds and their CTest runs on this Engine's grammar revisions.
# A deployment needs both sets before any extension files are replaced.
if (-not $ExtensionOnly) {
    $engine = Join-Path $env:LAPLACE_SRC 'Laplace-Engine'
    $definitions = Join-Path $engine 'recipes/formats/grammars'
    $includeExternal = $Step -eq 'install'
    if ($includeExternal) {
        & "$PSScriptRoot/grammars.ps1" status -Directory $env:LAPLACE_GRAMMAR_SRC -EngineRoot $engine
        if (-not $?) { throw 'External grammar verification failed' }
    }
    if (Test-Path -LiteralPath $definitions) {
        # Use the compiler environment already loaded above. A cached grammar
        # can return without invoking a native process, leaving LASTEXITCODE stale.
        & "$PSScriptRoot/installation/build-grammars.ps1" -Source $definitions -Output $env:LAPLACE_GRAMMARS -IncludeExternal:$includeExternal
        if (-not $?) { throw 'Grammar build failed' }
    } elseif ($includeExternal) { throw "Missing Engine grammar definitions: $definitions" }
}

# Laplace-Native once per source revision, installed as the CMake package LaplaceNative (native-package.ps1).
$nativePrefix = & "$PSScriptRoot\native-package.ps1" (Join-Path $env:LAPLACE_SRC 'Laplace-Native') | Select-Object -Last 1
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$nativeConfig = Join-Path $nativePrefix 'lib\cmake\LaplaceNative'

# Installing PostgreSQL also compiles detached selectors. This compiler must
# understand the candidate firmware even when no Engine package is requested.
$compileRoutes = $Step -eq 'install'
$reposToBuild = if ($EngineOnly) { @('Laplace-Engine') } elseif ($ExtensionOnly -and -not $compileRoutes) { @('Laplace-postgres') } else { @('Laplace-postgres', 'Laplace-Engine') }
foreach ($r in $reposToBuild) {
    $b = Join-Path (Join-Path $env:LAPLACE_BUILD $r) 'icx-release'; $mark = Join-Path $b '.contract'
    if ((Test-Path $b) -and -not ((Test-Path $mark) -and (Get-Content $mark -Raw) -eq $contract)) {
        "$r`: the build tree was configured under another contract: made fresh"; Remove-Item $b -Recurse -Force
    }
    & cmake.exe -S (Join-Path $env:LAPLACE_SRC $r) -B $b -G Ninja "-DCMAKE_TOOLCHAIN_FILE=$PSScriptRoot\toolchain\laplace.cmake" "-DLAPLACE_MATH=$env:LAPLACE_MATH" -DCMAKE_BUILD_TYPE=RelWithDebInfo "-DLaplaceNative_DIR=$nativeConfig"
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    if ($ExtensionOnly -and $r -eq 'Laplace-Engine') {
        & cmake.exe --build $b --target laplace_engine
    } else {
        & cmake.exe --build $b
    }
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    Set-Content -Path $mark -Value $contract -NoNewline
}

function Install-StagedFile([string]$SourcePath, [string]$TargetPath) {
    New-Item -ItemType Directory -Force (Split-Path $TargetPath) | Out-Null
    # Keep a mapped module in place when the staged generation is byte-identical.
    if ((Test-Path -LiteralPath $TargetPath -PathType Leaf) -and
        (Get-FileHash -LiteralPath $SourcePath).Hash -eq (Get-FileHash -LiteralPath $TargetPath).Hash) { return }
    # a displaced file still mapped by a backend cannot be removed or renamed onto: each gets its own stale name, and
    # every stale one that can go, goes
    Get-ChildItem "$TargetPath.old*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    if (Test-Path $TargetPath) { Move-Item $TargetPath ("{0}.old-{1:yyyyMMddHHmmss}" -f $TargetPath, (Get-Date)) -Force }
    Copy-Item -LiteralPath $SourcePath -Destination $TargetPath -Force
    Get-ChildItem "$TargetPath.old*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
}

if ($Step -eq 'install') {
    # Installed by rename, never by overwriting in place: a backend that has the old library mapped keeps the old file.
    # CMake stages the install under DESTDIR, dropping the drive letter; each file then installs into LAPLACE_PG_DIR
    # and, when LAPLACE_DEPLOY holds a shadowing extension/lib tree, mirrors into it so PostgreSQL and IIS migrations
    # always see the newly built control, SQL, and DLL generation.
    $stage = Join-Path $env:LAPLACE_WORK 'stage\extension'; Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
    $env:DESTDIR = $stage
    try { & cmake.exe --install (Join-Path $env:LAPLACE_BUILD 'Laplace-postgres\icx-release') | Out-Null; if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    finally { Remove-Item Env:DESTDIR -ErrorAction SilentlyContinue }
    # Bind the detached pull selectors to the same tier 0 and highway as
    # the installed readers. Stage them before publishing any new module.
    $engine = Join-Path $env:LAPLACE_BUILD 'Laplace-Engine\icx-release\laplace.exe'
    $control = @(Get-ChildItem -LiteralPath $stage -Recurse -File -Filter 'laplace.control')
    if ($control.Count -ne 1) { throw 'Expected one staged PostgreSQL extension control file' }
    $routes = Join-Path $control[0].DirectoryName 'laplace.routes'
    $priorFirmware = $env:LAPLACE_FIRMWARE
    try {
        $env:LAPLACE_FIRMWARE = Join-Path $env:LAPLACE_SRC 'Laplace-Engine\firmware\program.firmware'
        & $engine firmware --operation pull --routes $routes | Out-Null
        if ($LASTEXITCODE -or -not (Test-Path -LiteralPath $routes -PathType Leaf) -or
            (Get-Item -LiteralPath $routes).Length -eq 0) { throw 'Cannot compile pull firmware selectors for PostgreSQL' }
        Write-Host "Staged PostgreSQL routes SHA256 $((Get-FileHash -LiteralPath $routes).Hash)"
    } finally { $env:LAPLACE_FIRMWARE = $priorFirmware }
    $drive = Split-Path $env:LAPLACE_PG_DIR -Qualifier
    $pgNorm = [IO.Path]::GetFullPath($env:LAPLACE_PG_DIR).TrimEnd('\') + '\'
    $deployRoot = if ($env:LAPLACE_DEPLOY) { [IO.Path]::GetFullPath($env:LAPLACE_DEPLOY) } else { $null }
    $syncDeploy = $deployRoot -and (Test-Path -LiteralPath (Join-Path $deployRoot 'share\extension') -PathType Container)
    foreach ($f in Get-ChildItem $stage -Recurse -File) {
        $to = Join-Path $drive $f.FullName.Substring($stage.Length).TrimStart('\')
        Install-StagedFile $f.FullName $to
        if ($syncDeploy -and $to.StartsWith($pgNorm, [StringComparison]::OrdinalIgnoreCase)) {
            $rel = $to.Substring($pgNorm.Length)
            if ($rel -match '^(share\\extension|lib)\\') {
                Install-StagedFile $f.FullName (Join-Path $deployRoot $rel)
            }
        }
    }
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
    "extension installed into $env:LAPLACE_PG_DIR" + $(if ($syncDeploy) { " and $deployRoot" } else { '' })
}
if (-not $ExtensionOnly) {
    & (Join-Path $env:LAPLACE_BUILD 'Laplace-Engine\icx-release\laplace.exe') 2>&1 | Select-Object -Last 5
}
exit 0
