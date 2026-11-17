#requires -Version 5.1
[CmdletBinding()]
param([string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $Root
$null = Verify-LanPackage (Join-Path $Root 'release')
$task = Assert-TaskBinding $Root $cfg
$statusPath = Join-Path $Root 'state\host-status.json'
if (-not (Test-Path -LiteralPath $statusPath)) { throw 'Startup has not written a status file yet.' }
$status = Get-Content -LiteralPath $statusPath -Encoding utf8 -Raw | ConvertFrom-Json
if ($status.schema -ne $cfg.schema -or $status.portal -ne "https://$($cfg.address):$($cfg.portal_port)" -or $status.finance -ne "https://$($cfg.address):$($cfg.finance_port)") { throw 'Instance identity or public URLs do not match install.' }
if ($status.state -ne 'running') { throw "Instance state is $($status.state); inspect state\*.log before retrying." }
$ca = Join-Path $Root 'state\tls\pki\authorities\local\root.crt'
if (-not (Test-Path -LiteralPath $ca -PathType Leaf)) { throw 'HTTPS gateway has not issued its local CA yet.' }
$python = Join-Path $Root 'release\finance\python\python.exe'
& $python -I -B (Join-Path $PSScriptRoot 'check_lan.py') $Root
if ($LASTEXITCODE -ne 0) { throw 'HTTPS service verification failed. Preserve service logs.' }
Write-Host "LAN workspace is running at $($status.portal). Finance: $($status.finance)."
Write-Host "Certificate root: $ca (install this certificate on each client only after checking its fingerprint; no automatic trust was performed)."
Write-Host ('Certificate file SHA256: ' + (Get-FileHash -LiteralPath $ca -Algorithm SHA256).Hash)
