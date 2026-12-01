param(
    [Parameter(Mandatory)][string]$Target,
    [Parameter(Mandatory)][string]$OutDir,
    [string]$Label = 'current',
    [string[]]$Exclude = @()
)
# Dry-merge the working tree (HEAD plus uncommitted edits) with an upstream ref and list conflicted files.
# Uses a temporary index and an unreferenced commit object; no branch, ref or working-tree change.
# Example: -Target refs/upstream-release/v0.23.0 -OutDir ..\_evidence\v023-preview -Label step1
$ErrorActionPreference = 'Continue'
$root = git rev-parse --show-toplevel
Set-Location $root
$targetSha = git rev-parse "$Target^{commit}"
if ($LASTEXITCODE -ne 0) { throw "Cannot resolve $Target" }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$tmpIndex = Join-Path $env:TEMP "omnigent-dryrun-$([guid]::NewGuid()).index"
try {
    $env:GIT_INDEX_FILE = $tmpIndex
    git read-tree HEAD
    $pathspec = @('.') + ($Exclude | ForEach-Object { ":!$_" })
    git add -A -- @pathspec 2>$null
    $tree = git write-tree
} finally {
    Remove-Item Env:GIT_INDEX_FILE -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmpIndex -ErrorAction SilentlyContinue
}
$commit = git -c user.name=dryrun -c user.email=dryrun@local commit-tree $tree -p HEAD -m 'dry-run working tree'
$result = @(git merge-tree --write-tree --name-only --no-messages $commit $targetSha 2>$null)
$conflicts = @($result | Select-Object -Skip 1 | Where-Object { $_ })
$report = Join-Path $OutDir "dry-merge-conflicts-$Label.txt"
$conflicts | Set-Content -LiteralPath $report -Encoding utf8
Write-Output "[$Label] conflicted files vs $Target ($($targetSha.Substring(0, 12))): $($conflicts.Count) -> $report"
$conflicts | Group-Object { ($_ -split '/')[0..1] -join '/' } | Sort-Object Count -Descending |
    Select-Object -First 15 | ForEach-Object { "  $($_.Count)  $($_.Name)" }
