param([string]$InstanceRoot)
. (Join-Path $PSScriptRoot 'Office-Common.ps1')
if (-not $InstanceRoot) { $InstanceRoot = Join-Path (Get-OfficeRuntimeRoot) 'demo-instance' }
$InstanceRoot = Get-OfficeLocalPath $InstanceRoot
# Control code lives in the canonical/assembled source, so stop does not need
# to trust/import a changed application. Python itself is still hash checked.
$config = Get-Content -LiteralPath (Join-Path $InstanceRoot 'demo.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$candidate = Get-OfficeCandidate $config.candidate -ControlOnly
$python = Join-Path $candidate 'python/python.exe'
$script = Join-Path $PSScriptRoot 'office_demo.py'
& $python -I -B $script stop --root $InstanceRoot
if ($LASTEXITCODE -ne 0) { throw 'Owned stop request failed.' }
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    $raw = & $python -I -B $script status --root $InstanceRoot
    if ($LASTEXITCODE -ne 0) { throw 'Owned status check failed.' }
    $state = $raw | ConvertFrom-Json
    if ($state.state -eq 'stopped') { $state | ConvertTo-Json; return }
    Start-Sleep -Milliseconds 500
}
throw 'Stop is still pending. Data and history are preserved; inspect the instance logs.'
