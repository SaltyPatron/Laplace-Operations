# Exercise the loaded .NET -> Engine ABI -> PostgreSQL path with a measured
# image/firmware relationship. Only withdraw this run's unique source trunk.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Application,
    [switch]$PublishAndWithdraw
)
$ErrorActionPreference='Stop'
if($env:COMPUTERNAME -ne 'HART-DESKTOP'){throw 'This audit targets HART-DESKTOP.'}
$dir=(Resolve-Path -LiteralPath $Application).Path
$env:LAPLACE_ENGINE_ABI=Join-Path $dir 'laplace_engine_abi.dll'
$env:PATH="$dir;$env:LAPLACE_PG_DIR/bin;$env:PATH"
function Read-DesktopScalar([string]$Query) {
    $row=& "$env:LAPLACE_PG_DIR/bin/psql.exe" -X -w -h 127.0.0.1 -p 5432 -d laplace -U ahart -Atq -v ON_ERROR_STOP=1 -c $Query
    if($LASTEXITCODE -or @($row).Count -ne 1){throw 'Expected one independent database result'}
    return $row
}
foreach($dll in 'Laplace.Native.Interop','Npgsql','Laplace.Core'){[void][Reflection.Assembly]::LoadFrom("$dir/$dll.dll")}
$db="host=127.0.0.1 port=5432 dbname=laplace user=ahart"
$engine=[Laplace.Engine.Core.LaplaceEngineRuntime]::new($db)
$hash=(Get-FileHash "$dir/laplace_engine_abi.dll").Hash
if ([Laplace.Engine.Core.LaplaceEngineAbi]::LoadedWindowsImageSha256() -ne $hash){throw "Wrong loaded image"}
$ct=[System.Threading.CancellationTokenSource]::new([TimeSpan]::FromSeconds(90))
try{
 $fw=$engine.FirmwareInfo($env:LAPLACE_FIRMWARE,$ct.Token)|ConvertFrom-Json
 "image=$hash program=$($fw.firmware_id) name=$($fw.path) op=$($fw.operation)"
 if(!$fw.firmware_id -or $fw.operation -ne 'pull'){throw "Missing pull identity"}
 if(!$PublishAndWithdraw){return}
 $name="Laplace Engine verification $([guid]::NewGuid().ToString('N'))"
 $lineage="Laplace Engine verification"
 $query="SELECT count(*) FROM laplace_witnesses_named() WHERE record_id=laplace_text_id('$name'::text)"
 if((Read-DesktopScalar $query) -ne '0'){throw 'Verification name already registered'}
 $temp=[IO.Directory]::CreateTempSubdirectory('laplace-publication-')
 $file=Join-Path $temp.FullName 'measured.statement'
 try {
    $subject="Laplace Engine $hash"
    $predicate='resolved pull firmware'
    $object=$fw.firmware_id
    if($object -notmatch '^[0-9a-f]{32}$'){throw 'Invalid firmware identity'}
    $line="$subject`t$predicate`t$object`t1.0`n"
    [IO.File]::WriteAllText($file,$line,[Text.UTF8Encoding]::new($false))
    $inputFile=[Laplace.Engine.Core.FileAdmission]::new($temp.FullName,$file,$name,'AppDerived',$lineage,[NullString]::Value)
    $receipt=$engine.PublishAsync($inputFile,$ct.Token).GetAwaiter().GetResult()
    $id=$receipt.Witness.ToHex()
    $fid=$receipt.File.ToHex()
    "witness=$id file=$fid bytes=$($receipt.Bytes) rows=$($receipt.Attestations)"
    $ownership="SELECT count(*) FROM laplace_witnesses_named() WHERE record_id=laplace_text_id('$name'::text)
      AND witness='$id'::blake3 AND lineage=laplace_text_id('$lineage'::text)
      AND witness=laplace_compose(ARRAY[record_id,'$fid'::blake3])"
    if((Read-DesktopScalar $ownership) -ne '1'){throw 'Could not independently confirm trunk ownership'}
    $claim="laplace_compose(ARRAY[laplace_text_id('$subject'::text),laplace_text_id('$predicate'::text),laplace_text_id('$object'::text)])"
    $proof="SELECT count(*) FROM attestation WHERE witness='$id'::blake3 AND games=1 AND score=1 AND claim=$claim"
    $pathProof="SELECT count(*) FROM laplace_testimony(ARRAY[$claim],ARRAY['$id'::blake3])
      WHERE claim=$claim AND source='$id'::blake3 AND score=1 AND occurrences=1"
    try {
        if($receipt.Bytes -ne (Get-Item $file).Length -or (Read-DesktopScalar $proof) -ne '1'){
            throw 'Missing measured testimony or incomplete file'
        }
        if((Read-DesktopScalar $pathProof) -ne '1'){throw 'Published claim is not witnessed on its path'}
        'Verified exact claim, score, file membership, registration, lineage and path testimony'
    } finally {
        $cleanup=[Threading.CancellationTokenSource]::new([TimeSpan]::FromSeconds(90))
        try {$null=$engine.ForgetAsync($receipt.Witness,$cleanup.Token).GetAwaiter().GetResult()}
        finally {$cleanup.Dispose()}
    }
    if((Read-DesktopScalar $query) -ne '0' -or (Read-DesktopScalar $proof) -ne '0'){
        throw 'Witness or testimony remained after withdrawal'
    }
    'Verified withdrawal of this unique trunk and testimony'
 } finally {
    if([IO.File]::Exists($file)){[IO.File]::Delete($file)}
    $temp.Delete()
 }
}finally{$ct.Dispose();$engine.Dispose()}
