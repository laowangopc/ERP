#requires -Version 7.0
[CmdletBinding()]
param([string]$DataRoot='D:\CodexRuntime\function-agents-integration\user-test-01', [int]$Port=8872, [int]$FinancePort=8873)
$ErrorActionPreference='Stop'
$taskManifest = Join-Path $PSScriptRoot 'integration-manifest.json'
$taskManifestPin = (Get-FileHash -LiteralPath $taskManifest -Algorithm SHA256).Hash.ToLowerInvariant()
& (Join-Path $PSScriptRoot 'Verify-Package.ps1')
if ((Get-FileHash -LiteralPath $taskManifest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $taskManifestPin) { throw '发布包在校验时发生变化，请停止并重新核对。' }
& (Join-Path $PSScriptRoot 'projects\PRJ-202609-002\integration\Start-Test.ps1') -DataRoot $DataRoot -Port $Port -FinancePort $FinancePort -ReleaseManifestSha256 $taskManifestPin
