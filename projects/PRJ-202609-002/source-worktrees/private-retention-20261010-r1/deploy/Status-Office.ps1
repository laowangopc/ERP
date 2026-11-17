param([string]$InstanceRoot)
. (Join-Path $PSScriptRoot 'Office-Common.ps1')
if (-not $InstanceRoot) { $InstanceRoot = Join-Path (Get-OfficeRuntimeRoot) 'demo-instance' }
$InstanceRoot = Get-OfficeLocalPath $InstanceRoot
$config = Get-Content -LiteralPath (Join-Path $InstanceRoot 'demo.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$candidate = Get-OfficeCandidate $config.candidate -ControlOnly
& (Join-Path $candidate 'python/python.exe') -I -B (Join-Path $PSScriptRoot 'office_demo.py') status --root $InstanceRoot
if ($LASTEXITCODE -ne 0) { throw 'Owned status check failed.' }
