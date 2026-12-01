#requires -Version 5.1
<#
.SYNOPSIS
Record lightweight Windows process metrics during a gameplay session.
.DESCRIPTION
Reads Windows process counters only. The first sample for each process has no CPU rate.
Press Ctrl+C to stop. Each sampling round is flushed to its own session log.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}$')]
    [string]$Label,

    [ValidateRange(2, 300)]
    [int]$IntervalSeconds = 5,

    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.-]*$')]
    [string]$GameProcess = 'nightreign',

    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.-]*$')]
    [string]$OverlayProcess = 'nightreign-overlay-helper',

    [string]$OutputDirectory,

    # Zero means keep sampling until Ctrl+C. Use a small count for a quick smoke test.
    [ValidateRange(0, 1000000)]
    [int]$SampleCount = 0
)

$ErrorActionPreference = 'Stop'
$targets = [ordered]@{
    game = $GameProcess -replace '\.exe$', ''
    overlay = $OverlayProcess -replace '\.exe$', ''
    p2p_helper = 'NightreignP2PHelper'
}
$names = @($targets.Values | Select-Object -Unique)
$culture = [Globalization.CultureInfo]::InvariantCulture
$logicalCpus = [Environment]::ProcessorCount
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path (Split-Path -Parent $PSScriptRoot) '.tmp/gameplay-perf'
}
$output = New-Item -ItemType Directory -Path $OutputDirectory -Force
$stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ', $culture)
$path = Join-Path $output.FullName "$Label-$stamp-$PID.csv"
$stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
$writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
$previous = @{}
$clock = [Diagnostics.Stopwatch]::StartNew()

try {
    $writer.WriteLine('label,timestamp_utc,elapsed_s,role,process_name,pid,process_start_utc,status,logical_cpus,cpu_pct,working_set_mib,private_mib')
    Write-Host "Log: $path"
    Write-Host "Sampling every ${IntervalSeconds}s. CPU % is normalized to $logicalCpus logical CPUs; RAM is working set MiB. Ctrl+C stops."
    for ($sample = 0; $SampleCount -eq 0 -or $sample -lt $SampleCount; $sample++) {
        $elapsed = $clock.Elapsed.TotalSeconds
        $utc = [DateTime]::UtcNow
        $prefix = "$Label,$($utc.ToString('o', $culture)),$($elapsed.ToString('F3', $culture))"
        $next = @{}
        $summary = @()
        $processes = @(Get-Process -Name $names -ErrorAction Ignore)
        try {
            foreach ($role in $targets.Keys) {
                $name = $targets[$role]
                $matchesForRole = @($processes | Where-Object { $_.ProcessName -eq $name })
                if ($matchesForRole.Count -eq 0) {
                    $writer.WriteLine("$prefix,$role,$name,,,not_running,$logicalCpus,,,")
                    $summary += "${role}: not running"
                    continue
                }
                foreach ($process in $matchesForRole) {
                    $processId = $process.Id
                    try {
                        $started = $process.StartTime.ToUniversalTime()
                        $totalCpu = $process.TotalProcessorTime.TotalSeconds
                        $workingSet = ($process.WorkingSet64 / 1MB).ToString('F2', $culture)
                        $private = ($process.PrivateMemorySize64 / 1MB).ToString('F2', $culture)
                    } catch {
                        # Process exited during sampling or permissions prevent reading its counters.
                        $writer.WriteLine("$prefix,$role,$name,$processId,,unavailable,$logicalCpus,,,")
                        $summary += "${role}[$processId]: unavailable (exit/access)"
                        continue
                    }
                    $key = "${role}:${processId}:$($started.Ticks)"
                    $last = $previous[$key]
                    $cpu = ''
                    $status = 'baseline'
                    if ($null -ne $last -and $elapsed -gt $last.Elapsed -and $totalCpu -ge $last.Cpu) {
                        $rate = 100 * ($totalCpu - $last.Cpu) / ($elapsed - $last.Elapsed) / $logicalCpus
                        $cpu = $rate.ToString('F2', $culture)
                        $status = 'ok'
                    }
                    $next[$key] = @{ Elapsed = $elapsed; Cpu = $totalCpu }
                    $startUtc = $started.ToString('o', $culture)
                    $writer.WriteLine("$prefix,$role,$name,$processId,$startUtc,$status,$logicalCpus,$cpu,$workingSet,$private")
                    $cpuDisplay = if ($status -eq 'ok') { "$cpu%" } else { '--' }
                    $summary += "${role}[$processId]: CPU $cpuDisplay, RAM $workingSet MiB"
                }
            }
        } finally {
            foreach ($process in $processes) { $process.Dispose() }
        }
        $writer.Flush()
        Write-Host "$($utc.ToLocalTime().ToString('HH:mm:ss', $culture))  $($summary -join ' | ')"
        $previous = $next
        if ($SampleCount -eq 0 -or $sample + 1 -lt $SampleCount) {
            $waitMs = [int](1000 * ($IntervalSeconds - ($clock.Elapsed.TotalSeconds - $elapsed)))
            Start-Sleep -Milliseconds ([Math]::Max(0, $waitMs))
        }
    }
} finally {
    $writer.Dispose()
}
