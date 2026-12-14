#Requires -Version 7
[CmdletBinding()]
param(
    [ValidatePattern('^[A-Za-z0-9@._-]+$')][string]$ControlHost = 'hart-server',
    [ValidatePattern('^/[A-Za-z0-9/._-]+$')][string]$Gcloud = '/home/ahart/google-cloud-sdk/bin/gcloud',
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Project,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Zone,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$CloudHost,
    [ValidatePattern('^[A-Za-z0-9@._-]+$')][string]$ApplicationHost,
    [ValidatePattern('^https://')][string]$PublicBase = 'https://api.hartonomous.com',
    [ValidatePattern('^https://')][string]$PublicMcp = 'https://mcp.hartonomous.com/mcp',
    [string]$InstallPrefix,
    [switch]$RouteOnly,
    [switch]$InspectFallback,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$ServiceUser = 'laplace-runner'
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../secrets/process.ps1"
$cloud = Get-Content "$PSScriptRoot/../cloud/installation.json" -Raw | ConvertFrom-Json
$site = (Get-Content "$PSScriptRoot/../secrets/application-runtime-installation.json" -Raw | ConvertFrom-Json).production
$operator = Get-Content "$PSScriptRoot/../installation/hart-desktop-operator.json" -Raw | ConvertFrom-Json
$fallback = @($operator.targets | Where-Object ssh -eq 'hart-server')
if ($fallback.Count -ne 1 -or $site.runtime_user -notmatch '^[a-z][a-z0-9_-]+$') { throw 'Ambiguous installation identity' }
$fallback = $fallback[0]
if (!$Project) { $Project = $cloud.LAPLACE_GCP_PROJECT }
if (!$Zone) { $Zone = $cloud.LAPLACE_CLOUD_ZONE }
if (!$CloudHost) { $CloudHost = $cloud.LAPLACE_CLOUD_INSTANCE }
if (!$ApplicationHost) { $ApplicationHost = $site.host }
if (!$InstallPrefix) { $InstallPrefix = $site.prefix }
function Read-ServingRoute($TargetHost, $Command, $Parameters) {
    $source = [IO.File]::ReadAllText("$PSScriptRoot/serving_route.py")
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($source))
    $remote = "$Command python3 -B -c 'import base64;exec(base64.b64decode(`"$encoded`"))'"
    Invoke-Program ssh @('-o','BatchMode=yes',$TargetHost,$remote.Trim()) ($Parameters | ConvertTo-Json -Compress -Depth 6) | ConvertFrom-Json
}
function CloudState {
    (Invoke-Program ssh @('-o','BatchMode=yes',$ControlHost,"$Gcloud compute instances describe $CloudHost --project=$Project --zone=$Zone --format='value(status)'" )).Trim()
}
$before = CloudState
if (!$InspectFallback -and $before -ne 'TERMINATED') { throw "This check requires the cloud host off; observed $before. No power state was changed." }
$api = Read-ServingRoute $ApplicationHost "sudo -n -u $($site.runtime_user)" @{
    phase='api'; production=$site.host; prefix=$InstallPrefix; base=$PublicBase; address=$fallback.hostaddr
}
$database = Read-ServingRoute $fallback.ssh '' @{
    phase='database'; fallback=$fallback.host; sockets=$api.client_sockets; port=$api.substrate[1]; psql=$fallback.psql
}
if ($InspectFallback) {
    # A running VM does not establish that the API switched databases.
    $after = CloudState
    if ($after -ne $before) { throw 'Cloud power state changed during route inspection.' }
    [ordered]@{check='fallback-route'; cloud_host=$CloudHost; cloud_state=$after
        route=$api; database=$database} | ConvertTo-Json -Depth 8
    return
}
$result = $null
if (!$RouteOnly) {
$program = @'
import json,pathlib,shlex,subprocess,sys,tempfile,urllib.request,urllib.error
p=json.load(sys.stdin); prefix=pathlib.Path(p['prefix'])
for name in ('base','mcp'):
 if not p[name].startswith('https://'):raise SystemExit('Public verification requires HTTPS')
scratch=tempfile.TemporaryDirectory(prefix='laplace-serving-')
receipt=pathlib.Path(scratch.name)/'verification.json'
check=subprocess.run([sys.executable,str(prefix/'app/operations/scripts/verify-application-release.py'),
 '--base',p['base'],'--state-file',str(receipt),'--timeout-seconds','10'],text=True,capture_output=True,timeout=45)
if check.returncode:raise SystemExit('Public application verification failed')
token=next(shlex.split(x.partition('=')[2])[0] for x in (prefix/'secrets/mcp.env').read_text().splitlines() if x.startswith('LAPLACE_MCP_TOKEN='))
data=json.dumps({'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'cloud-off-acceptance','version':'1'}}}).encode()
codes=[]
for authenticated,expected in [(False,401),(True,200)]:
 headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
 if authenticated:headers['Authorization']='Bearer '+token
 try:
  with urllib.request.urlopen(urllib.request.Request(p['mcp'],data=data,headers=headers),timeout=10) as r:code=r.status;body=r.read(1048576).decode()
 except urllib.error.HTTPError as e:code=e.code;body=e.read(1048576).decode()
 if code!=expected:raise SystemExit('MCP returned '+str(code)+' instead of '+str(expected))
 if authenticated and ('protocolVersion' not in body or 'serverInfo' not in body):raise SystemExit('MCP did not return the initialization contract')
 codes.append(code)
print(json.dumps({'release':(prefix/'app/.laplace-source-revision').read_text().strip(),
 'public_api':p['base'],'public_mcp':p['mcp'],'api_verification':json.loads(receipt.read_text()),'mcp_statuses':codes}))
'@
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($program))
$payload = @{prefix=$InstallPrefix; base=$PublicBase; mcp=$PublicMcp} | ConvertTo-Json -Compress
$result = Invoke-Program ssh @('-o','BatchMode=yes',$ApplicationHost,"sudo -n -u $ServiceUser python3 -c 'import base64;exec(base64.b64decode(`"$encoded`"))'") $payload | ConvertFrom-Json
if ($result.release -ne $api.release) { throw 'Production release changed during verification' }
}
$after = CloudState
if ($after -ne 'TERMINATED') { throw 'The cloud host changed state during the verification; the result cannot prove cloud-off serving.' }
[ordered]@{verified=$true; cloud_host=$CloudHost; cloud_state_before=$before; cloud_state_after=$after
    route=$api; database=$database; authenticated_checks=$result} | ConvertTo-Json -Depth 8
