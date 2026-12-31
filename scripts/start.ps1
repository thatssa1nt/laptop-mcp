#Requires -Version 5.1
<#
.SYNOPSIS
    Configures local-subnet Windows Firewall rule and starts laptop-mcp.
#>

param(
    [int]$Port = 0,
    [string]$BindHost = ""
)

$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $ProjectDir ".env"
$ServerExe = Join-Path $ProjectDir ".venv\Scripts\laptop-mcp.exe"

if (-not (Test-Path $ServerExe)) {
    Write-Host "[laptop-mcp] Virtual environment not found at $ServerExe. Run scripts\install.ps1 first." -ForegroundColor Red
    exit 1
}

# Read LAPTOP_MCP_PORT from .env if not passed via parameter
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

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$RuleName = "LaptopMCP-LAN-$Port"
if (Test-IsAdmin) {
    try {
        $existing = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
        if (-not $existing) {
            New-NetFirewallRule `
                -DisplayName $RuleName `
                -Direction Inbound `
                -Action Allow `
                -Protocol TCP `
                -LocalPort $Port `
                -RemoteAddress LocalSubnet `
                -Profile Any `
                -Description "Allow laptop-mcp Streamable HTTP access from local subnet only." | Out-Null
            Write-Host "[laptop-mcp] Firewall rule '$RuleName' added (TCP $Port, LocalSubnet only)." -ForegroundColor Green
        }
    } catch {
        Write-Warning "Could not add Windows Firewall rule automatically: $_"
    }
} else {
    Write-Warning "Not running as Administrator. Firewall rule, Windows services, DISM, and restore points may be restricted."
}

$cliArgs = @("--env-file", $EnvFile, "--port", "$Port")
if ($BindHost) {
    $cliArgs += @("--host", $BindHost)
}

Set-Location $ProjectDir
# Keep ErrorActionPreference=Continue because uvicorn & laptop-mcp write startup banner/logs to stderr
$ErrorActionPreference = "Continue"
& $ServerExe @cliArgs
