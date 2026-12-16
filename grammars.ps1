#Requires -Version 7
[CmdletBinding()]
param(
    [ValidateSet('fetch','status','list')][string]$Operation = 'status',
    [Parameter(Mandatory)][string]$Directory,
    [string]$LaplaceRoot,
    [string]$EngineRoot,
    [string]$Manifest = "$PSScriptRoot/grammars.lock.tsv",
    [ValidateRange(1,16)][int]$Parallelism = 4
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($Directory)
$rows = @(Import-Csv -LiteralPath $Manifest -Delimiter "`t")
$required = @()
if ($LaplaceRoot) {
    $cmake = Get-Content -LiteralPath (Join-Path $LaplaceRoot 'engine/core/grammars/CMakeLists.txt') -Raw
    $required = @([regex]::Matches($cmake, '\$\{_TSG\}/([^/"\s]+)') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
    if (-not $required.Count) { throw 'The selected Laplace source declares no external grammars.' }
}
if ($EngineRoot) {
    $engine = [IO.Path]::GetFullPath($EngineRoot)
    $languages = @()
    $grammarAliases = @{}
    foreach ($alias in Import-Csv -LiteralPath (Join-Path $engine 'grammar-sources.tsv') -Delimiter "`t") {
        if ($grammarAliases.ContainsKey($alias.grammar)) { throw "Duplicate grammar alias: $($alias.grammar)" }
        $grammarAliases[$alias.grammar] = $alias.source
    }
    foreach ($file in Get-ChildItem -LiteralPath (Join-Path $engine 'recipes') -Recurse -File | Where-Object { $_.Extension -in '.recipe','.format' }) {
        $languages += @(Select-String -LiteralPath $file.FullName -Pattern '^\s*grammar\s+([A-Za-z0-9_-]+)\s*(?:#.*)?$' | ForEach-Object { $_.Matches[0].Groups[1].Value })
    }
    foreach ($language in $languages | Sort-Object -Unique) {
        $derivation = Join-Path $engine "recipes/formats/grammars/$language/derivation.json"
        if (Test-Path -LiteralPath $derivation) {
            $specification = Get-Content -LiteralPath $derivation -Raw | ConvertFrom-Json
            $locked = @($rows | Where-Object name -eq $specification.source)
            if ($locked.Count -ne 1 -or $locked[0].origin -ne $specification.origin -or $locked[0].commit -ne $specification.commit) {
                throw "Grammar derivation differs from the dependency lock: $derivation"
            }
            $required += $specification.source
            continue
        }
        # Text/layout/media and the current PGN provider are native Engine grammars.
        if ($language -in 'text','layout','pgn','audio','image','video','git','pdfium' -or (Test-Path -LiteralPath (Join-Path $engine "recipes/formats/grammars/$language/grammar.js"))) { continue }
        $name = if ($grammarAliases.ContainsKey($language)) { $grammarAliases[$language] } else { 'tree-sitter-' + $language }
        $required += $name
    }
}
if ($LaplaceRoot -or $EngineRoot) {
    $required = @($required | Sort-Object -Unique)
    foreach ($name in $required) { if ($name -notin $rows.name) { throw "No locked grammar revision for $name" } }
    $rows = @($rows | Where-Object name -in $required)
}
$names = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
foreach ($row in $rows) {
    $origin = [uri]$row.origin
    if ($row.name -notmatch '^[A-Za-z0-9_-]+$' -or $row.commit -notmatch '^[a-f0-9]{40}$' -or
        $origin.Scheme -ne 'https' -or $origin.UserInfo -or -not $names.Add($row.name)) { throw 'Invalid or duplicate locked grammar record.' }
}
if ($Operation -eq 'list') {
    [pscustomobject]@{directory=$root; selected=$rows.Count; grammars=$rows} | ConvertTo-Json -Depth 5
    return
}
if ($Operation -eq 'fetch') { [void](New-Item -ItemType Directory -Path $root -Force) }
$results = @($rows | ForEach-Object -ThrottleLimit $Parallelism -Parallel {
    $ErrorActionPreference = 'Stop'
    $row = $_; $path = [IO.Path]::Combine($using:root, $row.name); $lock = $null
    function Invoke-GrammarGit([string[]]$Arguments) {
        $result = & git -c "safe.directory=$($path.Replace('\','/'))" -c core.excludesFile= @Arguments 2>&1
        if ($LASTEXITCODE -ne 0) { throw "git failed for $($row.name): $($result -join ' ')" }
        ($result -join "`n").Trim()
    }
    try {
        $export = Join-Path $path '.laplace-source.json'
        if (-not (Test-Path -LiteralPath (Join-Path $path '.git')) -and (Test-Path -LiteralPath $export)) {
            $receipt = Get-Content -LiteralPath $export -Raw | ConvertFrom-Json
            if ($receipt.origin -ne $row.origin -or $receipt.commit -ne $row.commit -or -not $receipt.files.Count) {
                throw "Export differs from the dependency lock: $path"
            }
            $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
            foreach ($entry in $receipt.files) {
                $file = [IO.Path]::GetFullPath((Join-Path $path $entry.path))
                if (-not $file.StartsWith($path + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or
                    -not $seen.Add($file) -or $entry.sha -notmatch '^[a-f0-9]{40}$') { throw "Invalid export file: $file" }
                $bytes = [IO.File]::ReadAllBytes($file)
                $header = [Text.Encoding]::ASCII.GetBytes("blob $($bytes.Length)" + [char]0)
                $actual = [Convert]::ToHexString([Security.Cryptography.SHA1]::HashData([byte[]]($header + $bytes))).ToLowerInvariant()
                if ($actual -ne $entry.sha) { throw "Export blob differs: $file" }
            }
            [pscustomobject]@{name=$row.name; commit=$row.commit; verified=$true; source='verified-export'}
            return
        }
        if ($using:Operation -eq 'fetch') {
            $lock = [IO.File]::Open([IO.Path]::Combine($using:root, ".$($row.name).lock"), 'OpenOrCreate', 'ReadWrite', 'None')
            if (-not (Test-Path -LiteralPath $path)) { [void](New-Item -ItemType Directory -Path $path) }
            if (-not (Test-Path -LiteralPath (Join-Path $path '.git'))) {
                if (@(Get-ChildItem -LiteralPath $path -Force).Count) { throw "Refusing to adopt nonempty directory: $path" }
                $null = Invoke-GrammarGit @('init','--quiet',$path)
                $null = Invoke-GrammarGit @('-C',$path,'remote','add','origin',$row.origin)
            }
            if ((Invoke-GrammarGit @('-C',$path,'remote','get-url','origin')) -ne $row.origin) { throw "Origin differs: $path" }
            if (Invoke-GrammarGit @('-C',$path,'status','--porcelain')) { throw "Uncommitted files in $path; no source changed." }
            $head = & git -c "safe.directory=$($path.Replace('\','/'))" -c core.excludesFile= -C $path rev-parse --verify HEAD 2>$null
            if ($LASTEXITCODE -ne 0 -or $head -ne $row.commit) {
                $null = Invoke-GrammarGit @('-C',$path,'fetch','--quiet','--depth','1','origin',$row.commit)
                $null = Invoke-GrammarGit @('-C',$path,'checkout','--quiet','--detach',$row.commit)
            }
        }
        $head = Invoke-GrammarGit @('-C',$path,'rev-parse','HEAD')
        if ($head -ne $row.commit -or (Invoke-GrammarGit @('-C',$path,'status','--porcelain'))) { throw "Source differs from locked revision: $path" }
        [pscustomobject]@{name=$row.name; commit=$head; verified=$true}
    } catch { [pscustomobject]@{name=$row.name; verified=$false; error=$_.Exception.Message} }
    finally { if ($lock) { $lock.Dispose() } }
})
$failed = @($results | Where-Object { -not $_.verified })
[ordered]@{directory=$root; manifest_sha256=(Get-FileHash -LiteralPath $Manifest -Algorithm SHA256).Hash.ToLowerInvariant(); selected=$rows.Count; verified=$results.Count-$failed.Count; failures=$failed} | ConvertTo-Json -Depth 4
if ($failed.Count) { exit 1 }
