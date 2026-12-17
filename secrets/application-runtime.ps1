#Requires -Version 7
[CmdletBinding()]
param(
    [ValidateSet('prepare','activate','verify','resources','resources-check')][string]$Phase = 'prepare',
    [string]$Target = 'production',
    [string]$Installation = "$PSScriptRoot/application-runtime-installation.json"
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/process.ps1"
. "$PSScriptRoot/../installation/runtime-source.ps1"
function Sh([string]$Value) { "'" + $Value.Replace("'", "'\''") + "'" }
function Get-ApplicationRuntimeFiles {
    param([string]$Repository, [ValidateSet('prepare','activate','resources')] [string]$Phase)
    foreach ($name in 'application-runtime.py','database-sync.py') {
        Get-LaplaceRuntimeSource -Name $name -Repository $Repository
    }
    if ($Phase -eq 'resources') {
        (Get-Item -LiteralPath "$PSScriptRoot/../tune-pg.sh" -ErrorAction Stop).FullName
    }
}
function New-ApplicationRuntimeVerification($Configuration,[string]$Repository,[ValidateSet('verify','resources-check')][string]$ReadbackPhase='verify'){
    # Verification executes the canonical owner's readback in memory. It does
    # not install scripts, create remote scratch, or replace serving artifacts.
    $owner=Get-LaplaceRuntimeSource -Name application-runtime.py -Repository $Repository
    if($Configuration.host -notmatch '^[a-zA-Z0-9._-]+$'){throw 'Invalid runtime verification host.'}
    $loader='import io,json,sys; p=json.load(sys.stdin); sys.stdin=io.StringIO(json.dumps(p["configuration"])); ns={"__name__":"laplace_runtime_readback","__file__":"<laplace-runtime-verification>"}; exec(compile(p["source"],ns["__file__"],"exec"),ns); ns["main"](["--phase",p["phase"],"--stdout-only"],resource_tuner=p["tuner"])'
    $tuner=if($ReadbackPhase -eq 'resources-check'){[IO.File]::ReadAllText((Join-Path $PSScriptRoot '../tune-pg.sh'))}else{$null}
    @{arguments=@('sudo','-n','python3','-c',$loader);payload=(@{source=[IO.File]::ReadAllText($owner);configuration=$Configuration;phase=$ReadbackPhase;tuner=$tuner}|ConvertTo-Json -Depth 20 -Compress)}
}
if($MyInvocation.InvocationName -eq '.'){return}
$targets = Get-Content -LiteralPath $Installation -Raw | ConvertFrom-Json -AsHashtable
if (-not $targets.ContainsKey($Target)) { throw 'No application runtime installation declared for this target.' }
$config = $targets[$Target]
$repository = Get-LaplaceRuntimeRepository
if($Phase -in 'verify','resources-check'){
    $request=New-ApplicationRuntimeVerification $config $repository $Phase
    $command=($request.arguments|ForEach-Object {Sh $_}) -join ' '
    Invoke-Program ssh @('-o','BatchMode=yes',$config.host,$command) $request.payload -TimeoutSeconds 300
    return
}
$sources = @(Get-ApplicationRuntimeFiles -Repository $repository -Phase $Phase)
$remote = $config.work.TrimEnd('/')
$null = Invoke-Program ssh @('-o','BatchMode=yes',$config.host,('sudo -n install -d -o "$(id -un)" -- ' + (Sh $remote)))
foreach ($source in $sources) {
    $file = [IO.Path]::GetFileName($source)
    & scp $source "$($config.host):$remote/$file"
    if ($LASTEXITCODE) { throw "Cannot transfer runtime installer $file" }
}
if ($Phase -in 'prepare','activate') {
    $reader = @'
import pathlib, sys
p = pathlib.Path(sys.argv[1]) / '.pgpass'
prefix = f"{sys.argv[2]}:{sys.argv[3]}:{sys.argv[4]}:{sys.argv[5]}:"
if p.is_file():
    for line in p.read_text(encoding='utf-8').splitlines():
        if line.startswith(prefix):
            print(line[len(prefix):])
            raise SystemExit(0)
'@
    $existing = (Invoke-Program ssh @('-o','BatchMode=yes',$config.host,
        ('sudo -n python3 -c ' + (Sh $reader) + ' ' + (Sh $config.state) + ' ' +
         (Sh $config.database_host) + ' ' + (Sh ([string]$config.port)) + ' ' +
         (Sh $config.database) + ' ' + (Sh $config.role)))).Trim()
    $config.password = if ($existing -match '^[0-9a-f]{64}$') { $existing } else {
        [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
    }
    $existing = $null
}
$command = (@('sudo','-n','python3',"$remote/application-runtime.py",'--phase',$Phase) | ForEach-Object { Sh $_ }) -join ' '
Invoke-Program ssh @('-o','BatchMode=yes',$config.host,$command) ($config | ConvertTo-Json -Compress) -TimeoutSeconds 300
if ($Phase -eq 'prepare') {
    $subReader = @'
import json, pathlib, sys
sys.path.insert(0, sys.argv[1])
import importlib.util
spec = importlib.util.spec_from_file_location('sync', pathlib.Path(sys.argv[1]) / 'database-sync.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
sub, _ = mod.resolve_local_records(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]) / 'app/laplace-api.env', pathlib.Path(sys.argv[4]) / '.pgpass', None, False)
print(json.dumps(sub))
'@
    $substrate = (Invoke-Program ssh @('-o','BatchMode=yes',$config.host,
        ('sudo -n python3 -c ' + (Sh $subReader) + ' ' + (Sh $remote) + ' ' +
         (Sh $config.machine_file) + ' ' + (Sh $config.prefix) + ' ' + (Sh $config.state)))) | ConvertFrom-Json -AsHashtable
    $payload = @{
        substrate = $substrate
        application = @{
            database_host = $config.database_host
            port = $config.port
            database = $config.database
            role = $config.role
            password = $config.password
        }
    } | ConvertTo-Json -Compress
    $arguments = @('sudo','-n','python3',"$remote/database-sync.py",'--host',$config.host,
        '--user',$config.runtime_user,'--prefix',$config.prefix,'--machine-file',$config.machine_file,
        '--lock',$config.host_lock,'--credential-stdin','--verify-application')
    Invoke-Program ssh @('-o','BatchMode=yes',$config.host,(($arguments | ForEach-Object { Sh $_ }) -join ' ')) $payload
    $payload = $null; $substrate = $null
}
$config.password = $null
