# Verify an actual local publication using the installed Writer service and
# the measured ABI file digest. Select a fresh project in a unique scope.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Application)
$ErrorActionPreference='Stop'
if($env:COMPUTERNAME -ne 'HART-DESKTOP'){throw 'This audit targets HART-DESKTOP.'}
$dir=(Resolve-Path -LiteralPath $Application).Path
foreach($dll in 'Laplace.Native.Interop','Npgsql','Laplace.Core','Laplace.Data'){
    [void][Reflection.Assembly]::LoadFrom("$dir/$dll.dll")
}
$env:PATH="$dir;$env:LAPLACE_PG_DIR/bin;$env:PATH"
$env:LAPLACE_ENGINE_ABI="$dir/laplace_engine_abi.dll"
$db=[Npgsql.NpgsqlDataSource]::Create("Host=127.0.0.1;Port=5432;Database=laplace;Username=ahart;Pooling=true")
$engine=[Laplace.Engine.Core.LaplaceEngineRuntime]::new('host=127.0.0.1 port=5432 dbname=laplace user=ahart')
$hash=[Laplace.Engine.Core.LaplaceEngineAbi]::LoadedWindowsImageSha256()
if ($hash -ne (Get-FileHash "$dir/laplace_engine_abi.dll").Hash){throw 'Unexpected ABI'}
$timeout=[Threading.CancellationTokenSource]::new([TimeSpan]::FromSeconds(90))
try {
    $open=[Func[Threading.CancellationToken,Threading.Tasks.ValueTask[Npgsql.NpgsqlConnection]]]
    $method=$db.GetType().GetMethods()|Where-Object {$_.Name -eq 'OpenConnectionAsync' -and $_.ReturnType -eq [Threading.Tasks.ValueTask[Npgsql.NpgsqlConnection]]}|Select-Object -First 1
    $factory=$method.CreateDelegate($open,$db)
    $runtime=[Laplace.Data.Writer.WriterRuntime]::new($factory,$null,$env:LAPLACE_RECIPES,$null,$null,$null)
    $runtime.Scope="Writer "+[guid]::NewGuid().ToString('N')
    $const=[Linq.Expressions.Expression]::Constant($engine,[Laplace.Engine.Core.IEditionReader])
    $runtime.Editions=[Linq.Expressions.Expression]::Lambda[Func[Laplace.Engine.Core.IEditionReader]]($const).Compile()
    $store=[Laplace.Data.Writer.EditionStore]::new($runtime)
    $project=[guid]::NewGuid()
    $json=[Text.Json.JsonDocument]::Parse('["Engine publication audit","'+$project.ToString('N')+'",[0,1],"contains","ABI SHA256","'+$hash+'",[4,5],[2,3,6]]')
    $nodes=[Text.Json.JsonElement[]]@($json.RootElement.EnumerateArray())
    $draft=[Laplace.Data.Writer.EditionInput]::new($project,$nodes,[int[]]@(),[NullString]::Value,$null)
    $before=$store.ExecuteAsync($draft,'inspect',[NullString]::Value,$timeout.Token).GetAwaiter().GetResult()
    if ($before.Editions.Length -ne 0){throw 'A new writer project was not empty'}
    $root=$before.Ids[-1]
    $draft=[Laplace.Data.Writer.EditionInput]::new($project,$nodes,[int[]]@(),$root,$null)
    "project=$project root=$root scope=$($runtime.Scope) hash=$hash"
    $after=$store.ExecuteAsync($draft,'record',[NullString]::Value,$timeout.Token).GetAwaiter().GetResult()
    if ($after.Editions.Length -ne 1 -or $after.Editions[0].Root -ne $root){throw 'Unconfirmed edition owner'}
    $id=$after.Editions[0].Witness
    try {
        "witness=$id verified=$($after.Verified) records=$($after.Records.Length) warning=$($after.Warning)"
        if(!$after.Verified -or $after.Warning){throw 'Edition path or testimony mismatch'}
        $library=$store.LibraryAsync($timeout.Token).GetAwaiter().GetResult()
        if ($library.Count -ne 1 -or $library[0].Title -ne 'Engine publication audit'){throw 'Incorrect library projection'}
        "title=$($library[0].Title)"
    } finally {
        $end=$store.ExecuteAsync($draft,'forget',$id,[Threading.CancellationToken]::None).GetAwaiter().GetResult()
        if($end.Editions.Length -or $end.Warning){throw 'Edition was not withdrawn'}
        "Verified withdrawal of $id"
    }
} finally {$timeout.Dispose();$engine.Dispose();$db.Dispose()}
