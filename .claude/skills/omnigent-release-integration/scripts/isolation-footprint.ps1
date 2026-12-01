param(
    [Parameter(Mandatory)][string]$Target,
    [Parameter(Mandatory)][string]$OutDir,
    [string]$Base = '',
    [string]$ConflictList = ''
)
# Summarize the fork footprint against the merge base and list fork-modified files that the target
# release also changed. Files on that list that merge cleanly still need a semantic audit.
$ErrorActionPreference = 'Continue'
$root = git rev-parse --show-toplevel
Set-Location $root
$targetSha = git rev-parse "$Target^{commit}"
if (-not $Base) { $Base = git merge-base HEAD $targetSha }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$numstat = @{}
git diff --no-renames --numstat $Base HEAD 2>$null | ForEach-Object {
    $p = $_ -split "`t"
    $numstat[$p[2]] = @([int]($p[0] -replace '-', '0'), [int]($p[1] -replace '-', '0'))
}
$rows = git diff --no-renames --name-status $Base HEAD 2>$null | ForEach-Object {
    $p = $_ -split "`t"
    [pscustomobject]@{ Status = $p[0]; Path = $p[1]; Added = $numstat[$p[1]][0]; Deleted = $numstat[$p[1]][1] }
}
$rows | Export-Csv (Join-Path $OutDir 'footprint.csv') -NoTypeInformation
$upstreamChanged = @(git diff --no-renames --name-only $Base $targetSha 2>$null)
$conflicts = if ($ConflictList -and (Test-Path $ConflictList)) { @(Get-Content $ConflictList) } else { @() }
$modified = @($rows | Where-Object Status -eq 'M')
$overlap = @($modified | Where-Object { $upstreamChanged -contains $_.Path })
$overlapClean = @($overlap | Where-Object { $conflicts -notcontains $_.Path } |
    Sort-Object { $_.Added + $_.Deleted } -Descending)
$overlapClean | ForEach-Object { '+{0} -{1} {2}' -f $_.Added, $_.Deleted, $_.Path } |
    Set-Content (Join-Path $OutDir 'overlap-clean.txt') -Encoding utf8
$rows | Group-Object Status | ForEach-Object {
    '{0}: {1} files, +{2} -{3}' -f $_.Name, $_.Count, ($_.Group | Measure-Object Added -Sum).Sum, ($_.Group | Measure-Object Deleted -Sum).Sum
}
"base $($Base.Substring(0, 12)) -> target $($targetSha.Substring(0, 12)): upstream changed $($upstreamChanged.Count) files"
"fork-modified upstream files: $($modified.Count); also changed upstream: $($overlap.Count); conflicting: $($conflicts.Count)"
"overlap that merges cleanly (semantic audit list): $($overlapClean.Count) -> $(Join-Path $OutDir 'overlap-clean.txt')"
