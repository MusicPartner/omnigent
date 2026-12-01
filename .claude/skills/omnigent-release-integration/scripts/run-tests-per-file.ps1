param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string[]]$Tests,
    [Parameter(Mandatory)][string]$OutDir,
    [int]$Throttle = 4,
    [int]$FileTimeoutSeconds = 600,
    [string]$Baseline = ''
)
# Run one pytest process per test file (no xdist), so a native-Windows worker crash or hang is
# isolated to its file, then summarize failures from JUnit. With -Baseline, list failures that are
# not in that earlier run. Requires PowerShell 7 (ForEach-Object -Parallel).
$ErrorActionPreference = 'Continue'
$root = git rev-parse --show-toplevel
$runDir = Join-Path $OutDir $Name
New-Item -ItemType Directory -Force -Path $runDir | Out-Null
# `pwsh -File` passes 'a','b' as one string, so also accept comma-separated paths.
$Tests = @($Tests | ForEach-Object { $_ -split ',' } | Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() })
$files = foreach ($t in $Tests) {
    $p = Join-Path $root $t
    if (Test-Path $p -PathType Container) { Get-ChildItem $p -Recurse -Filter 'test_*.py' | ForEach-Object FullName }
    elseif (Test-Path $p -PathType Leaf) { (Resolve-Path $p).Path }
    else { Write-Warning "Test path not found: $t" }
}
$files | ForEach-Object -ThrottleLimit $Throttle -Parallel {
    $root = $using:root; $runDir = $using:runDir; $limit = $using:FileTimeoutSeconds
    $rel = $_.Substring($root.Length + 1).Replace('\', '__')
    $env:PYTHONUTF8 = '1'
    $proc = Start-Process -FilePath (Join-Path $root '.venv\Scripts\python.exe') -WorkingDirectory $root -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput "$runDir\$rel.log" -RedirectStandardError "$runDir\$rel.err" `
        -ArgumentList '-m', 'pytest', $_, '-q', '--reruns', '0', '--timeout', '120', '-p', 'no:cacheprovider', '--junitxml', "$runDir\$rel.xml"
    if (-not $proc.WaitForExit($limit * 1000)) { Stop-Process -Id $proc.Id -Force; 'FILE-TIMEOUT' | Add-Content "$runDir\$rel.log" }
}
function Get-Failures([string]$dir) {
    Get-ChildItem $dir -Filter *.xml | ForEach-Object {
        [xml]$x = Get-Content $_.FullName
        $x.SelectNodes('//testcase[failure or error]') | ForEach-Object { "$($_.classname)::$($_.name)" }
    } | Sort-Object -Unique
}
$total = (Get-ChildItem $runDir -Filter *.xml | ForEach-Object { ([xml](Get-Content $_.FullName)).SelectNodes('//testcase').Count } | Measure-Object -Sum).Sum
$failures = @(Get-Failures $runDir)
$missing = @($files | Where-Object { -not (Test-Path (Join-Path $runDir (($_.Substring($root.Length + 1).Replace('\', '__')) + '.xml'))) })
$failures | Set-Content (Join-Path $OutDir "$Name-failures.txt") -Encoding utf8
"[$Name] files $($files.Count), testcases $total, failing $($failures.Count), files without JUnit $($missing.Count)"
$missing | ForEach-Object { "  no JUnit: $($_.Substring($root.Length + 1))" }
if ($Baseline) {
    $base = @(Get-Failures (Join-Path $OutDir $Baseline))
    $new = @($failures | Where-Object { $base -notcontains $_ })
    "new vs ${Baseline}: $($new.Count)"
    $new | Select-Object -First 40 | ForEach-Object { "  NEW $_" }
}
