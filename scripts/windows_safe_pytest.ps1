<#
Run the current native-Windows-safe pytest checks.

This script intentionally separates collection from execution. Collection should
stay broad (`-m "not posix_only"`) so new import-time Windows regressions are
caught early. Execution stays on the stable subset until the broader sweep is
made deterministic.
#>

[CmdletBinding()]
param(
    [switch]$CollectOnly,
    [switch]$StableOnly,
    # Run one of several parts of the stable subset, split by file.
    [int]$Shard = 1,
    [int]$Shards = 1
)

$ErrorActionPreference = 'Stop'

function Invoke-Step {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Name,
        [Parameter(Mandatory = $true)]
        [string[]]$Command
    )

    Write-Host "`n==> $Name" -ForegroundColor Cyan
    Write-Host ("> " + ($Command -join ' ')) -ForegroundColor DarkGray
    & $Command[0] @($Command[1..($Command.Length - 1)])
    if ($LASTEXITCODE -ne 0) {
        throw "Step failed with exit code ${LASTEXITCODE}: $Name"
    }
}

Invoke-Step "import smoke" @('uv', 'run', 'python', '-c', "import omnigent; print('import omnigent OK')")
Invoke-Step "CLI smoke" @('uv', 'run', 'omnigent', '--help')

if (-not $StableOnly) {
    Invoke-Step "broad Windows-safe collection" @('uv', 'run', 'pytest', '-m', 'not posix_only', '--collect-only', '-q')
}

if ($CollectOnly) {
    Write-Host "`nCollection-only mode complete." -ForegroundColor Green
    exit 0
}

$testList = New-TemporaryFile
& uv run python .github/scripts/ci/fork-test-files.py --shard "$Shard/$Shards" | Set-Content -Encoding ascii $testList
if ($LASTEXITCODE -ne 0) { throw 'Could not list the fork test files' }

Invoke-Step "stable Windows unit subset" @(
    'uv', 'run', 'pytest', "@$testList",
    '-m', 'not posix_only',
    '-n', '0', '--reruns', '0', '--timeout=60',
    '-p', 'no:cacheprovider', '-q', '-ra'
)

Write-Host "`nWindows-safe pytest subset complete." -ForegroundColor Green
