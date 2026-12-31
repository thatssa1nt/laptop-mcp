#Requires -Version 5.1
<#
.SYNOPSIS
    One-line installer and launcher for laptop-mcp on Windows 10/11.
.EXAMPLE
    [Net.ServicePointManager]::SecurityProtocol = 'Tls12'; irm https://raw.githubusercontent.com/thatssa1nt/laptop-mcp/main/scripts/install.ps1 | iex
#>

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {}

try {
    Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force -ErrorAction SilentlyContinue
} catch {}

$RepoOwner = "thatssa1nt"
$RepoName = "laptop-mcp"
$Branch = "main"
$InstallDir = Join-Path $env:LOCALAPPDATA "laptop-mcp"
$LogFile = Join-Path $InstallDir "install.log"
$ZipUrl = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Branch.zip"

function Write-Step([string]$Msg) {
    $line = "[laptop-mcp] $Msg"
    Write-Host $line -ForegroundColor Cyan
    if (Test-Path $InstallDir) {
        Add-Content -Path $LogFile -Value "$(Get-Date -Format 'HH:mm:ss') $line" -ErrorAction SilentlyContinue
    }
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-UvDownloadUrl {
    $arch = ($env:PROCESSOR_ARCHITECTURE + "").ToUpperInvariant()
    switch ($arch) {
        "ARM64" { return "https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-pc-windows-msvc.zip" }
        "X86"   { return "https://github.com/astral-sh/uv/releases/latest/download/uv-i686-pc-windows-msvc.zip" }
        default { return "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip" }
    }
}

function Install-LocalUv([string]$TargetBinDir) {
    $localUv = Join-Path $TargetBinDir "uv.exe"
    if (Test-Path $localUv) {
        return $localUv
    }

    $existing = Get-Command uv -ErrorAction SilentlyContinue
    if ($existing -and $existing.Source -and (Test-Path $existing.Source)) {
        return $existing.Source
    }

    $uvUrl = Get-UvDownloadUrl
    $tmpDir = Join-Path $env:TEMP ("laptop-mcp-uv-" + [Guid]::NewGuid().ToString("N"))
    $uvZip = Join-Path $tmpDir "uv.zip"
    New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
    New-Item -ItemType Directory -Force -Path $TargetBinDir | Out-Null

    try {
        Write-Step "Downloading standalone uv from $uvUrl ..."
        Invoke-WebRequest -Uri $uvUrl -OutFile $uvZip -UseBasicParsing
        Expand-Archive -Path $uvZip -DestinationPath $tmpDir -Force
        $found = Get-ChildItem -Path $tmpDir -Recurse -Filter "uv.exe" | Select-Object -First 1
        if (-not $found) {
            throw "uv.exe was not found inside downloaded archive."
        }
        Copy-Item -Path $found.FullName -Destination $localUv -Force
        return $localUv
    } finally {
        if (Test-Path $tmpDir) {
            Remove-Item -Path $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

try {
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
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

        # Copy code/scripts without wiping .venv, .bin, or .env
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

    # 3. Get standalone uv.exe (never invokes astral.sh install.ps1 which can 'exit 1' on Restricted ExecutionPolicy)
    $BinDir = Join-Path $InstallDir ".bin"
    $UvExe = Install-LocalUv -TargetBinDir $BinDir
    Write-Step "Using uv: $UvExe"

    # 4. Sync Python runtime & minimal dependencies
    # Note: In PowerShell 5.1, native tools writing progress to stderr can trigger terminating errors under Stop.
    Push-Location $InstallDir
    try {
        Write-Step "Creating lightweight virtual environment and installing dependencies (first run may download Python ~20 MB) ..."
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $UvExe sync --no-dev
            $syncExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($syncExit -ne 0) {
            throw "uv sync failed with exit code $syncExit"
        }
    } finally {
        Pop-Location
    }

    # 5. Launch server with Administrator privileges (auto-elevates via UAC if needed)
    $StartScript = Join-Path $InstallDir "scripts\start.ps1"
    if (Test-IsAdmin) {
        Write-Step "Running with Administrator privileges. Launching server ..."
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $StartScript
    } else {
        Write-Step "Requesting Administrator privileges (UAC) to configure LAN Firewall and start server ..."
        Start-Process powershell.exe -Verb RunAs -ArgumentList @(
            "-NoExit",
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-File", "`"$StartScript`""
        )
        Write-Host ""
        Write-Host "An elevated PowerShell window has opened with your connection URL." -ForegroundColor Green
        Write-Host "To restart later anytime, run: $InstallDir\scripts\start-admin.bat" -ForegroundColor Yellow
    }
} catch {
    Write-Host ""
    Write-Host "[laptop-mcp] ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host $_.ScriptStackTrace -ForegroundColor DarkRed
    if (Test-Path $InstallDir) {
        Add-Content -Path $LogFile -Value "ERROR: $($_.Exception.Message)`n$($_.ScriptStackTrace)" -ErrorAction SilentlyContinue
        Write-Host "Log saved to: $LogFile" -ForegroundColor Yellow
    }
}
