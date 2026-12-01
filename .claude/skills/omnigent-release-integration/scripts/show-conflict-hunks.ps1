param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)][string]$Target,
    [Parameter(Mandatory)][string]$OutDir,
    [string]$Base = ''
)
# Read-only 3-way merge of the working copy of $Path (ours) against the merge base and $Target,
# with LF-normalized inputs. Reports the conflict block count and writes the blocks to a file.
$ErrorActionPreference = 'Stop'
$root = git rev-parse --show-toplevel
Set-Location $root
$targetSha = git rev-parse "$Target^{commit}"
if (-not $Base) { $Base = git merge-base HEAD $targetSha }
$hunkDir = Join-Path $OutDir 'hunks'
New-Item -ItemType Directory -Force -Path $hunkDir | Out-Null
$work = Join-Path $env:TEMP "hunk-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $enc = [Text.UTF8Encoding]::new($false)
    $ours = Join-Path $work 'ours'; $orig = Join-Path $work 'base'; $theirs = Join-Path $work 'target'
    [IO.File]::WriteAllText($ours, ([IO.File]::ReadAllText((Resolve-Path $Path)) -replace "`r`n", "`n"), $enc)
    foreach ($pair in @(@($orig, $Base), @($theirs, $targetSha))) {
        # Write raw blob bytes; PowerShell would otherwise decode git output with the console code page.
        cmd /c "git cat-file blob $($pair[1]):$Path > `"$($pair[0])`" 2>nul"
        if ($LASTEXITCODE -ne 0) { [IO.File]::WriteAllText($pair[0], '', $enc) }
        [IO.File]::WriteAllText($pair[0], ([IO.File]::ReadAllText($pair[0], $enc) -replace "`r`n", "`n"), $enc)
    }
    $merged = @(git merge-file -p --diff3 -L ours -L base -L target $ours $orig $theirs)
    $report = [Collections.Generic.List[string]]::new()
    $inside = $false
    for ($i = 0; $i -lt $merged.Count; $i++) {
        if ($merged[$i] -like '<<<<<<< ours*') {
            $inside = $true
            $report.Add("@@ line ~$i")
            foreach ($c in $merged[[Math]::Max(0, $i - 3)..([Math]::Max(0, $i - 1))]) { $report.Add("  $c") }
        }
        if ($inside) { $report.Add($merged[$i]) }
        if ($merged[$i] -like '>>>>>>> target*') { $inside = $false; $report.Add('') }
    }
    $name = ($Path -replace '[\\/]', '__') + '.conflicts.txt'
    $report | Set-Content -LiteralPath (Join-Path $hunkDir $name) -Encoding utf8
    $blocks = @($merged | Where-Object { $_ -like '<<<<<<< ours*' }).Count
    Write-Output "$Path -> $blocks conflict block(s), report: $(Join-Path $hunkDir $name)"
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force
}
