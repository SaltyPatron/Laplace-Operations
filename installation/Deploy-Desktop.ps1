#Requires -Version 7
<# The desktop deployment behind laplace-ops. Setup owns provisioning; this
   workflow converges tuning on the existing installation and records every delivery stage. #>
[CmdletBinding()]
param([string]$SourcePath, [string]$ModularInstallation, [switch]$Plan,
    [string]$Components='all',[switch]$Force,[string]$Package,[switch]$AsIs)
$ErrorActionPreference = 'Stop'
$operations = Split-Path -Parent $PSScriptRoot
. "$operations/laplace.env.ps1"
$source = if ($SourcePath) { [IO.Path]::GetFullPath($SourcePath) } else { Join-Path $env:LAPLACE_SRC 'Laplace' }

# Never from old sources, as deploy.sh: every checkout this builds from (Operations, Native, postgres, Engine, MCP, the
# application) is brought to its upstream first. The desktop built whatever its sibling checkouts held, so a
# Laplace-postgres days behind installed an extension older than the Engine and the application expected. A checkout on
# no branch is an exact revision someone chose and is left as it is; one with changed tracked files, commits of its own,
# or an upstream that cannot be fetched stops the deployment before anything is built. -AsIs deploys what is here.
if (-not $Plan -and -not $Package -and -not $AsIs -and -not $env:LAPLACE_DEPLOY_CURRENT) {
    $moved = $false
    $checkouts = [ordered]@{ 'Laplace-Operations'=$operations; 'Laplace'=$source }
    foreach ($name in 'Laplace-Native','Laplace-postgres','Laplace-Engine','Laplace-MCP','Laplace-UCI') { $checkouts[$name] = Join-Path $env:LAPLACE_SRC $name }
    $uiCheckout = Join-Path $env:LAPLACE_SRC 'Laplace-UI'
    if (Test-Path -LiteralPath $uiCheckout) { $checkouts['Laplace-UI'] = $uiCheckout }
    foreach ($entry in $checkouts.GetEnumerator()) {
        $name = $entry.Key; $path = $entry.Value
        if (-not (Test-Path -LiteralPath (Join-Path $path '.git'))) { throw "$path is not a git checkout: nothing says what revision it is (-AsIs deploys it anyway)" }
        $git = @('-c',"safe.directory=$path",'-C',$path)
        $branch = & git @git symbolic-ref -q --short HEAD
        if ($LASTEXITCODE) { Write-Host "  ${name}: at $((& git @git rev-parse --short=12 HEAD)), on no branch: an exact revision, left as it is"; continue }
        $null = & git @git rev-parse -q --verify '@{upstream}' 2>$null
        if ($LASTEXITCODE) { throw "${path}: $branch follows no upstream (-AsIs deploys it anyway)" }
        $changed = @(& git @git status --porcelain --untracked-files=no)
        if ($changed.Count) { throw "$path has changed files:`n$($changed | Select-Object -First 10 | Out-String)commit or drop them, or deploy -AsIs" }
        $was = (& git @git rev-parse HEAD).Trim()
        & git @git fetch -q; if ($LASTEXITCODE) { throw "${path}: its upstream could not be fetched, so whether it is current is not known (-AsIs deploys it anyway)" }
        & git @git merge -q --ff-only '@{upstream}'; if ($LASTEXITCODE) { throw "${path}: $branch has commits its upstream does not (-AsIs deploys it anyway)" }
        $now = (& git @git rev-parse HEAD).Trim()
        if ($was -eq $now) { Write-Host "  ${name}: at its upstream, $($now.Substring(0,12)) ($branch)" }
        else { Write-Host "  ${name}: brought from $($was.Substring(0,12)) to $($now.Substring(0,12)) ($branch)"; if ($name -eq 'Laplace-Operations') { $moved = $true } }
    }
    if ($moved) {
        Write-Host '  this script changed: running what arrived'
        $env:LAPLACE_DEPLOY_CURRENT = '1'
        # Arguments spelled out: splatting the bound parameters into a native pwsh call passes an empty string as a
        # bare "-Name:" token, which shifts every argument after it.
        $again = @()
        foreach ($entry in $PSBoundParameters.GetEnumerator()) {
            if ($entry.Value -is [System.Management.Automation.SwitchParameter]) { if ($entry.Value.IsPresent) { $again += ('-' + $entry.Key) } }
            elseif ("$($entry.Value)") { $again += ('-' + $entry.Key); $again += [string]$entry.Value }
        }
        & pwsh -NoProfile -File $PSCommandPath @again
        exit $LASTEXITCODE
    }
} elseif ($AsIs) { Write-Host '  deploying what is here, not checked against any upstream (-AsIs)' }
$installation = $env:LAPLACE_IIS_INSTALLATION
. "$PSScriptRoot/desktop-clients.ps1"
if (-not $ModularInstallation) { $ModularInstallation=Join-Path $PSScriptRoot ($env:COMPUTERNAME.ToLowerInvariant()+'-modular-client.json') }
$selected=[Collections.Generic.HashSet[string]]::new([string[]]$Components.Split(','),[StringComparer]::Ordinal)
if($Package){
    if($Components -ne 'all' -or $Force){throw 'A prepared package is already composed; do not combine -Package with -Components or -Force.'}
    $Package=[IO.Path]::GetFullPath($Package)
    $selected=[Collections.Generic.HashSet[string]]::new([string[]]@('api','cli','uci','web'),[StringComparer]::Ordinal)
}
# An Engine release changes the client plus every IIS host that loads the
# ABI. It does not select PostgreSQL tuning or an extension rebuild.
if ($selected.Remove('engine')) {
    foreach ($name in 'modular','api','cli','uci','migrations') { $null=$selected.Add($name) }
}
$valid=@('all','modular','modular-web','native','postgres','api','cli','uci','migrations','web')
if(@($selected | Where-Object {$_ -notin $valid}).Count){throw "Unknown component selection: $Components"}
if($selected.Contains('modular-web')){throw 'modular-web (Laplace-MCP/web) is retired; deploy the unified product UI with -Components web (or all).'}
if($selected.Contains('all')){foreach($name in $valid | Where-Object {$_ -notin @('all','modular-web')}){$null=$selected.Add($name)};$null=$selected.Remove('all')}
if($selected.Contains('native')){foreach($name in $valid | Where-Object {$_ -notin @('all','modular-web')}){$null=$selected.Add($name)}}
if($selected.Contains('postgres')){foreach($name in 'modular','native','api','cli','uci','migrations','web'){$null=$selected.Add($name)}}
if($selected.Contains('api')){$null=$selected.Add('web')}
$mono=@($selected | Where-Object {$_ -notin @('modular','modular-web')} | Sort-Object)
$modular=if($selected.Contains('modular')){Get-DesktopClientDeclaration $ModularInstallation}else{$null}
$scope=if($modular){if($mono.Count){'all'}else{'modular'}}else{'monorepo'}
$steps=@()
$hostOperator="installation/$($env:COMPUTERNAME.ToLowerInvariant())-operator.json"
$opsEnv=@('Laplace-Operations:laplace.env','Laplace-Operations:laplace.env.ps1')
$packageInputs=$opsEnv+@('Laplace-Operations:package.ps1','Laplace-Operations:installation/source_revision.py','Laplace-Operations:toolchain')
$clientInputs=$packageInputs+@('Laplace-Operations:installation/windows_packages.py','Laplace-Operations:installation/artifact_store.py','Laplace-Operations:installation/client.py')
if($selected.Contains('postgres')){
    $steps+=@{name='Apply and verify PostgreSQL tuning';script="$operations/tune-pg.ps1";arguments=@();inputs=$opsEnv+@('Laplace-Operations:tune-pg.ps1','Laplace-Operations:installation/gin-pending-list-limit',"Laplace-Operations:$hostOperator",'Salty-Suite')}
    $steps+=@{name='Build and install Laplace PostgreSQL extension';script="$operations/build.ps1";arguments=@('install','-ExtensionOnly');inputs=$packageInputs+@('Laplace-Native','Laplace-postgres','Laplace-Engine','Laplace-Operations:build.ps1','Laplace-Operations:native-package.ps1')}
    $steps+=@{name='Reset PostgreSQL extension paths and rebind functions';script="$PSScriptRoot/Reset-PgExtensionPaths.ps1";arguments=@();inputs=$opsEnv+@('Laplace-Native','Laplace-postgres','Laplace-Operations:installation/Reset-PgExtensionPaths.ps1','Laplace-Operations:installation/rebind-current.sql',"Laplace-Operations:$hostOperator")}
}
if($selected.Contains('modular')){
    $arguments=@('-Installation',$ModularInstallation,'-ConfigureDatabase');if($Force){$arguments+='-Force'}
    $steps+=@{name='Package modular Native, Engine and MCP; update installed client';script="$PSScriptRoot/install-windows-client.ps1";arguments=$arguments;selection='modular';inputs=$clientInputs+@('Laplace-Native','Laplace-postgres','Laplace-Engine','Laplace-MCP','Laplace-Operations:installation/install-windows-client.ps1','Laplace-Operations:installation/package-windows-client.py','Laplace-Operations:installation/install-client.py','Laplace-Operations:installation/storage.ps1','Laplace-Operations:installation/desktop-clients.ps1')}
}
if($selected.Contains('modular')){
    # Refresh a restored catalog before IIS applies its grants or activates
    # any reader, including when the modular package was already installed.
    # Fingerprint the same schema selected by -SourcePath, independently of the native package.
    $schema = Join-Path $source 'db/schema'
    $schemaInputs = @('Laplace:db/schema/10_substrate.sql','Laplace:db/schema/20_substrate_grants.sql')
    foreach($inputFile in $schemaInputs){
        $path=Join-Path $source ($inputFile -split ':',2)[1]
        if(-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -eq 0){
            throw "Missing substrate SQL before deployment: $path"
        }
    }
    $steps+=@{name='Migrate the installed modular substrate, select server-local caches and grant its readers';command='python';arguments=@('-B',"$PSScriptRoot/deploy-client.py",'--configuration',$modular.operator_client.configuration,'--schema',$schema,'--psql',(Join-Path $env:LAPLACE_PG_DIR 'bin/psql.exe'));selection='modular';reconcile=$true;inputs=$schemaInputs+@('Laplace-Native','Laplace-postgres','Laplace-Engine','Laplace-MCP','Laplace-Operations:installation/deploy-client.py','Laplace-Operations:installation/client.py','Laplace-Operations:installation/database.py')}
}
if($mono.Count){
    if($Package){
        $steps+=@{name='Activate verified prepared IIS package';script="$source/deploy/windows/Publish-IisRuntime.ps1";arguments=@('-Package',$Package)}
    }else{
        $arguments=@('-Publish','-ComponentSelection',($mono -join ','))
        if($Force){$arguments+='-Force'}
        $iisInputs = $clientInputs+@('Laplace:app','Laplace:db','Laplace:web','Laplace:deploy/windows','Laplace:scripts/windows-components.py','Laplace:scripts/documentation.py','Laplace:scripts/web-artifact.py','Laplace:.github/actions/documentation/action.yml','Laplace-Native','Laplace-postgres','Laplace-Engine')
        if (Test-Path -LiteralPath (Join-Path $env:LAPLACE_SRC 'Laplace-UI/package.json')) { $iisInputs += 'Laplace-UI' }
        $steps+=@{name='Build selected components, compose and activate IIS';script="$source/deploy/windows/Build-IisPackage.ps1";arguments=$arguments;component_receipt=$true;selection='iis';inputs=$iisInputs}
    }
}
if($selected.Contains('uci')){
    $steps+=@{name='Publish the desktop UCI connector and bind its engine to the selected local substrate';script="$PSScriptRoot/desktop-uci.ps1";arguments=@('-IisInstallation',$installation,'-Publish');inputs=$opsEnv+@('Laplace:app','Laplace-UCI','Laplace-Operations:installation/desktop-uci.ps1','Laplace-Operations:installation/storage.ps1','Laplace-Operations:development')}
}
$steps+=@{name='Verify selected installed components';script="$PSScriptRoot/Verify-DesktopDatabases.ps1";arguments=@('-ModularInstallation',$ModularInstallation,'-Scope',$scope,'-SourcePath',$source)}
Write-Host 'Laplace desktop deployment' -ForegroundColor Cyan
Write-Host "Source: $source"
Write-Host "Installation: $installation"
Write-Host ('Components: '+(@($selected | Sort-Object) -join ', '))
if ($Plan) {
    for ($i=0; $i -lt $steps.Count; $i++) {
        Write-Host "[$($i+1)/$($steps.Count)] $($steps[$i].name)"
        $invocation=if($steps[$i].command){'"'+$steps[$i].command+'"'}else{'pwsh -NoProfile -File "'+$steps[$i].script+'"'}
        Write-Host ('  '+$invocation+' '+($steps[$i].arguments -join ' '))
        if ($steps[$i].inputs) { Write-Host ('  Inputs: '+($steps[$i].inputs -join ', ')) }
        if ($steps[$i].reconcile) { Write-Host '  Reconcile database even when package inputs match.' }
        if ($steps[$i].component_receipt -and $selected.Contains('migrations')) {
            Write-Host '  Reconcile application and substrate from installed migrations if the IIS package is unchanged.'
        }
    }
    Write-Host 'Plan only. Installation access and live checks have not run.'
    exit 0
}

# A step's result is identified by the content of exactly what it reads: for each declared input, a whole
# checkout ('Laplace-Native') or a path in one ('Laplace-Operations:tune-pg.ps1'), the committed tree of that
# path, any uncommitted change under it, and any untracked file there; plus the step's arguments and name. A
# change elsewhere in the same repository does not rerun the step. -Force runs every step. The installation's
# verification has no declared inputs and always runs, so a skipped step's output is still checked.
function Get-StepDigest($step) {
    $parts = [Collections.Generic.List[string]]::new()
    if ($step.selection -eq 'iis') { $parts.Add("native-reader=$env:LAPLACE_IIS_READER") }
    $parts.Add("step=$($step.name)"); $parts.Add("arguments=$($step.arguments -join "`u{1f}")")
    foreach ($declared in $step.inputs) {
        $repo, $relative = $declared -split ':', 2
        $path = switch ($repo) { 'Laplace-Operations' { $operations } 'Laplace' { $source } default { Join-Path $env:LAPLACE_SRC $repo } }
        $git = @('-c',"safe.directory=$path",'-C',$path)
        $spec = if ($relative) { $relative } else { '.' }
        $others = @(& git @git -c core.quotepath=false ls-files --others --exclude-standard -- $spec 2>$null)
        if ($LASTEXITCODE) { return $null }
        $tree = (& git @git rev-parse --verify "HEAD:$($relative)" 2>$null)
        if ($LASTEXITCODE) {
            # A newly declared build input can exist only in the worktree.
            if (-not $others.Count) { return $null }
            $tree = 'untracked'
        }
        $parts.Add("$declared=$("$tree".Trim())")
        $diff = (& git @git diff HEAD --no-ext-diff --binary -- $spec 2>$null) -join "`n"
        if ($LASTEXITCODE) { return $null }
        if ($diff) { $parts.Add("$declared-uncommitted=$diff") }
        foreach ($file in $others) {
            $full = Join-Path $path $file
            if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { return $null }
            $parts.Add("$declared-untracked=$file=$((Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash)")
        }
    }
    $bytes = [Text.Encoding]::UTF8.GetBytes(($parts -join "`n"))
    return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
}
function Get-StepSelection([string]$Name) {
    if ($Name -eq 'iis') {
        $web = Join-Path $config.directory 'web'
        $active = Get-Content -LiteralPath (Join-Path $web 'active.json') -Raw -ErrorAction Stop | ConvertFrom-Json
        if ($active.revision -cnotmatch '^[a-f0-9]{7,64}$') { throw 'Invalid IIS selection' }
        $release = Join-Path $web "releases/$($active.revision)"
        $webConfig = Join-Path $web 'web.config'
        [xml]$xml = Get-Content -LiteralPath $webConfig -Raw -ErrorAction Stop
        $worker = $xml.configuration.'system.webServer'.aspNetCore
        $reader = @($worker.environmentVariables.environmentVariable | Where-Object name -eq 'LAPLACE_MCP_EXE')
        if ($env:LAPLACE_IIS_READER -and ($reader.Count -ne 1 -or $reader[0].value -ine $env:LAPLACE_IIS_READER)) {
            throw 'IIS native reader differs from the selected modular package'
        }
        if ($env:LAPLACE_IIS_READER) {
            $modularImage = Join-Path (Split-Path -Parent $env:LAPLACE_IIS_READER) 'laplace_engine_abi.dll'
            $apiImage = Join-Path $release 'laplace_engine_abi.dll'
            if ((Get-FileHash -LiteralPath $modularImage).Hash -ne (Get-FileHash -LiteralPath $apiImage).Hash) {
                throw 'IIS and the selected modular MCP client load different Engine images'
            }
        }
        $runtime = @($worker.environmentVariables.environmentVariable | Where-Object name -eq 'LAPLACE_CONFIG')
        if ($runtime.Count -ne 1 -or $worker.processPath -ine ".\releases\$($active.revision)\Laplace.Endpoints.OpenAICompat.exe") {
            throw 'IIS worker selection differs from active.json'
        }
        $file = [IO.Path]::GetFullPath($runtime[0].value)
        if ([IO.Path]::GetDirectoryName($file) -ine [IO.Path]::GetFullPath((Join-Path $config.directory 'state')) -or
            [IO.Path]::GetFileName($file) -cnotmatch '^runtime-[a-f0-9]{64}\.json$') { throw 'Unexpected IIS runtime configuration' }
        $files = @((Join-Path $release 'iis-package.json'), $webConfig, $file)
    } elseif ($Name -eq 'modular') {
        $installed = Get-Content -LiteralPath $modular.installed_config -Raw -ErrorAction Stop | ConvertFrom-Json
        $release = [IO.Path]::GetFullPath($installed.release)
        if ([IO.Path]::GetDirectoryName($release) -ine [IO.Path]::GetFullPath((Join-Path $modular.prefix 'releases'))) { throw 'Invalid modular selection' }
        $bin = Join-Path $env:LOCALAPPDATA 'Laplace/bin'
        $files = @((Join-Path $release 'package.json'), $modular.installed_config, $modular.operator_client.configuration,
                   (Join-Path $bin 'laplace.cmd'), (Join-Path $bin 'laplace-ops.cmd'))
        if ($modular.mcp) { $files += Join-Path $bin 'lpm.cmd' }
    } else { throw "Unknown delivery selection $Name" }
    $hashes = (Get-FileHash -LiteralPath $files -Algorithm SHA256 -ErrorAction Stop).Hash
    return "$release|$($hashes -join '|')"
}
$digestsPath = Join-Path $env:LAPLACE_WORK 'operations/desktop-step-digests.json'
$digests = @{}
if (Test-Path -LiteralPath $digestsPath) { (Get-Content -LiteralPath $digestsPath -Raw | ConvertFrom-Json -AsHashtable).GetEnumerator() | ForEach-Object { $digests[$_.Key] = $_.Value } }

$receiptPath = $null
$result = [ordered]@{
    operation='deploy'; target='desktop'; source=$source
    identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
    started_utc=[DateTime]::UtcNow.ToString('o'); status='failed'; steps=@()
    selected_components=@($selected | Sort-Object)
}
$warnings = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$record = $null
. "$PSScriptRoot/storage.ps1"
$storageOperation=Enter-DesktopStorageOperation
try {
    if ($mono.Count -and -not (Test-Path -LiteralPath "$source/deploy/windows/Build-IisPackage.ps1" -PathType Leaf)) {
        throw "SourcePath does not name the Laplace application checkout: $source"
    }
    if ($mono.Count -and -not $installation) {
        throw 'No IIS installation is declared. Run host setup first; setup.ps1 prepares development inputs and Install-IisRuntime.ps1 installs IIS.'
    }
    if($mono.Count){
    . "$source/deploy/windows/iis-runtime.ps1"
    try { $config = Read-IisInstallation $installation }
    catch [UnauthorizedAccessException] {
        throw "Cannot read $installation as $($result.identity). Run this command as the enrolled Windows operator. Host setup owns directory permissions; publication does not change account identities or ACLs."
    }
    $result.origin = $config.origin
    $revision = & git -c "safe.directory=$source" -C $source rev-parse HEAD
    if ($LASTEXITCODE) { throw 'Cannot identify the application source revision.' }
    $result.source_revision = "$revision".Trim()
    if($Package){
        $manifest=Test-IisPackage $Package
        $result.controller_revision=$result.source_revision
        $result.source_revision=$manifest.source_revision
        $result.prepared_package=$Package
    }
    $dirty = @(& git -c "safe.directory=$source" -C $source status --porcelain --untracked-files=no)
    if ($LASTEXITCODE) { throw 'Cannot inspect application source changes.' }
    $result.modified_source = $dirty
    if ($dirty.Count -and -not $Package) { Write-Host "Including $($dirty.Count) modified tracked files; the published package will have its own content hash." -ForegroundColor Yellow }
    }else{
        $result.installation=$modular.prefix
        $result.operations_revision=(& git -C $operations rev-parse HEAD).Trim()
    }

    # Load the declared toolchain rather than reconstructing a developer PATH.
    $developerShell = if ($env:LAPLACE_DEVSHELL) { $env:LAPLACE_DEVSHELL } else { "$operations/toolchain/windows/devshell.ps1" }
    if(-not $Package){. $developerShell}
    $tools=@('pwsh','git')
    if(-not $Package){
        $tools+='python'
        if($selected.Contains('modular') -or @($mono | Where-Object {$_ -ne 'web'}).Count){$tools+=@('cmake','ninja','icx')}
        if(@($mono | Where-Object {$_ -in @('api','cli','uci','migrations')}).Count){$tools+='dotnet'}
        if($selected.Contains('web')){$tools+=@('node','npm')}
    }
    $missing = @($tools | Select-Object -Unique | Where-Object { -not (Get-Command $_ -ErrorAction SilentlyContinue) })
    if ($missing.Count) {
        throw "Developer setup is incomplete: $($missing -join ', '). Use setup.ps1 packages report; laplace-ops prepare owns locked development inputs."
    }
    $run = Join-Path $env:LAPLACE_WORK ('operations/desktop-deploy-'+[DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ'))
    $null = New-Item -ItemType Directory -Path $run
    $receiptPath = Join-Path $run 'receipt.json'
    for ($i=0; $i -lt $steps.Count; $i++) {
        $step = $steps[$i]
        if ($step.selection -eq 'iis' -or $step.script -like '*/Publish-IisRuntime.ps1') {
            $client = Get-DesktopClientDeclaration $ModularInstallation
            if ($client.mcp) { $env:LAPLACE_IIS_READER = Get-DesktopReaderBinary $client }
        }
        $log = Join-Path $run ('{0:D2}.log' -f ($i+1))
        $record = [ordered]@{name=$step.name; status='running'; started_utc=[DateTime]::UtcNow.ToString('o'); log=$log; exit_code=$null}
        $result.steps += $record
        Write-Host "`n[$($i+1)/$($steps.Count)] $($step.name)" -ForegroundColor Cyan
        $digest = if ($step.inputs -and -not $Force -and -not $Package) { Get-StepDigest $step } else { $null }
        $record.inputs_digest = $digest
        # A file digest can establish package reuse but cannot establish
        # the state of a restored database, grants or server cache settings.
        $unchanged = -not $step.reconcile -and $digest -and $digests[$step.name] -eq $digest
        $selectionKey = "selection:$($step.name)"
        if ($unchanged -and $step.selection) {
            try { $unchanged = $digests[$selectionKey] -ceq (Get-StepSelection $step.selection) }
            catch { $unchanged = $false }
        }
        if ($unchanged -and $step.component_receipt -and $selected.Contains('migrations')) {
            $clock=[Diagnostics.Stopwatch]::StartNew()
            $record.package='unchanged'
            $record.databases=@()
            foreach ($database in 'application','substrate') {
                & pwsh -NoProfile -File "$source/deploy/windows/Invoke-IisDatabase.ps1" -Installation $installation -Database $database -Operation migrate 2>&1 |
                    Tee-Object -FilePath $log -Append | Out-Host
                $record.exit_code=$LASTEXITCODE
                $record.finished_utc=[DateTime]::UtcNow.ToString('o')
                $record.seconds=[math]::Round($clock.Elapsed.TotalSeconds,2)
                if ($record.exit_code) {
                    $record.status='failed'
                    throw "Installed $database migration failed. Log: $log"
                }
                $record.databases+=$database
            }
            $record.status='passed'
            Write-Host "Unchanged IIS package. Reconciled $($record.databases -join ' and ') in $($record.seconds)s."
            continue
        }
        if ($unchanged) {
            $record.status = 'unchanged'; $record.finished_utc = [DateTime]::UtcNow.ToString('o'); $record.seconds = 0; $record.exit_code = 0
            Write-Host "Unchanged inputs ($($digest.Substring(0,12))): already produced; not run." -ForegroundColor Green
            continue
        }
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $script = $step.script
        $executable=if($step.command){$step.command}else{'pwsh'}
        $stepArguments = $step.arguments
        if($step.component_receipt){$stepArguments+=@('-Receipt',(Join-Path $run 'components.json'))}
        if(-not $step.command){$stepArguments=@('-NoProfile','-File',$script)+$stepArguments}
        & $executable @stepArguments 2>&1 |
            ForEach-Object {
                $line = "$_"
                if ($line -match '(?i)\bwarning (?:CS|CA)\d+\b|^npm warn\b|^WARNING:') { $null = $warnings.Add($line) }
                $_
            } | Tee-Object -FilePath $log | Out-Host
        $exitCode = $LASTEXITCODE
        $clock.Stop()
        $record.finished_utc = [DateTime]::UtcNow.ToString('o')
        $record.seconds = [math]::Round($clock.Elapsed.TotalSeconds,2)
        $record.exit_code = $exitCode
        if ($exitCode -ne 0) {
            $record.status = 'failed'
            throw "$($step.name) failed (exit $exitCode). Log: $log"
        }
        $record.status = 'passed'
        if ($step.selection) { $digests[$selectionKey] = Get-StepSelection $step.selection }
        if ($digest) {
            $digests[$step.name] = $digest
        } else {
            $digests.Remove($step.name)
        }
        if ($step.inputs) {
            $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $digestsPath)
            $digests | ConvertTo-Json | Set-Content -LiteralPath "$digestsPath.new"
            Move-Item -LiteralPath "$digestsPath.new" -Destination $digestsPath -Force
        }
        Write-Host "Completed in $($record.seconds)s." -ForegroundColor Green
    }
    if($mono.Count){
        $active = Get-Content -LiteralPath (Join-Path $config.directory 'web/active.json') -Raw | ConvertFrom-Json
        $result.release = $active.revision
    }
    $componentReceipt=Join-Path $run 'components.json'
    if(Test-Path -LiteralPath $componentReceipt){$result.components=Get-Content -LiteralPath $componentReceipt -Raw | ConvertFrom-Json}
    if($selected.Contains('modular')){
    $result.modular_clients=Get-DesktopClientState -Declaration $modular
    Write-DesktopClientState $result.modular_clients
    $result.status = switch ($result.modular_clients.status) {
        'current' {'passed'}
        # Candidate initialization and a real native tool call already qualified
        # the selected MCP. Existing stdio conversations retain their own release
        # for their lifetime; they do not require another build or failed deploy.
        'reconnect_required' {'passed'}
        default { throw 'Cannot verify running modular clients; inspect modular_clients in the receipt.' }
    }
    }else{$result.status='passed'}
} catch {
    $result.error = $_.Exception.Message
    if ($record -and $record.status -eq 'running') {
        $clock.Stop()
        $record.status = 'failed'
        $record.finished_utc = [DateTime]::UtcNow.ToString('o')
        $record.seconds = [math]::Round($clock.Elapsed.TotalSeconds,2)
    }
    Write-Host "`nDesktop deployment failed: $($result.error)" -ForegroundColor Red
    if ($receiptPath) { Write-Host 'Deployment has not passed all stages. See the receipt for completed and failed work.' }
    else { Write-Host 'Preflight failed; no build, publication or migration stages ran.' }
} finally {
    try {
        $cleanup=Exit-DesktopStorageOperation -Operation $storageOperation -Modular (Get-DesktopClientDeclaration $ModularInstallation) -Iis $config -PassThru
        if($cleanup){$result.cleanup=@{status=$cleanup.status;receipt=$cleanup.receipt;removed=$cleanup.removed.Count}}
    }
    catch {
        $result.cleanup_error=$_.Exception.Message
        $result.status='failed'
        Write-Host "Desktop cleanup failed: $($result.cleanup_error). Run laplace-ops clean; do not rebuild installed components." -ForegroundColor Red
    }
    $result.finished_utc = [DateTime]::UtcNow.ToString('o')
    $result.warnings = @($warnings | Sort-Object)
    if ($receiptPath) {
        $result | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $receiptPath
        Write-Host "Deployment receipt: $receiptPath"
    }
}
if ($result.status -ne 'passed') { exit 1 }
if($mono.Count){
    Write-Host "`nDesktop deployment complete: $($result.origin)" -ForegroundColor Green
    Write-Host "Release: $($result.release)"
    Write-Host "Source: $($result.source_revision)"
}else{Write-Host "`nModular desktop deployment complete: $($result.installation)" -ForegroundColor Green}
Write-Host "$($warnings.Count) distinct warning lines recorded; full output is retained in the stage logs."
exit 0
