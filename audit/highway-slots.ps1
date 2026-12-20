# Compare the frozen manifest with the PostgreSQL backend's mapped highway
# in a single read-only statement. No dependence on a corpus having set a bit.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Database,
    [string]$Manifest=(Join-Path $PSScriptRoot '../../Laplace-Native/manifest'),
    [switch]$MeasureCarriers
)
$ErrorActionPreference='Stop'
function Read-HighwayRows([string]$Path) {
    Get-Content -LiteralPath $Path -Encoding utf8 |
        Where-Object { $_ -and !$_.StartsWith('#') } | ConvertFrom-Csv -Delimiter "`t"
}
$banks=@(Read-HighwayRows (Join-Path $Manifest 'banks.tsv'))
if (!$banks.Count) { throw 'Missing highway bank definitions' }
$rows=foreach ($bank in $banks) {
    if ([int]$bank.offset -lt 0 -or [int]$bank.width -le 0 -or
        ([int]$bank.offset + [int]$bank.width) -gt 256) { throw "Invalid field for $($bank.bank)" }
    $slots=@(Read-HighwayRows (Join-Path $Manifest "slots/$($bank.list).tsv"))
    if (!$slots.Count) { throw "Empty slot list for $($bank.bank)" }
    foreach ($entry in $slots) {
        if ($entry.status -eq 'retired') { continue }
        if ($entry.status -ne 'live') { throw "Unknown slot state in $($bank.list)" }
        $slot=[int]$entry.slot
        $value=switch ($bank.encoding) {
            'flags' { [Numerics.BigInteger]::Pow(2,$slot) }
            'enum' { [Numerics.BigInteger]($slot+1) }
            default { throw "Unknown encoding in $($bank.bank)" }
        }
        if ($value -ge [Numerics.BigInteger]::Pow(2,[int]$bank.width)) { throw "Slot overflow in $($bank.bank)" }
        $absolute=$value * [Numerics.BigInteger]::Pow(2,[int]$bank.offset)
        [pscustomobject]@{
            bank=$bank.bank
            label=$entry.key
            expected=$absolute.ToString('x').TrimStart('0').PadLeft(64,'0')
        }
    }
}
$json=ConvertTo-Json -InputObject @($rows) -Compress
$data=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
$measure=if ($MeasureCarriers) { 'true' } else { 'false' }
$sql=@"
BEGIN READ ONLY;
SELECT extnamespace::regnamespace AS ns FROM pg_extension WHERE extname='laplace' \gset
SET LOCAL search_path = :ns,pg_catalog;
WITH slots AS MATERIALIZED (
  SELECT bank,label,expected,laplace_mask256_slot(bank,label) AS packed
  FROM jsonb_to_recordset(convert_from(decode('$data','base64'),'UTF8')::jsonb)
    AS v(bank text,label text,expected text)
), compared AS (
  SELECT *, packed::text IS DISTINCT FROM expected OR
    laplace_mask256_has_value(packed,bank,label) IS NOT TRUE AS mismatch
  FROM slots
), masks AS MATERIALIZED (
  -- Compare slots against distinct carrier values, never a slot cross
  -- product with every row. The optional census reads each table once.
  SELECT 'entity' AS carrier,mask::mask256 AS value,n
    FROM (SELECT mask,count(*) n FROM entity WHERE $measure GROUP BY mask) e
  UNION ALL
  SELECT 'physicality',encoded::mask256,n
    FROM (SELECT mask::text AS encoded,count(*) n FROM physicality WHERE $measure GROUP BY 1) p
), inventory AS (
  SELECT s.bank,s.label,
         coalesce(sum(m.n) FILTER (WHERE m.carrier='entity'),0) AS entities,
         coalesce(sum(m.n) FILTER (WHERE m.carrier='physicality'),0) AS paths
    FROM slots s LEFT JOIN masks m ON laplace_mask256_has_value(m.value,s.bank,s.label)
   WHERE $measure GROUP BY s.bank,s.label
)
SELECT json_build_object('database',current_database(),'server',inet_server_addr(),
       'extension',(SELECT extversion FROM pg_extension WHERE extname='laplace'),
       'banks',count(DISTINCT bank),'slots',count(*),
       'carrier_rows',(SELECT json_object_agg(carrier,total) FROM
          (SELECT carrier,sum(n) AS total FROM masks GROUP BY carrier) totals),
       'inventory',(SELECT json_agg(i ORDER BY i.bank,i.label) FROM inventory i),
       'errors',coalesce(json_agg(json_build_object('bank',bank,'label',label,
           'expected',expected,'actual',packed::text) ORDER BY bank,label) FILTER(WHERE mismatch),'[]'::json))
FROM compared;
ROLLBACK;
"@
$report=$sql | psql -X -qAt -v ON_ERROR_STOP=1 -d $Database
if ($LASTEXITCODE -ne 0) { throw 'Highway slot read failed' }
$result=$report | ConvertFrom-Json
$report
if ($result.errors.Count -or $result.banks -ne $banks.Count -or $result.slots -ne $rows.Count) {
    throw 'Mapped highway does not match the complete manifest'
}
if ($MeasureCarriers -and $result.inventory.Count -ne $rows.Count) { throw 'Incomplete carrier inventory' }
