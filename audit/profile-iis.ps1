# Run on HART-DESKTOP during the operation being diagnosed. WorkerId comes
# from mcp_runtime. Request totals include all successful MCP POSTs in this
# interval. CPU cores and physical disk statistics are machine-wide.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][int]$WorkerId,
    [Parameter(Mandatory)][string]$OutputPath,
    [ValidateRange(1, 3600)][int]$Seconds = 10
)
$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ne 'HART-DESKTOP' -or (Get-Process -Id $WorkerId).ProcessName -ne 'w3wp') {
    throw 'Expected a desktop IIS worker PID from mcp_runtime'
}

function Read-McpMetrics {
    $body = (Invoke-WebRequest 'https://dev.hartonomous.com/metrics' -TimeoutSec 15 -MaximumRedirection 0).Content
    if ($body -is [byte[]]) { $body = [Text.Encoding]::UTF8.GetString($body) }
    $result = @{ sum = 0.0; count = 0 }
    foreach ($line in ($body -split "\n")) {
        if ($line -match 'http_request_method="POST"' -and $line -match 'http_response_status_code="200"' -and
            $line -match 'http_route="/mcp"' -and
            $line -match '^http_server_request_duration_seconds_(sum|count)\{.*\} ([0-9.eE+-]+)') {
            $result[$Matches[1]] += [double]$Matches[2]
        }
    }
    if ($result.count -eq 0) { throw 'Missing MCP POST duration histogram' }
    return $result
}

$counters = @(
    '\Process(w3wp*)\ID Process', '\Process(w3wp*)\% Processor Time',
    '\Process(w3wp*)\Thread Count', '\Process(w3wp*)\IO Read Bytes/sec',
    '\Processor(*)\% Processor Time', '\PhysicalDisk(_Total)\Current Disk Queue Length',
    '\PhysicalDisk(_Total)\Disk Read Bytes/sec'
)
$before = Read-McpMetrics
$series = Get-Counter -Counter $counters -MaxSamples $Seconds -SampleInterval 1
$after = Read-McpMetrics
if ($after.count -lt $before.count -or $after.sum -lt $before.sum) {
    throw 'MCP counters reset during measurement'
}
$rows = foreach ($sample in $series) {
    $values = $sample.CounterSamples
    # InstanceName is w3wp for all app pools. The numbered path can change
    # when a different pool recycles, so resolve the PID on each sample.
    $path = ($values | Where-Object { $_.Path.EndsWith('\id process') -and $_.CookedValue -eq $WorkerId }).Path
    if (!$path) { throw 'Worker PID unavailable during measurement' }
    $prefix = $path.Substring(0, $path.LastIndexOf('\') + 1)
    $worker = $values | Where-Object { $_.Path.StartsWith($prefix) }
    if (@($worker).Count -ne 4) { throw 'Ambiguous IIS worker counters' }
    [pscustomobject]@{
        timestamp = $sample.Timestamp.ToString('o')
        cpu = ($worker | Where-Object { $_.Path.EndsWith('\% processor time') }).CookedValue
        threads = ($worker | Where-Object { $_.Path.EndsWith('\thread count') }).CookedValue
        readBps = ($worker | Where-Object { $_.Path.EndsWith('\io read bytes/sec') }).CookedValue
        queue = ($values | Where-Object { $_.Path.EndsWith('\current disk queue length') }).CookedValue
        diskReadBps = ($values | Where-Object { $_.Path.EndsWith('\disk read bytes/sec') }).CookedValue
        cores = @($values | Where-Object { $_.Path.Contains('\processor(') -and $_.InstanceName -ne '_total' } |
            Select-Object InstanceName, CookedValue)
    }
}
$info = [pscustomobject]@{
    requests = $after.count - $before.count
    elapsed_s = $after.sum - $before.sum
    worker = $WorkerId
    samples = @($rows)
}
$info | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $OutputPath
$info | Select-Object requests, elapsed_s, worker | Format-Table
$rows | Measure-Object cpu, threads, queue, diskReadBps, readBps -Maximum -Average |
    Format-Table Property, Maximum, Average
