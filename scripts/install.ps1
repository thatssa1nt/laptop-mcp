#Requires -Version 5.1
<#
.SYNOPSIS
    One-line installer and launcher for laptop-mcp on Windows 10/11.
.EXAMPLE
    irm https://raw.githubusercontent.com/thatssa1nt/laptop-mcp/main/scripts/install.ps1 | iex
#>

$ErrorActionPreference = "Stop"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {}

$RepoOwner = "thatssa1nt"
$RepoName = "laptop-mcp"
$Branch = "main"
$InstallDir = Join-Path $env:LOCALAPPDATA "laptop-mcp"
$ZipUrl = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Branch.zip"

function Write-Step([string]$Msg) {
    Write-Host "[laptop-mcp] $Msg" -ForegroundColor Cyan
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Refresh-UserPath {
    $extraDirs = @(
        (Join-Path $env:USERPROFILE ".local\bin"),
        (Join-Path $env:USERPROFILE ".cargo\bin"),
        (Join-Path $env:LOCALAPPDATA "uv\bin")
    )
    foreach ($dir in $extraDirs) {
        if ((Test-Path $dir) -and ($env:PATH -notlike "*$dir*")) {
            $env:PATH = "$dir;$env:PATH"
        }
    }
}

Write-Host ""
Write-Host "=== Installing laptop-mcp into $InstallDir ===" -ForegroundColor Green

# 1. Preserve existing .env if updating
$ExistingEnv = $null
$EnvFile = Join-Path $InstallDir ".env"
if (Test-Path $EnvFile) {
    $ExistingEnv = Get-Content -Path $EnvFile -Raw -Encoding UTF8
    Write-Step "Preserving existing .env token/config."
}

# 2. Download and unpack repository ZIP (no Git required)
$TempRoot = Join-Path $env:TEMP ("laptop-mcp-install-" + [Guid]::NewGuid().ToString("N"))
$ZipPath = Join-Path $TempRoot "repo.zip"
New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null

try {
    Write-Step "Downloading $ZipUrl ..."
    Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipPath -UseBasicParsing

    Write-Step "Extracting archive ..."
    Expand-Archive -Path $ZipPath -DestinationPath $TempRoot -Force
    $ExtractedDir = Join-Path $TempRoot "$RepoName-$Branch"
    if (-not (Test-Path $ExtractedDir)) {
        throw "Expected folder $ExtractedDir not found inside archive."
    }

    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

    # Copy code/scripts without wiping .venv or .env
    Get-ChildItem -Path $ExtractedDir -Force | ForEach-Object {
        $dest = Join-Path $InstallDir $_.Name
        if ($_.PSIsContainer) {
            if (Test-Path $dest) {
                Remove-Item -Path $dest -Recurse -Force
            }
            Copy-Item -Path $_.FullName -Destination $dest -Recurse -Force
        } else {
            Copy-Item -Path $_.FullName -Destination $dest -Force
        }
    }
} finally {
    if (Test-Path $TempRoot) {
        Remove-Item -Path $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if ($ExistingEnv) {
    Set-Content -Path $EnvFile -Value $ExistingEnv -NoNewline -Encoding UTF8
}

# 3. Install uv if not present (uv manages portable Python automatically)
Refresh-UserPath
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Step "Installing uv (fast Python package & runtime manager) ..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    Refresh-UserPath
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv installation finished, but 'uv' was not found on PATH. Restart PowerShell and re-run."
}

# 4. Sync Python runtime & minimal dependencies
Push-Location $InstallDir
try {
    Write-Step "Creating lightweight virtual environment and installing dependencies ..."
    & uv sync --no-dev
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

# 5. Launch server with Administrator privileges (auto-elevates via UAC if needed)
$StartScript = Join-Path $InstallDir "scripts\start.ps1"
if (Test-IsAdmin) {
    Write-Step "Running with Administrator privileges. Launching server ..."
    & $StartScript
} else {
    Write-Step "Requesting Administrator privileges (UAC) to configure LAN Firewall and start server ..."
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        "-NoExit",
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$StartScript`""
    )
    Write-Host ""
    Write-Host "An elevated PowerShell window has opened with your connection URL." -ForegroundColor Green
    Write-Host "To restart later anytime, run: $InstallDir\scripts\start-admin.bat" -ForegroundColor Yellow
}
