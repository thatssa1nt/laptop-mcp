#Requires -Version 5.1
<#
.SYNOPSIS
    Registers a hidden elevated Scheduled Task so laptop-mcp starts automatically at logon
    with full Administrator rights AND interactive desktop access (for DXcam screen streaming).
#>

param(
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $ProjectDir ".env"
$PythonwExe = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$PythonExe = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$TargetExe = if (Test-Path $PythonwExe) { $PythonwExe } else { $PythonExe }

if (-not (Test-Path $TargetExe)) {
    throw "Python executable not found in $ProjectDir\.venv\Scripts\. Run install.ps1 first."
}

if ($Port -le 0) {
    $Port = 8765
    if (Test-Path $EnvFile) {
        foreach ($line in (Get-Content -Path $EnvFile -Encoding UTF8)) {
            if ($line -match '^\s*LAPTOP_MCP_PORT\s*=\s*(\d+)\s*$') {
                $Port = [int]$Matches[1]
            }
        }
    }
}

$TaskName = "LaptopMCP-AutoStart"
$UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name

$Action = New-ScheduledTaskAction `
    -Execute $TargetExe `
    -Argument "-m laptop_mcp.server --env-file `"$EnvFile`" --port $Port" `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $UserId

$Principal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType Interactive `
    -RunLevel Highest

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Description "Starts laptop-mcp silently with Admin rights and desktop access at user logon." `
    -Force | Out-Null

Write-Host "[laptop-mcp] Autostart task '$TaskName' registered for '$UserId' (port $Port, hidden Admin)." -ForegroundColor Green
