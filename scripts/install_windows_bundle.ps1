#Requires -Version 5.1
<#
Install an Omnigent Windows artifact bundle produced by the fork release workflow.

This follows current upstream's canonical wheel-install model: `uv tool install`.
The exact core/client/UI wheels shipped beside this script are installed into an
isolated uv tool environment, and the wheel's console-script metadata creates
both omni.exe and omnigent.exe in the tool bin directory.

Windows system certificates are used during installation by default. Pass
-NoSystemCertificates to use uv's bundled certificate roots instead.
#>

param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Programs\Omnigent"),
    [switch]$NoPath,
    [switch]$SkipPsmux,
    [switch]$NoSystemCertificates
)

$ErrorActionPreference = "Stop"
if ($InstallDir -match '^\s*--') {
    throw "InstallDir must be a filesystem path, not a command-line option. Use -NoSystemCertificates to disable system certificate use."
}
. (Join-Path $PSScriptRoot "windows_bundle_state.ps1")
$bundleState = Get-OmnigentBundleState $InstallDir -ForInstall
$InstallDir = $bundleState.Prefix
# 3.12.4+ gives mkdir(mode=0o700) an owner-only DACL, which private Codex homes rely on.
$script:PythonVersion = ">=3.12.4,<3.13"
$script:BundleRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:WheelDir = Join-Path $script:BundleRoot "wheels"
# Same versions as the MSI and CI use.
$script:UvVersion = "0.13.4"
$script:PsmuxVersion = "3.4.0"

function Write-Step([string]$Message) {
    Write-Host "==> $Message"
}

function Test-Command([string]$Name) {
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Resolve-Uv {
    $existing = Get-Command uv -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        return $existing.Source
    }

    if (-not (Test-Command "winget")) {
        throw "uv is required and was not found. Install it with 'winget install --id Astral-sh.Uv -e', then rerun this installer."
    }

    Write-Step "Installing uv with winget"
    & winget install --id Astral-sh.Uv -e --version $script:UvVersion --accept-package-agreements --accept-source-agreements --disable-interactivity
    if ($LASTEXITCODE -ne 0) {
        throw "winget could not install uv (exit code $LASTEXITCODE)."
    }

    $wingetLinks = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"
    if (Test-Path $wingetLinks) {
        $env:PATH = "$wingetLinks;$env:PATH"
    }
    $installed = Get-Command uv -ErrorAction SilentlyContinue
    if ($null -eq $installed) {
        $candidate = Join-Path $wingetLinks "uv.exe"
        if (Test-Path $candidate) {
            return $candidate
        }
        throw "uv was installed but is not visible on PATH. Open a new PowerShell and rerun the installer."
    }
    return $installed.Source
}

function Ensure-Psmux {
    if ($SkipPsmux) {
        Write-Step "Skipping optional psmux installation"
        return
    }
    if (Test-Command "psmux") {
        Write-Step "psmux is already installed"
        return
    }
    if (-not (Test-Command "winget")) {
        Write-Warning "psmux is not installed and winget is unavailable. Omnigent will run, but native managed terminals require psmux."
        return
    }

    Write-Step "Installing psmux for native managed terminals"
    & winget install --id marlocarlo.psmux -e --version $script:PsmuxVersion --accept-package-agreements --accept-source-agreements --disable-interactivity
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "psmux installation failed (exit code $LASTEXITCODE). The server can still run, but native managed terminals may be unavailable."
        return
    }
    $wingetLinks = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"
    if (Test-Path $wingetLinks) {
        $env:PATH = "$wingetLinks;$env:PATH"
    }
}

function Add-UserPathEntry([string]$Dir) {
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($current) {
        $parts = @($current.Split(";") | Where-Object {
            -not [string]::IsNullOrWhiteSpace($_) -and
            -not [string]::Equals($_.TrimEnd("\"), $Dir.TrimEnd("\"), [System.StringComparison]::OrdinalIgnoreCase)
        })
    }
    $newPath = (@($Dir) + $parts) -join ";"
    if (-not [string]::Equals($current, $newPath, [System.StringComparison]::OrdinalIgnoreCase)) {
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Step "Added or prioritized $Dir at the front of the current user's PATH"
    }
    $processParts = @($env:PATH -split ";" | Where-Object {
        -not [string]::IsNullOrWhiteSpace($_) -and
        -not [string]::Equals($_.TrimEnd("\"), $Dir.TrimEnd("\"), [System.StringComparison]::OrdinalIgnoreCase)
    })
    $env:PATH = (@($Dir) + $processParts) -join ";"
}

if (-not (Test-Path $script:WheelDir)) {
    throw "Bundle wheel directory not found: $script:WheelDir"
}

$allWheels = @(Get-ChildItem $script:WheelDir -Filter "*.whl" -File)
$coreWheels = @($allWheels | Where-Object { $_.Name -match '^omnigent-[0-9].*\.whl$' })
$clientWheels = @($allWheels | Where-Object { $_.Name -match '^omnigent_client-[0-9].*\.whl$' })
$uiWheels = @($allWheels | Where-Object { $_.Name -match '^omnigent_ui_sdk-[0-9].*\.whl$' })
if ($coreWheels.Count -ne 1 -or $clientWheels.Count -ne 1 -or $uiWheels.Count -ne 1) {
    throw "Expected exactly one core, client SDK, and UI SDK wheel. Found core=$($coreWheels.Count), client=$($clientWheels.Count), ui=$($uiWheels.Count)."
}
$coreWheel = $coreWheels[0].FullName
$clientWheel = $clientWheels[0].FullName
$uiWheel = $uiWheels[0].FullName

Assert-OmnigentBundleChecksums $script:BundleRoot
$constraintsFile = Join-Path $script:BundleRoot "constraints.txt"
Assert-OmnigentNoRunningBundleProcess $InstallDir

$uv = Resolve-Uv
$toolDir = Join-Path $InstallDir "tools"
$binDir = Join-Path $InstallDir "bin"
New-Item -ItemType Directory -Force $InstallDir | Out-Null

Write-Step "Installing Omnigent from the bundled wheels with uv tool"
$previousUvSystemCerts = $env:UV_SYSTEM_CERTS
$previousUvToolDir = $env:UV_TOOL_DIR
$previousUvToolBinDir = $env:UV_TOOL_BIN_DIR
try {
    $env:UV_TOOL_DIR = $toolDir
    $env:UV_TOOL_BIN_DIR = $binDir
    $env:UV_SYSTEM_CERTS = if ($NoSystemCertificates) { "false" } else { "true" }
    & $uv tool install --force --python $script:PythonVersion --constraints $constraintsFile --with $clientWheel --with $uiWheel $coreWheel
    $uvInstallExitCode = $LASTEXITCODE
}
finally {
    if ($null -eq $previousUvSystemCerts) {
        Remove-Item Env:\UV_SYSTEM_CERTS -ErrorAction SilentlyContinue
    } else {
        $env:UV_SYSTEM_CERTS = $previousUvSystemCerts
    }
    if ($null -eq $previousUvToolDir) {
        Remove-Item Env:\UV_TOOL_DIR -ErrorAction SilentlyContinue
    } else {
        $env:UV_TOOL_DIR = $previousUvToolDir
    }
    if ($null -eq $previousUvToolBinDir) {
        Remove-Item Env:\UV_TOOL_BIN_DIR -ErrorAction SilentlyContinue
    } else {
        $env:UV_TOOL_BIN_DIR = $previousUvToolBinDir
    }
}
if ($uvInstallExitCode -ne 0) {
    throw "uv tool install could not install the artifact wheels."
}

$omniExe = Join-Path $binDir "omni.exe"
$omnigentExe = Join-Path $binDir "omnigent.exe"
if (-not (Test-Path $omniExe)) {
    throw "Installation completed without creating the upstream-compatible omni.exe entry point: $omniExe"
}
if (-not (Test-Path $omnigentExe)) {
    throw "Installation completed without creating the omnigent.exe entry point: $omnigentExe"
}

Write-Step "Verifying the installed upstream-compatible CLI entry points"
& $omniExe --version
if ($LASTEXITCODE -ne 0) {
    throw "Installed omni.exe failed its version smoke test."
}
& $omniExe --help *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Installed omni.exe failed its help smoke test."
}
& $omnigentExe --version
if ($LASTEXITCODE -ne 0) {
    throw "Installed omnigent.exe failed its version smoke test."
}

Write-OmnigentBundleReceipt $InstallDir
if (-not $NoPath) {
    Add-UserPathEntry $binDir
}
Ensure-Psmux

Write-Host ""
Write-Host "Omnigent installed successfully."
Write-Host "omni.exe: $omniExe"
Write-Host "omnigent.exe: $omnigentExe"
if ($NoPath) {
    Write-Host "Run: $omniExe --version"
} else {
    Write-Host "Open a new PowerShell and run: omni --version"
}
Write-Host "Start the server with: omni server"
Write-Host "Then start a host in another PowerShell with: omni host --server http://localhost:6767"
