#Requires -Version 7
param([Parameter(Mandatory)][string]$Source, [Parameter(Mandatory)][string]$Output,
      [string]$BuildDirectory, [string]$ExternalSource, [switch]$IncludeExternal, [switch]$Force)
$ErrorActionPreference = 'Stop'
# Receipts bind source contents, toolchain/options and output contents. File
# timestamps alone cannot establish that a generated parser or DLL is current.
function Grammar-Files([string[]]$Roots, [string[]]$Extensions) {
    @($Roots | Where-Object { Test-Path -LiteralPath $_ } | ForEach-Object {
        Get-ChildItem -LiteralPath $_ -Recurse -File -Force | Where-Object {
            $_.FullName -notmatch '[\\/](?:node_modules|\.git)[\\/]' -and $_.Extension -in $Extensions
        }
    } | Sort-Object FullName -Unique)
}
function Grammar-Key([object[]]$Files, [string[]]$Options) {
    $hash=[Security.Cryptography.IncrementalHash]::CreateHash([Security.Cryptography.HashAlgorithmName]::SHA256)
    try {
        foreach ($value in $Options) {
            $bytes=[Text.Encoding]::UTF8.GetBytes([string]$value)
            $hash.AppendData([BitConverter]::GetBytes([long]$bytes.Length)); $hash.AppendData($bytes)
        }
        foreach ($file in $Files | Sort-Object FullName -Unique) {
            foreach ($bytes in @([Text.Encoding]::UTF8.GetBytes($file.FullName),[IO.File]::ReadAllBytes($file.FullName))) {
                $hash.AppendData([BitConverter]::GetBytes([long]$bytes.Length)); $hash.AppendData($bytes)
            }
        }
        [Convert]::ToHexString($hash.GetHashAndReset()).ToLowerInvariant()
    } finally { $hash.Dispose() }
}
function Grammar-Current([string]$Receipt, [string]$Key) {
    if (-not (Test-Path -LiteralPath $Receipt)) { return $false }
    try {
        $record=Get-Content -LiteralPath $Receipt -Raw | ConvertFrom-Json
        if ($record.schema -ne 'laplace.grammar-build/v1' -or $record.inputs -ne $Key -or -not $record.outputs.Count) { return $false }
        foreach ($file in $record.outputs) {
            if (-not (Test-Path -LiteralPath $file.path -PathType Leaf) -or
                (Get-FileHash -LiteralPath $file.path -Algorithm SHA256).Hash -ine $file.sha256) { return $false }
        }
        return $true
    } catch { return $false }
}
function Grammar-Receipt([string]$Path, [string]$Key, [object[]]$Files) {
    $outputs=@($Files | ForEach-Object { @{path=$_.FullName;sha256=(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()} })
    $temporary=$Path+'.'+[guid]::NewGuid().ToString('N')+'.tmp'
    try {
        [IO.File]::WriteAllText($temporary,(@{schema='laplace.grammar-build/v1';inputs=$Key;outputs=$outputs} | ConvertTo-Json -Depth 4))
        [IO.File]::Move($temporary,$Path,$true)
    } finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary } }
}
$sourceRoot = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($Source))
$destination = [IO.Path]::GetFullPath($Output)
if (-not ($env:VSCMD_VER -and (Get-Command icx.exe -ErrorAction SilentlyContinue) -and (Get-Command tree-sitter.exe -ErrorAction SilentlyContinue))) {
    . "$PSScriptRoot/../toolchain/windows/devshell.ps1"
}
if (-not $BuildDirectory) { $BuildDirectory = Join-Path $env:LAPLACE_BUILD 'deps/grammars' }
$BuildDirectory = [IO.Path]::GetFullPath($BuildDirectory)
if (-not $ExternalSource) { $ExternalSource = $env:LAPLACE_GRAMMAR_SRC }
$roots = @($sourceRoot)
if ($IncludeExternal) {
    $externalRoot = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($ExternalSource))
    if ($externalRoot -eq $sourceRoot) { throw 'External and Engine grammar roots must differ.' }
    $roots += $externalRoot
}
foreach ($root in $roots) {
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { throw "Missing grammar source: $root" }
    foreach ($path in $destination,$BuildDirectory) {
        if ($path -eq $root -or $path.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "Grammar output must be outside the source directory: $root"
        }
    }
}
New-Item -ItemType Directory -Path $destination -Force | Out-Null
# Stage pinned PDFium + redistribution notices beside the Engine's grammars
# (exact parity with Laplace-Engine/tools/build_grammars.sh on Linux).
$pdfRecipe = [IO.Path]::GetFullPath((Join-Path $sourceRoot '../../pdf.recipe'))
$pdfPreparer = [IO.Path]::GetFullPath((Join-Path $sourceRoot '../../../tools/prepare_pdfium.py'))
if ((Test-Path -LiteralPath $pdfRecipe -PathType Leaf) -and (Test-Path -LiteralPath $pdfPreparer -PathType Leaf)) {
    $pdfCache = if ($env:LAPLACE_BUILD) { Join-Path $env:LAPLACE_BUILD 'deps/pdfium' } else { Join-Path $BuildDirectory '../pdfium' }
    & python $pdfPreparer $destination $pdfCache
    if ($LASTEXITCODE) { throw "Windows PDFium staging failed ($pdfPreparer)" }
}
$generator=(Get-Command tree-sitter.exe -ErrorAction Stop).Source
$compiler=(Get-Command icx.exe -ErrorAction Stop).Source
$genToolchain=@($generator,(Get-FileHash -LiteralPath $generator).Hash)
$compileToolchain=@($compiler,(Get-FileHash -LiteralPath $compiler).Hash,
    $env:INCLUDE,$env:LIB,$env:LIBPATH,$env:VCToolsVersion,$env:WindowsSDKVersion)
$generatedCount=0; $compiledCount=0; $reusedCount=0
$parsers = @(Get-ChildItem -LiteralPath $roots -Filter parser.c -Recurse -File | Where-Object { $_.Directory.Name -eq 'src' -and $_.FullName -notmatch '\\node_modules\\' } | ForEach-Object {
    [pscustomobject]@{File=$_;ScannerRoot=$_.DirectoryName;CommonRoot=(Join-Path $_.Directory.Parent.Parent.FullName 'common')}
})
$definitions = @(Get-ChildItem -LiteralPath $roots -Filter grammar.js -Recurse -File | Where-Object { $_.FullName -notmatch '\\node_modules\\' })
$definitions += @(Get-ChildItem -LiteralPath $roots -Filter grammar.json -Recurse -File | Where-Object {
    $_.Directory.Name -eq 'src' -and $_.FullName -notmatch '\\node_modules\\' -and -not (Test-Path -LiteralPath (Join-Path $_.Directory.Parent.FullName 'grammar.js'))
})
$upstreamDefinitions = @()
foreach ($derivation in Get-ChildItem -LiteralPath $sourceRoot -Filter derivation.json -Recurse -File) {
    $owner = [IO.DirectoryInfo]::new($derivation.DirectoryName)
    while ($owner -and -not (Test-Path -LiteralPath (Join-Path $owner.FullName 'tools/prepare_grammar.py'))) { $owner = $owner.Parent }
    if (-not $owner -or -not $ExternalSource) { throw 'Grammar derivations require the Engine preparer and declared external sources.' }
    $preparer = Join-Path $owner.FullName 'tools/prepare_grammar.py'
    $prepared = & python $preparer $derivation.FullName $ExternalSource (Join-Path $BuildDirectory 'derived')
    if ($LASTEXITCODE) { throw "Grammar derivation failed: $($derivation.FullName)" }
    $specification = Get-Content -LiteralPath $derivation.FullName -Raw | ConvertFrom-Json
    $definition = if ('grammar' -in $specification.PSObject.Properties.Name) { $specification.grammar } else { 'grammar.js' }
    # An upstream definition used for a patched provider is an input. Generating
    # it a second time can publish the unpatched language over the Engine's.
    $upstreamDefinitions += [IO.Path]::GetFullPath((Join-Path $ExternalSource $specification.source $definition))
    $definitions += Get-Item -LiteralPath (Join-Path $prepared $definition)
}
foreach ($definition in $definitions) {
    if ($definition.FullName -in $upstreamDefinitions) { continue }
    $package = if ($definition.Name -eq 'grammar.json') { $definition.Directory.Parent } else { $definition.Directory }
    if (Test-Path -LiteralPath (Join-Path $package.FullName 'src/parser.c')) { continue }
    $exportReceipt = Join-Path $package.FullName '.laplace-source.json'
    if (Test-Path -LiteralPath $exportReceipt) {
        $receipt = Get-Content -LiteralPath $exportReceipt -Raw | ConvertFrom-Json
        $locked = @(Import-Csv -LiteralPath "$PSScriptRoot/../grammars.lock.tsv" -Delimiter "`t" | Where-Object name -eq $package.Name)
        if ($locked.Count -ne 1 -or $receipt.commit -ne $locked[0].commit -or $receipt.origin -ne $locked[0].origin) { throw "Grammar export does not match the lock: $exportReceipt" }
        foreach ($file in $receipt.files) {
            $path = [IO.Path]::GetFullPath((Join-Path $package.FullName $file.path))
            if (-not $path.StartsWith($package.FullName + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Grammar export escaped its root.' }
            $bytes = [IO.File]::ReadAllBytes($path)
            $header = [Text.Encoding]::ASCII.GetBytes("blob $($bytes.Length)`0")
            $sha = [Convert]::ToHexString([Security.Cryptography.SHA1]::HashData([byte[]]($header + $bytes))).ToLowerInvariant()
            if ($sha -ne $file.sha) { throw "Grammar source blob differs from its pin: $path" }
        }
    }
    $key = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($definition.FullName))).Substring(0,12).ToLowerInvariant()
    $generated = Join-Path $BuildDirectory ($package.Name + '-' + $key)
    New-Item -ItemType Directory -Path $generated -Force | Out-Null
    $log = Join-Path $generated 'generate.log'
    $relative = [IO.Path]::GetRelativePath($package.FullName, $definition.FullName).Replace('\','/')
    $generationReceipt=Join-Path $generated 'generate.receipt.json'
    $generationInputs=Grammar-Files @($package.FullName,(Join-Path $package.Parent.FullName 'common')) @('.js','.mjs','.cjs','.json')
    $generationKey=Grammar-Key $generationInputs ($genToolchain+@('generate','--abi=15','--js-runtime=native',$relative))
    if ($Force -or -not (Grammar-Current $generationReceipt $generationKey)) {
        Write-Host "Generating grammar $($package.Name)..."
        $previousLibdir = $env:TREE_SITTER_LIBDIR
        $tmpLog = "$log.$PID.$([guid]::NewGuid().ToString('N').Substring(0,8)).tmp"
        try {
            $env:TREE_SITTER_LIBDIR = Join-Path $BuildDirectory 'cache'
            # QuickJS treats a Windows absolute path as a module specifier, not a file.
            # Resolve imports from the package and pass a relative grammar path.
            Push-Location $package.FullName
            try { & $generator generate $relative --output (Join-Path $generated 'src') --abi 15 --js-runtime native *> $tmpLog }
            finally { Pop-Location }
        } finally {
            $env:TREE_SITTER_LIBDIR = $previousLibdir
            if (Test-Path -LiteralPath $tmpLog) {
                try { [IO.File]::Move($tmpLog, $log, $true) } catch { }
            }
        }
        if ($LASTEXITCODE) { throw "Grammar generation failed: $log" }
        Grammar-Receipt $generationReceipt $generationKey (Grammar-Files @((Join-Path $generated 'src')) @('.c','.h','.json'))
        $generatedCount++
    }
    $parser = Get-Item -LiteralPath (Join-Path $generated 'src/parser.c')
    $parsers += [pscustomobject]@{File=$parser;ScannerRoot=(Join-Path $package.FullName 'src');CommonRoot=(Join-Path $package.Parent.FullName 'common')}
}
if (-not $parsers.Count) { throw "No grammar parsers found in $sourceRoot" }
$built = @()
if ($IncludeExternal) {
    # Resolve ownership by export, not by repository name. One upstream
    # package can contain both an owned language and a distinct sibling (TSX).
    $externalParsers, $engineParsers = $parsers.Where({
        $_.ScannerRoot.StartsWith($externalRoot + '\', [StringComparison]::OrdinalIgnoreCase)
    }, 'Split')
    $parsers = @($engineParsers) + @($externalParsers)
}
$owned = @()
foreach ($entry in $parsers) {
    $parser = $entry.File
    $match = [regex]::Match([IO.File]::ReadAllText($parser.FullName), 'TSLanguage\s*\*\s*(tree_sitter_([A-Za-z0-9_]+))\s*\(\s*(?:void)?\s*\)')
    if (-not $match.Success) { throw "No exported language function in $($parser.FullName)" }
    $name = $match.Groups[2].Value
    if ($IncludeExternal -and $entry -in $externalParsers) {
        if ($name -in $owned) { continue }
    } else { $owned += $name }
    $binary = Join-Path $destination "libtree-sitter-$name.dll"
    if ($name -in $built) { throw "Multiple selected parsers export $name" }
    $sources = @($parser.FullName)
    foreach ($scanner in 'scanner.c','scanner.cc','scanner.cpp') {
        $file = Join-Path $entry.ScannerRoot $scanner
        if (Test-Path -LiteralPath $file) { $sources += $file }
    }
    $log = Join-Path $destination "$name.build.log"
    $arguments = @('--driver-mode=gcc','-O2','-shared','-fms-runtime-lib=dll',"-Wl,/NODEFAULTLIB:libcmt,/EXPORT:$($match.Groups[1].Value)",
        ('-I' + $parser.DirectoryName), ('-I' + $entry.ScannerRoot), ('-I' + $entry.CommonRoot), '-o', $binary) + $sources
    $compilationInputs=Grammar-Files @($parser.DirectoryName,$entry.ScannerRoot,$entry.CommonRoot) @('.c','.cc','.cpp','.h','.hpp','.inc','.inl')
    $compilationKey=Grammar-Key $compilationInputs ($compileToolchain+$arguments)
    $compilationReceipt=$binary+'.receipt.json'
    if ($Force -or -not (Grammar-Current $compilationReceipt $compilationKey)) {
        Write-Host "Compiling grammar $name..."
        # Readers can retain the current DLL for an entire ingestion. Link in
        # a sibling directory first so a failed compiler leaves it intact.
        $staging = Join-Path $destination ('.link-' + [guid]::NewGuid().ToString('N'))
        [void][IO.Directory]::CreateDirectory($staging)
        $pending = Join-Path $staging ([IO.Path]::GetFileName($binary))
        $arguments[[array]::IndexOf($arguments, '-o') + 1] = $pending
        try {
            & $compiler @arguments *> $log
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $pending)) { throw "Grammar $name failed; compiler output: $log" }
            foreach ($ext in 'lib','exp') {
                $sidecar = [IO.Path]::ChangeExtension($pending, $ext)
                if (Test-Path -LiteralPath $sidecar) {
                    [IO.File]::Move($sidecar, [IO.Path]::ChangeExtension($binary, $ext), $true)
                }
            }
            try { [IO.File]::Move($pending, $binary, $true) }
            catch [IO.IOException], [UnauthorizedAccessException] {
                # Windows allows renaming an image in use even when replacing
                # its contents is denied. Restore it if activation fails.
                $previous = $binary + '.old-' + [guid]::NewGuid().ToString('N')
                [IO.File]::Move($binary, $previous)
                try { [IO.File]::Move($pending, $binary) }
                catch { [IO.File]::Move($previous, $binary); throw }
                try { [IO.File]::Delete($previous) }
                catch { Write-Verbose "Mapped grammar retained at $previous" }
            }
        } finally {
            foreach ($ext in 'dll','lib','exp') { [IO.File]::Delete([IO.Path]::ChangeExtension($pending, $ext)) }
            if (-not [IO.Directory]::GetFileSystemEntries($staging).Length) { [IO.Directory]::Delete($staging) }
        }
        Grammar-Receipt $compilationReceipt $compilationKey @(Get-Item -LiteralPath $binary)
        $compiledCount++
        Write-Host "Built grammar $name"
    } else { $reusedCount++ }
    $built += $name
}
$inventory=Join-Path $destination 'grammars.json'
$manifest=[ordered]@{ source=$sourceRoot; output=$destination; grammars=$built }
if ($IncludeExternal) { $manifest.external = $externalRoot }
$json=$manifest | ConvertTo-Json -Depth 3
if (-not (Test-Path -LiteralPath $inventory) -or [IO.File]::ReadAllText($inventory).Trim() -ne $json.Trim()) {
    [IO.File]::WriteAllText($inventory,$json+"`n")
}
Write-Host "Grammar build: $generatedCount generated, $compiledCount compiled, $reusedCount reused."
