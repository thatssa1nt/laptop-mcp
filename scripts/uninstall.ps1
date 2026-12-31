#Requires -Version 5.1
<#
.SYNOPSIS
    Removes laptop-mcp Windows Firewall rules and local installation directory.
#>

$ErrorActionPreference = "SilentlyContinue"

$InstallDir = Join-Path $env:LOCALAPPDATA "laptop-mcp"

Write-Host "[laptop-mcp] Removing firewall rules..." -ForegroundColor Cyan
Get-NetFirewallRule -DisplayName "LaptopMCP-LAN-*" | Remove-NetFirewallRule

if (Test-Path $InstallDir) {
    Write-Host "[laptop-mcp] Removing $InstallDir ..." -ForegroundColor Cyan
    Remove-Item -Path $InstallDir -Recurse -Force
}

Write-Host "[laptop-mcp] Uninstalled cleanly." -ForegroundColor Green
