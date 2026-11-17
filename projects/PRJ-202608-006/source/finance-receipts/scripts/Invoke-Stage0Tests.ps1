[CmdletBinding()]
param(
    [string]$EvidenceRoot = (Join-Path 'C:\Temp' ("finance-stage0-task14-" + [guid]::NewGuid().ToString("N")))
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

if (-not [IO.Path]::IsPathFullyQualified($EvidenceRoot) -or $EvidenceRoot -notmatch '^[A-Za-z]:[\\/]') {
    throw 'Evidence root must be a new absolute local path'
}
$EvidenceRoot = [IO.Path]::GetFullPath($EvidenceRoot)
if (Test-Path -LiteralPath $EvidenceRoot) {
    throw "Evidence root already exists: $EvidenceRoot"
}
$parent = Split-Path -Parent $EvidenceRoot
if (-not (Test-Path -LiteralPath $parent -PathType Container)) { throw 'Evidence parent must exist' }
$cursor = Get-Item -LiteralPath $parent -Force
while ($null -ne $cursor) {
    if (($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Evidence ancestors must be ordinary directories' }
    $cursor = $cursor.Parent
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$appRoot = Join-Path $projectRoot 'app'
$fixturesRoot = Join-Path $projectRoot 'fixtures'
if ($EvidenceRoot.StartsWith($projectRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Evidence must be outside the project' }
New-Item -ItemType Directory -Path $EvidenceRoot -ErrorAction Stop | Out-Null
$env:TEMP = Join-Path $EvidenceRoot 'process-temp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Path $env:TEMP -ErrorAction Stop | Out-Null
$env:WZ_FINANCE_DATA_ROOT = Join-Path $EvidenceRoot 'alembic-data'
$env:WZ_FINANCE_LIVE_CLOUD = '0'
$env:PYTHONUTF8 = '1'
$env:UV_OFFLINE = '1'
$checks = Join-Path $appRoot 'tests/e2e/evidence_checks.py'

function Invoke-LoggedStage {
    param([string]$Name, [scriptblock]$Command)
    $logPath = Join-Path $EvidenceRoot "$Name.log"
    $global:LASTEXITCODE = 0
    & $Command 2>&1 | Tee-Object -FilePath $logPath
    if ($LASTEXITCODE -ne 0) { throw "Stage failed: $Name" }
}

Push-Location $appRoot
try {
    Invoke-LoggedStage '01-uv-lock-check' { uv lock --check --offline }
    Invoke-LoggedStage '02-uv-sync-locked' { uv sync --locked --all-groups --offline }
    Invoke-LoggedStage '02a-source-freeze' { uv run --locked python $checks freeze $projectRoot "$EvidenceRoot\source-sha256.json" }
    Invoke-LoggedStage '03-fixtures-verify' { uv run --locked python "$fixturesRoot\generate_samples.py" --output-root $fixturesRoot --verify }
    Invoke-LoggedStage '04-pytest-offline' { uv run --locked pytest -q --ignore tests/e2e/test_playwright_review.py --ignore tests/e2e/test_playwright_workbench.py --basetemp "$EvidenceRoot\pytest-basetemp" --junitxml "$EvidenceRoot\pytest-offline.xml" }
    Invoke-LoggedStage '05-playwright' { uv run --locked pytest tests/e2e/test_playwright_review.py tests/e2e/test_playwright_workbench.py -q --basetemp "$EvidenceRoot\playwright-basetemp" --junitxml "$EvidenceRoot\pytest-playwright.xml" }
    Invoke-LoggedStage '06-alembic-upgrade' { uv run --locked alembic upgrade head }
    Invoke-LoggedStage '07-alembic-check' { uv run --locked alembic check }
    Invoke-LoggedStage '08-fixtures-recheck' { uv run --locked python "$fixturesRoot\generate_samples.py" --output-root $fixturesRoot --verify }
    foreach ($scan in @('fixtures', 'app/src', 'scripts')) {
        $scanRoot = Join-Path $projectRoot $scan
        Invoke-LoggedStage ('09-scan-' + $scan.Replace('/', '-')) { uv run --locked python $checks scan $scanRoot }
    }
    Invoke-LoggedStage '10-coverage' { uv run --locked python $checks coverage $EvidenceRoot }
    Invoke-LoggedStage '11-source-unchanged' { uv run --locked python $checks unchanged $projectRoot "$EvidenceRoot\source-sha256.json" }
    $hashes = Get-ChildItem -LiteralPath $EvidenceRoot -File | ForEach-Object { [pscustomobject]@{file=$_.Name; sha256=(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()} }
    $hashes | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $EvidenceRoot 'evidence-sha256.json') -Encoding utf8NoBOM
}
finally {
    Pop-Location
}

Write-Output 'Offline and actual-process checks completed. Stage 0 acceptance remains INCOMPLETE; see offline-status.json for external gates.'
