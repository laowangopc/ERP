#requires -Version 5.1
param(
    [ValidateSet('finance','legal','people','admin')][string[]]$ModelCloudDomains = @('finance','legal','people','admin'),
    [ValidateRange(1,1000000)][int]$ModelBudgetMaxCalls = 100,
    [ValidateRange(1,1000000000)][int]$ModelBudgetTotalTokens = 100000,
    [switch]$EnableKnowledge,
    [string]$KnowledgeOrigin,
    [string]$KnowledgeSourceRoot
)
$ErrorActionPreference = 'Stop'
try {
    $script = Join-Path $PSScriptRoot 'projects\PRJ-202609-002\integration\deploy\Install-Lan.ps1'
    if (-not (Test-Path -LiteralPath $script -PathType Leaf)) { throw 'Package incomplete. Extract the entire ZIP first.' }
    $harnessOptions = @{}
    $runtimeManifest = Join-Path $PSScriptRoot 'harness\harness-runtime-manifest.json'
    if (Test-Path -LiteralPath $runtimeManifest -PathType Leaf) {
        $harnessOptions = @{ EnableHarness=$true; HarnessModelProvider='siliconflow'; ConfirmCloudModel=$true }
    }
    $knowledgeOptions = @{}
    if ($EnableKnowledge -or $KnowledgeOrigin -or $KnowledgeSourceRoot) {
        $knowledgeOptions = @{ EnableKnowledge=[bool]$EnableKnowledge; KnowledgeOrigin=$KnowledgeOrigin; KnowledgeSourceRoot=$KnowledgeSourceRoot }
    }
    & $script -Install -Production -InstanceName 'production-01' -ModelCloudDomains $ModelCloudDomains -ModelBudgetMaxCalls $ModelBudgetMaxCalls -ModelBudgetTotalTokens $ModelBudgetTotalTokens @harnessOptions @knowledgeOptions
    if (-not $?) { throw 'Installation failed.' }
    Write-Host 'Waiting for the new service (up to 60 seconds)...'
    $check = Join-Path $PSScriptRoot 'projects\PRJ-202609-002\integration\deploy\Check-Lan.ps1'
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        Start-Sleep -Seconds 3
        try { & $check; Write-Host 'Service check passed. See START-HERE.md for client certificate setup.'; exit 0 } catch { $lastFailure = $_.Exception.Message }
    } while ([DateTime]::UtcNow -lt $deadline)
    throw ('Installation files are preserved, but service is not ready: ' + $lastFailure)
} catch {
    Write-Host ('STOPPED: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'Do not delete any existing data. Run on 192.168.1.10 as administrator; preserve this output.'
    exit 1
}
