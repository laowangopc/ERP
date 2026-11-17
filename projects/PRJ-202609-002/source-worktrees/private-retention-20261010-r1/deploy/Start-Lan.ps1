#requires -Version 5.1
param([string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
Assert-Admin
$Root = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $Root
$task = Assert-TaskBinding $Root $cfg
if ($task.State -eq 'Running') { throw 'Already running. No second instance started.' }
$pause = Assert-OrdinaryPath (Join-Path $Root 'state\PAUSED') -Local
[IO.File]::WriteAllText($pause, 'false', [Text.UTF8Encoding]::new($false))
Enable-ScheduledTask -TaskName $cfg.task_name -TaskPath '\' | Out-Null
Start-ScheduledTask -TaskName $cfg.task_name -TaskPath '\'
Write-Host 'Startup requested. Run Check-Lan.ps1 to verify readiness.'
