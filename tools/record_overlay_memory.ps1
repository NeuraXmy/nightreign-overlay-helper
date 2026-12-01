#requires -Version 5.1
<#
.SYNOPSIS
Capture three on-demand memory snapshots of the running Nightreign Overlay Helper.
.DESCRIPTION
Default: press Ctrl+Alt+F9 for startup, before-map, and after-map, in that order.
-Stage instead captures a single snapshot (no hotkey). Reads OS memory metadata only.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}$')]
    [string]$Label,

    [ValidateSet('startup', 'before-map', 'after-map')]
    [string]$Stage,

    [ValidateSet('F9', 'F10', 'F11', 'F12')]
    [string]$Hotkey = 'F9',

    [ValidateRange(0, 60)]
    [int]$DelaySeconds = 0,

    [ValidateRange(1, [int]::MaxValue)]
    [int]$TargetProcessId,

    [string]$OutputDirectory
)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitProcess) {
    throw 'Use 64-bit Windows PowerShell.'
}
if ($DelaySeconds -and -not $Stage) {
    throw '-DelaySeconds applies only to a one-shot capture with -Stage.'
}
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path (Split-Path -Parent $PSScriptRoot) '.tmp/overlay-memory'
}
if (-not ('OverlayMemorySnapshot' -as [type])) {
    Add-Type -Path (Join-Path $PSScriptRoot 'overlay_memory_snapshot.cs')
}
$culture = [Globalization.CultureInfo]::InvariantCulture
$stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ', $culture)
$directory = New-Item -ItemType Directory -Path (Join-Path $OutputDirectory "$Label-$stamp-$PID")
$script:identity = $null

function Save-Snapshot([string]$phase) {
    $processes = @(Get-Process -Name 'nightreign-overlay-helper' -ErrorAction SilentlyContinue)
    try {
        $candidates = @($processes | Where-Object { -not $TargetProcessId -or $_.Id -eq $TargetProcessId })
        if ($candidates.Count -ne 1) {
            throw 'Expected exactly one running assistant. Start the packaged EXE or use -TargetProcessId if several instances are open.'
        }
        $snapshot = [OverlayMemorySnapshot]::Capture($candidates[0].Id)
    } finally {
        foreach ($process in $processes) { $process.Dispose() }
    }
    $key = "$($snapshot.ProcessId):$($snapshot.ProcessStartUtc.Ticks)"
    if ($script:identity -and $script:identity -ne $key) {
        throw 'The assistant restarted. Start a new snapshot session so all three stages use the same process.'
    }
    $record = [ordered]@{
        schema_version = 1
        label = $Label
        stage = $phase
        captured_utc = $snapshot.CapturedUtc.ToString('o', $culture)
        duration_ms = $snapshot.DurationMs
        process_name = 'nightreign-overlay-helper.exe'
        pid = $snapshot.ProcessId
        process_start_utc = $snapshot.ProcessStartUtc.ToString('o', $culture)
        working_set_before_bytes = $snapshot.WorkingSetBeforeBytes
        working_set_after_bytes = $snapshot.WorkingSetAfterBytes
        private_commit_before_bytes = $snapshot.PrivateCommitBeforeBytes
        private_commit_after_bytes = $snapshot.PrivateCommitAfterBytes
        classified_resident_bytes = $snapshot.ClassifiedResidentBytes
        by_region = $snapshot.ByRegion
        by_image = $snapshot.ByImage
        by_mapped_file = $snapshot.ByMappedFile
    }
    $dest = Join-Path $directory.FullName "$phase.json"
    $json = $record | ConvertTo-Json -Depth 6
    $partial = Join-Path $directory.FullName "$phase.partial"
    [IO.File]::WriteAllText($partial, $json + "`n", [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($partial, $dest)
    $script:identity = $key
    Write-Host ('Saved {0}: {1:F1} MiB working set, {2:F1} MiB private commit ({3} ms, PID {4})' -f `
        $phase, ($snapshot.WorkingSetAfterBytes / 1MB), ($snapshot.PrivateCommitAfterBytes / 1MB), `
        $snapshot.DurationMs, $snapshot.ProcessId)
}

Write-Host "Output: $($directory.FullName)"
if ($Stage) {
    if ($DelaySeconds) {
        Write-Host "Capturing $Stage in ${DelaySeconds}s. Switch back to the game if needed."
        Start-Sleep -Seconds $DelaySeconds
    }
    Save-Snapshot $Stage
    return
}

$virtualKey = [uint32](0x70 + [int]$Hotkey.Substring(1) - 1)
try {
    [OverlayMemorySnapshot]::EnableHotkey($virtualKey)
} catch {
    throw "Cannot register Ctrl+Alt+$Hotkey. Try -Hotkey F10 or a one-shot -Stage. $($_.Exception.Message)"
}
$phases = @(
    @{ Name = 'startup'; Prompt = 'Assistant started and settled, before entering the match.' }
    @{ Name = 'before-map'; Prompt = 'Immediately before the first map detection/draw (before Day 1 if automatic).' }
    @{ Name = 'after-map'; Prompt = 'First map overlay drawn, then wait around 5 seconds.' }
)
try {
    foreach ($phase in $phases) {
        Write-Host "Waiting for $($phase.Name): $($phase.Prompt) Press Ctrl+Alt+$Hotkey; Ctrl+C in this window stops."
        while ($true) {
            if (-not [OverlayMemorySnapshot]::WaitForHotkey()) { continue }
            try {
                Save-Snapshot $phase.Name
                [void][OverlayMemorySnapshot]::ConsumeHotkeys()
                try { [Console]::Beep(880, 80) } catch { }
                break
            } catch {
                Write-Warning "$($_.Exception.Message) Retry this stage. If access is denied, use administrator PowerShell."
                try { [Console]::Beep(370, 150) } catch { }
            }
        }
    }
    Write-Host 'All three snapshots saved.'
} finally {
    [OverlayMemorySnapshot]::DisableHotkey()
}
