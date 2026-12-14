<#
.SYNOPSIS
    Mic arbitration & 1-command voice listener switcher (P1.6 / Review §3.14).
.DESCRIPTION
    Ensures only ONE voice listener holds the microphone at any time:
      -Target status     : Report active voice listener(s) and MCP status.
      -Target mark-lviii : Stop EricTechPro/jarvis cleanly, wait for mic release, start Mark-LVIII.
      -Target jarvis     : Stop Mark-LVIII cleanly, wait for mic release, start EricTechPro/jarvis (<=10s rollback).
    Never stops or modifies hercules-desk-mcp (:8797).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("mark-lviii", "jarvis", "status")]
    [string]$Target
)

$ErrorActionPreference = "Stop"

$FleetRoot         = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$FleetRootPrefix   = $FleetRoot.TrimEnd('\') + '\'
$FleetVenvPy       = Join-Path $FleetRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $FleetVenvPy)) {
    $FleetVenvPy = Join-Path $FleetRoot ".venv\Scripts\python.exe"
}
$FleetMain         = Join-Path $FleetRoot "main.py"

$JarvisDir         = Join-Path $env:LOCALAPPDATA "Jarvis"
$JarvisDirPrefix   = $JarvisDir.TrimEnd('\') + '\'
$JarvisExe         = Join-Path $JarvisDir "jarvis.exe"

function Get-JarvisVoiceProcesses {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ExecutablePath -and
        $_.ExecutablePath.StartsWith($JarvisDirPrefix, [System.StringComparison]::OrdinalIgnoreCase)
    }
}

function Get-MarkLviiiProcesses {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^python(w)?\.exe$' -and
        $_.CommandLine -and
        $_.CommandLine -match 'main\.py' -and (
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($FleetRootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) -or
            $_.CommandLine -match [regex]::Escape($FleetRoot)
        )
    }
}

function Stop-VoiceProcessesCleanly {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][array]$Procs,
        [Parameter(Mandatory = $true)][string]$Label,
        [int]$TimeoutSeconds = 6
    )
    if (-not $Procs -or $Procs.Count -eq 0) {
        return
    }
    foreach ($p in $Procs) {
        try {
            $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
            if ($proc -and $proc.MainWindowHandle -ne 0) {
                $null = $proc.CloseMainWindow()
            }
        } catch {}
    }

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $alive = @()
        foreach ($p in $Procs) {
            if (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue) {
                $alive += $p.ProcessId
            }
        }
        if ($alive.Count -eq 0) {
            Write-Host "[switch-voice] Stopped $Label cleanly."
            return
        }
        Start-Sleep -Milliseconds 250
    }

    foreach ($p in $Procs) {
        try {
            $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
            if ($proc) {
                Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
            }
        } catch {}
    }
    Start-Sleep -Milliseconds 300
    Write-Host "[switch-voice] Force-stopped remaining $Label process(es)."
}

function Show-Status {
    $jProcs = @(Get-JarvisVoiceProcesses)
    $mProcs = @(Get-MarkLviiiProcesses)

    $active = if ($jProcs.Count -gt 0 -and $mProcs.Count -gt 0) {
        "CONFLICT (both running)"
    } elseif ($mProcs.Count -gt 0) {
        "mark-lviii"
    } elseif ($jProcs.Count -gt 0) {
        "jarvis"
    } else {
        "none"
    }

    Write-Host "active_listener : $active"
    Write-Host "mark_lviii_pids : $((($mProcs | ForEach-Object { $_.ProcessId }) -join ','))"
    Write-Host "jarvis_pids     : $((($jProcs | ForEach-Object { $_.ProcessId }) -join ','))"
    Write-Host "jarvis_installed: $(Test-Path $JarvisExe)"
    Write-Host "fleet_ready     : $((Test-Path $FleetVenvPy) -and (Test-Path $FleetMain))"
}

if ($Target -eq "status") {
    Show-Status
    exit 0
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()

if ($Target -eq "mark-lviii") {
    if (-not (Test-Path $FleetVenvPy) -or -not (Test-Path $FleetMain)) {
        throw "Mark-LVIII entrypoint or .venv not found under $FleetRoot"
    }
    $jProcs = @(Get-JarvisVoiceProcesses)
    Stop-VoiceProcessesCleanly -Procs $jProcs -Label "EricTechPro/jarvis"

    $mProcs = @(Get-MarkLviiiProcesses)
    if ($mProcs.Count -eq 0) {
        Start-Process -FilePath $FleetVenvPy -ArgumentList "`"$FleetMain`"" -WorkingDirectory $FleetRoot | Out-Null
        Start-Sleep -Milliseconds 500
    }
    $sw.Stop()
    Write-Host "[switch-voice] Active target: mark-lviii (elapsed: $([math]::Round($sw.Elapsed.TotalSeconds, 2))s)"
    Show-Status
    exit 0
}

if ($Target -eq "jarvis") {
    if (-not (Test-Path $JarvisExe)) {
        throw "EricTechPro/jarvis binary not found at $JarvisExe"
    }
    $mProcs = @(Get-MarkLviiiProcesses)
    Stop-VoiceProcessesCleanly -Procs $mProcs -Label "Mark-LVIII"

    $jProcs = @(Get-JarvisVoiceProcesses)
    if ($jProcs.Count -eq 0) {
        Start-Process -FilePath $JarvisExe -WorkingDirectory $JarvisDir | Out-Null
        Start-Sleep -Milliseconds 500
    }
    $sw.Stop()
    Write-Host "[switch-voice] Active target: jarvis (elapsed: $([math]::Round($sw.Elapsed.TotalSeconds, 2))s)"
    Show-Status
    exit 0
}
