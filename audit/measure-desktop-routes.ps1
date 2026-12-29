# Read-only probes of the installed IIS endpoints. Counters are role-wide deltas.
# Run with other desktop clients idle. Do not reset PostgreSQL statistics.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OutputPath,
    [ValidateRange(1,10)][int]$Rounds=2,
    [ValidateSet('Readers','Mcp','All')][string]$Group='All'
)
$ErrorActionPreference='Stop'
if($env:COMPUTERNAME -ine 'HART-DESKTOP' -or !$env:LAPLACE_DESKTOP_MCP_KEY){throw 'Requires the desktop service key on HART-DESKTOP'}
$origin='https://dev.hartonomous.com'
$active='E:/Data/Laplace/services/laplace-mono-api/web/active.json'
$release=(Get-Content -LiteralPath $active -Raw|ConvertFrom-Json).revision
if($release -cnotmatch '^[a-f0-9]{64}$'){throw 'Invalid IIS release'}
if(Test-Path -LiteralPath $OutputPath){throw 'Output already exists'}
$headers=@{Authorization="Bearer $env:LAPLACE_DESKTOP_MCP_KEY";Accept='application/json, text/event-stream'}
function Invoke-DesktopRead($Path,$Payload) {
    $params=@{Uri="$origin$Path";Headers=$headers;MaximumRedirection=0;TimeoutSec=55;Method='Get'}
    if ($null -ne $Payload) {
        $params.Method='Post'
        $params.ContentType='application/json'
        $params.Body=ConvertTo-Json $Payload -Depth 12 -Compress
    }
    Invoke-WebRequest @params
}
function Read-LaplaceServingStats {
    $q=@'
select coalesce(sum(calls),0),coalesce(sum(rows),0),coalesce(sum(shared_blks_hit),0),coalesce(sum(shared_blks_read),0),coalesce(sum(temp_blks_written),0),round(coalesce(sum(total_exec_time),0)::numeric,3),coalesce(sum(calls) filter(where query ~* 'laplace_[a-z]'),0),
       coalesce(sum(calls) filter(where query like '%laplace_read_generation()%p.probin%'),0),
       (select pg_catalog.json_build_object('database',current_database(),'version',e.extversion,
                 'module',p.probin,'binding',p.xmin::text,'generation',public.laplace_read_generation()::text)
          from pg_catalog.pg_extension e join pg_catalog.pg_proc p on p.pronamespace=e.extnamespace
         where e.extname='laplace' and p.proname='laplace_read_generation'
           and p.pronargs=0 and p.probin is not null)
from laplace.pg_stat_statements
where toplevel and dbid=(select oid from pg_database where datname=current_database())
and userid='laplace_desktop_db'::regrole and query ~* '^\s*(select|with|fetch)\M'
'@
    $stats=psql -XAtw -h 127.0.0.1 -d laplace -U ahart -v ON_ERROR_STOP=1 -c $q
    if ($LASTEXITCODE -or !$stats) {throw 'Serving counters unavailable'}
    $fields=$stats -split '\|',9
    if($fields.Count -ne 9 -or !$fields[8]){throw 'Missing PostgreSQL read generation or native binding'}
    return [pscustomobject]@{Counters=[double[]]$fields[0..7];Stamp=$fields[8]}
}
$oldOptions=$env:PGOPTIONS
$env:PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=12000 -c application_name=astra_reader_measurement'

$checks=[ordered]@{}
$dog='739118a25a01c0155d0689e390715dda'
$failed=0
$missed=0
try {
    if($Group -ne 'Mcp'){
        $checks.browse=@('/v1/explore/browse?q=dog&limit=8',$null,{param($r) $r.receipt.query_root_id_hex -eq $dog -and $r.hits[0].id_hex -eq $dog})
        $checks.leaderboard=@('/v1/explore/leaderboard?limit=8',$null,{param($r) $r.hits.Count -eq 8 -and $r.hits[0].id_hex -match '^[a-f0-9]{32}$'})
        $checks.entity=@("/v1/explore/entities/$dog",$null,{param($r) $r.entity.exists -and $r.entity.id_hex -eq $dog -and $r.entity.path_mask -cmatch '^[a-f0-9]{64}$' -and ($r.entity.constituents.child_label -join '') -ceq 'dog'})
        $checks.preview=@("/v1/explore/entities/$dog/preview",$null,{param($r) $r.exists -and $r.id_hex -eq $dog -and $r.path_mask -cmatch '^[a-f0-9]{64}$'})
        $checks.writer=@('/v1/writer/choices/sense?q=dog',$null,{param($r) @($r|Where-Object {$_.id -eq '41aae90dbdd94bce0620714c6ed28523' -and ($_.parts -join '/') -ceq 'dog/eng/i46360'}).Count -eq 1})
        $checks.chess=@('/chess/bestmove',@{fen='rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';depth=2;substrate=$true},{param($r) $r.depth -eq 2 -and $r.nodes -gt 0 -and $r.pv[0] -ceq $r.uci -and $r.uci -cmatch '^([a-h]2[a-h][34]|[bg]1[acfh]3)$'})
        $checks.arena=@('/v1/arena/combine',@{a='dog';b='cat'},{
            param($r)
            $links=@($r.bridges | Where-Object source -eq 'response_field')
            $unproven=@($links | Where-Object {
                $_.claim_id_a -cnotmatch '^[a-f0-9]{32}$' -or $_.claim_id_b -cnotmatch '^[a-f0-9]{32}$' -or
                !$_.relation_a -or !$_.relation_b -or $_.witnesses -lt 1
            })
            $r.side_a.witnessed -and $r.side_b.witnessed -and $r.side_a.id_hex -eq $dog -and
            $r.side_b.id_hex -ceq 'b4bd770af8b4e2fcea31236c91491f7a' -and $r.novel_merkle_id -cmatch '^[a-f0-9]{32}$' -and
            $links.Count -gt 0 -and !$unproven.Count -and $r.synthesis_firmware -eq 'constructive' -and
            ![string]::IsNullOrWhiteSpace($r.synthesis_summary) -and $r.shares_total_bp -eq 10000 -and
            ($r.shares | Measure-Object -Property share_bp -Sum).Sum -eq 10000
        })
        $checks.challenge=@('/v1/arena/challenge?mode=highway_race&seed=desktop-qualification',$null,{
            param($r)
            $r.mode -ceq 'highway_race' -and $r.start.id -cmatch '^[a-f0-9]{32}$' -and
            $r.target.id -cmatch '^[a-f0-9]{32}$' -and $r.start.id -ne $r.target.id -and
            $r.start.neighbors.Count -gt 0 -and $r.optimal_hint_hops -in 1,2
        })
        $checks.verify=@('/v1/arena/verify',@{mode='highway_race';seed='desktop-qualification'},{
            param($r)
            $r.correct -and $r.target_id -ceq $target -and $r.guess_id -ceq $target -and
            $r.shares_total_bp -eq 10000 -and ($r.shares | Measure-Object -Property share_bp -Sum).Sum -eq 10000
        })
    }
    if($Group -ne 'Readers'){
        $init=Invoke-DesktopRead '/mcp' @{jsonrpc='2.0';id=1;method='initialize';params=@{protocolVersion='2025-06-18';capabilities=@{};clientInfo=@{name='laplace-ops';version='1'}}}
        $session=[string]($init.Headers['Mcp-Session-Id']|Select-Object -First 1)
        if(!$session){throw 'MCP session unavailable'}
        $headers['Mcp-Session-Id']=$session
        $null=Invoke-DesktopRead '/mcp' @{jsonrpc='2.0';method='notifications/initialized'}
        $checks.mcp_runtime=@('/mcp',@{},{param($r) $r.machine -ieq 'HART-DESKTOP' -and $r.service_readers[0].capacity -gt 0})
        $checks.health=@('/mcp',@{},{param($r) $r.ready -and $r.registry_ready -and $r.registrations -gt 0})
        $checks.leaders=@('/mcp',@{bands='1,2,4,5';limit=2},{param($r) @($r.rows.band|Sort-Object -Unique).Count -eq 4})
        $checks.rerank=@('/mcp',@{query='a dog';documents=@('a cat','a dog');top_n=2},{param($r) $r.rows[0].index -eq 1 -and $r.rows[0].frechet_distance -eq 0})
        $checks.code_search=@('/mcp',@{source='substrate';query='lp_text_decompose';path='Laplace-Native/src/text/text.c';limit=2},{param($r) $r.source -eq 'substrate' -and $r.rows[0].path -eq 'Laplace-Native/src/text/text.c'})
        $checks.walk=@('/mcp',@{prompt='dog';depth=2;breadth=3;limit=3},{param($r) $r.rows.Count -gt 0 -and $r.rows[0].path.StartsWith('dog -> ')})
    }
    $seq=1
    $runStamp=$null
    foreach($round in 1..$Rounds){
        $target=$null
        foreach($name in $checks.Keys){
            $path,$body,$validate=$checks[$name]
            if($name -eq 'verify'){$body.guess=$target}
            if($path -eq '/mcp'){
                $seq++
                $body=@{jsonrpc='2.0';id=$seq;method='tools/call';params=@{name=$name;arguments=$body}}
            }
            $start=Read-LaplaceServingStats
            if(!$runStamp){$runStamp=$start.Stamp}
            if($start.Stamp -cne $runStamp){throw 'PostgreSQL binding or substrate generation changed between probes'}
            $before=$start.Counters
            $timer=[Diagnostics.Stopwatch]::StartNew()
            $failure=$null
            $result=$null
            try {
                $response=Invoke-DesktopRead $path $body
                $timer.Stop()
                $result=ConvertFrom-Json -InputObject $response.Content -Depth 100
                if($path -eq '/mcp'){
                    if($result.error -or $result.result.isError){throw 'MCP error'}
                    $result=$result.result.content[0].text|ConvertFrom-Json -Depth 100
                }
                if(!(& $validate $result)){throw 'Response did not meet data assertions'}
                if($name -eq 'challenge'){$target=$result.target.id}
            } catch {
                $timer.Stop()
                $failure=$_.Exception.Message
                $failed++
            }
            $finish=Read-LaplaceServingStats
            if($finish.Stamp -cne $runStamp){throw 'PostgreSQL binding or substrate generation changed during probe'}
            $after=$finish.Counters
            if((Get-Content -LiteralPath $active -Raw|ConvertFrom-Json).revision -ne $release){throw 'IIS changed during measurement'}
            $row=[ordered]@{
                name=$name;round=$round;release=$release;elapsedMs=$timer.ElapsedMilliseconds
                substrate=($runStamp|ConvertFrom-Json);bindingReads=$after[7]-$before[7]
                serviceMs=if ($path -eq '/mcp') {$result.elapsed_ms} else {$null}
                error=$failure
                selects=$after[0]-$before[0];rows=$after[1]-$before[1]
                hits=$after[2]-$before[2];reads=$after[3]-$before[3];tempWrites=$after[4]-$before[4]
                dbMs=[math]::Round($after[5]-$before[5],3);operatorCalls=$after[6]-$before[6]
            }
            # Measure the first request without assuming that PostgreSQL or
            # the service was restarted. Keep content failures independent
            # of budget misses, and always collect the remaining routes.
            $violations=@(
                if(!$failure){
                    if($name -ne 'mcp_runtime' -and $row.bindingReads -lt 1){'Missing native read stamp'}
                    if($round -gt 1 -and $row.selects -gt 2){'Warm SELECT count exceeds 2'}
                    if($round -gt 1 -and $row.elapsedMs -ge 150){'Warm request reached 150 ms'}
                    if($round -eq 1 -and $name -in 'arena','challenge' -and $row.elapsedMs -ge 2000){
                        'First Arena request reached 2000 ms'
                    }
                    if($name -eq 'health' -and ($null -eq $row.serviceMs -or $row.serviceMs -ge 5)){
                        'Health service time missing or at least 5 ms'
                    }
                }
            )
            $row.violations=$violations
            if($violations.Count){$missed++;Write-Warning "$name round $round $($violations -join ', ')"}
            $row|ConvertTo-Json -Compress|Add-Content -LiteralPath $OutputPath
            "$round $name $($row.elapsedMs)ms SELECTs=$($row.selects) operators=$($row.operatorCalls) $failure"
        }
    }
    if($failed -or $missed){throw "$failed desktop response failures, $missed rows outside read or timing requirements"}
} finally {
    $env:PGOPTIONS=$oldOptions
}
