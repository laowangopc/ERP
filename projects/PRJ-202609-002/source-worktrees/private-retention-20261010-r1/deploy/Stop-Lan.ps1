#requires -Version 5.1
param([string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
Assert-Admin
$Root = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $Root
$task = Assert-TaskBinding $Root $cfg
Disable-ScheduledTask -TaskName $cfg.task_name -TaskPath '\' | Out-Null
$pause = Assert-OrdinaryPath (Join-Path $Root 'state\PAUSED') -Local
[IO.File]::WriteAllText($pause, 'true', [Text.UTF8Encoding]::new($false))
$statusPath = Assert-OrdinaryPath (Join-Path $Root 'state\host-status.json') -Local
if (Test-Path -LiteralPath $statusPath) {
    $status = Get-Content -LiteralPath $statusPath -Encoding utf8 -Raw | ConvertFrom-Json
    if ($status.schema -ne $cfg.schema) { throw 'Unknown process identity. No process was killed.' }
    $stop = Assert-OrdinaryPath (Join-Path $Root 'state\STOP.request') -Local
    [IO.File]::WriteAllText($stop, $status.instance, [Text.UTF8Encoding]::new($false))
}
$deadline = [DateTime]::UtcNow.AddSeconds(50)
do {
    $task = Assert-TaskBinding $Root $cfg
    if ($task.State -ne 'Running') { break }
    Start-Sleep -Milliseconds 500
} while ([DateTime]::UtcNow -lt $deadline)
if ($task.State -eq 'Running') { throw 'Graceful stop timed out. Do not back up or force-kill; preserve logs.' }
Write-Host 'Startup task disabled; owned instance stopped or not running. Data and certificate files retained.'
