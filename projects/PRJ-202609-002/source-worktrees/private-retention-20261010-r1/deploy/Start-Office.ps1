param([string]$Candidate, [string]$InstanceRoot, [string]$RebindReason, [switch]$NoOpen)
. (Join-Path $PSScriptRoot 'Office-Common.ps1')
if (-not $InstanceRoot) { $InstanceRoot = Join-Path (Get-OfficeRuntimeRoot) 'demo-instance' }
$InstanceRoot = Get-OfficeLocalPath $InstanceRoot
$configPath = Join-Path $InstanceRoot 'demo.json'
if (-not $Candidate) {
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) { throw 'First start requires -Candidate <new assembled candidate>.' }
    $Candidate = (Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json).candidate
}
$Candidate = Get-OfficeCandidate $Candidate
if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
    $null = Invoke-OfficeControl $Candidate @('init', '--candidate', $Candidate, '--root', $InstanceRoot)
} elseif ($RebindReason) {
    $null = Invoke-OfficeControl $Candidate @('rebind', '--candidate', $Candidate, '--root', $InstanceRoot, '--reason', $RebindReason)
}
$state = Invoke-OfficeControl $Candidate @('status', '--root', $InstanceRoot)
if ($state.state -notin @('running', 'starting')) {
    $stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ') + '-' + [Guid]::NewGuid().ToString('N')
    $stdout = Join-Path $InstanceRoot ('logs/supervisor-' + $stamp + '.out.log')
    $stderr = Join-Path $InstanceRoot ('logs/supervisor-' + $stamp + '.err.log')
    $arguments = @('-I', '-B', (Quote-OfficeArgument (Join-Path $Candidate 'projects/PRJ-202609-002/integration/deploy/office_demo.py')),
        'serve', '--root', (Quote-OfficeArgument $InstanceRoot))
    $process = Start-Process -FilePath (Join-Path $Candidate 'python/python.exe') -ArgumentList $arguments -WindowStyle Hidden `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        Start-Sleep -Milliseconds 500
        $process.Refresh()
        $state = Invoke-OfficeControl $Candidate @('status', '--root', $InstanceRoot)
        if ($state.state -eq 'running') { $ready = $true; break }
        if ($process.HasExited) { throw ('Supervisor exited. Preserved log: ' + $stderr) }
    }
    if (-not $ready) { throw ('Still starting. Check Status-Office.ps1 and logs: ' + $stderr) }
}
$state | ConvertTo-Json -Depth 5
if (-not $NoOpen -and $state.state -eq 'running') { Start-Process $state.url -WindowStyle Hidden }
