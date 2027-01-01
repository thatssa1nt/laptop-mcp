#Requires -Version 5.1
<#
.SYNOPSIS
    Opens the Laptop Remote Admin Console in a dedicated native desktop window (Edge/Chrome --app mode).
    Automatically reads the laptop URL from ~/.gemini/config/mcp_config.json and rediscovers the laptop
    IP on the LAN via MAC address if DHCP changed it.
#>

param(
    [string]$Url = "",
    [string]$LaptopMac = $env:LAPTOP_MCP_MAC
)

$ErrorActionPreference = "Stop"

$McpConfig = Join-Path $env:USERPROFILE ".gemini\config\mcp_config.json"

if (-not $Url) {
    if (-not (Test-Path $McpConfig)) {
        Write-Error "Config not found: $McpConfig. Pass -Url 'http://<IP>:8765/s/<TOKEN>/app'."
        exit 1
    }
    $cfg = Get-Content -Path $McpConfig -Raw -Encoding UTF8 | ConvertFrom-Json
    $mcpUrl = $cfg.mcpServers.laptop.url
    if (-not $mcpUrl) {
        Write-Error "Entry mcpServers.laptop.url not found in $McpConfig"
        exit 1
    }
    $Url = $mcpUrl -replace '/mcp/?$', '/app'
}

# Parse host/port and verify /health; if unreachable, try ARP lookup by MAC
$uri = [Uri]$Url
$healthUrl = "$($uri.Scheme)://$($uri.Host):$($uri.Port)/health"
$ok = $false
try {
    $resp = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 2
    if ($resp.StatusCode -eq 200) { $ok = $true }
} catch {}

if (-not $ok -and $LaptopMac) {
    Write-Host "[Laptop Remote] $($uri.Host) unreachable; checking LAN ARP for $LaptopMac ..." -ForegroundColor Yellow
    $arpLine = (arp -a) | Select-String -SimpleMatch $LaptopMac | Select-Object -First 1
    if ($arpLine -and ($arpLine.Line -match '(\d+\.\d+\.\d+\.\d+)')) {
        $foundIp = $Matches[1]
        $testHealth = "$($uri.Scheme)://${foundIp}:$($uri.Port)/health"
        try {
            if ((Invoke-WebRequest -Uri $testHealth -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) {
                $Url = $Url -replace [Regex]::Escape($uri.Host), $foundIp
                Write-Host "[Laptop Remote] Rediscovered laptop at $foundIp!" -ForegroundColor Green
                $ok = $true
            }
        } catch {}
    }
}

if (-not $ok) {
    Write-Warning "Laptop did not respond on $healthUrl. Opening app window anyway (check that laptop is powered on)."
}

# Prefer Edge or Chrome in borderless desktop-app mode (--app=...)
$browserCandidates = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
    "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe"
)

$browserExe = $browserCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($browserExe) {
    Start-Process -FilePath $browserExe -ArgumentList @(
        "--app=$Url",
        "--window-size=1440,900"
    )
} else {
    Start-Process $Url
}
