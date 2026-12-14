# Sync repo to ECS, restart service, health-check, and record step timings.
# Usage (from repo root, on Windows host):
#   powershell -ExecutionPolicy Bypass -File deploy\deploy_with_timing.ps1
# Writes deploy\timings.json locally and copies it to the server deploy dir.

param(
    [string]$Server   = "115.175.72.194",
    [string]$User     = "root",
    [string]$Remote   = "/opt/lungcare",
    [int]$Port        = 8098,
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
$target = "$User@$Server"
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$steps = New-Object System.Collections.ArrayList

function Step($name, [scriptblock]$body) {
    $s = [System.Diagnostics.Stopwatch]::StartNew()
    & $body
    if ($LASTEXITCODE -ne 0) { throw "step failed: $name (exit $LASTEXITCODE)" }
    $s.Stop()
    [void]$steps.Add([ordered]@{ name = $name; seconds = [math]::Round($s.Elapsed.TotalSeconds, 2) })
    Write-Host ("==> {0}: {1}s" -f $name, [math]::Round($s.Elapsed.TotalSeconds, 2))
}

Write-Host "target: $target`:$Remote"

Step "code_sync" {
    $dirs = Get-ChildItem -Directory $RepoRoot | Where-Object { $_.Name -in @("api", "web", "tests", "model", "deploy", "tools") } | ForEach-Object { $_.FullName }
    if ($dirs.Count -gt 0) {
        & ssh $target "mkdir -p $Remote"
        & scp -r -q @dirs "${target}:${Remote}/"
    }
}

Step "cases_sync" {
    $cases = Join-Path $RepoRoot "data\cases"
    & ssh $target "mkdir -p $Remote/data/cases"
    & scp -r -q "$cases\." "${target}:${Remote}/data/cases/"
}

Step "docs_sync" {
    foreach ($f in @("requirements.txt", "README.md")) {
        $p = Join-Path $RepoRoot $f
        if (Test-Path $p) { & scp -q $p "${target}:${Remote}/" }
    }
}

Step "restart" {
    & ssh $target "systemctl restart lungcare"
    Start-Sleep -Seconds 3
}

Step "healthz" {
    $probe = @"
set -e
systemctl is-active lungcare
curl -s --max-time 8 http://127.0.0.1:$Port/api/healthz
echo
curl -s --max-time 8 http://127.0.0.1:$Port/api/cases | head -c 160
echo
"@
    & ssh $target $probe
    if ($LASTEXITCODE -ne 0) { throw "healthz probe failed" }
}

$sw.Stop()
$result = [ordered]@{
    started_at    = (Get-Date).ToString("o")
    steps         = $steps
    total_seconds = [math]::Round($sw.Elapsed.TotalSeconds, 2)
}
$out = Join-Path $RepoRoot "deploy\timings.json"
$result | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $out
& scp -q $out "${target}:${Remote}/deploy/timings.json"
Write-Host "timings written: $out"
Get-Content $out -Raw
