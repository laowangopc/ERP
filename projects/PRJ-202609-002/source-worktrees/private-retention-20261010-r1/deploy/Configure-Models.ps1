#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01',
    [switch]$Apply,
    [switch]$Recover,
    [switch]$ConfirmCloud,
    [ValidatePattern('^(finance|legal|people|admin)(,(finance|legal|people|admin))*$')]
    [string]$Domains = 'finance,legal,people,admin',
    [ValidateRange(0,1000000)][int]$MaxCalls = 0,
    [ValidateRange(0,1000000000)][int]$TotalTokens = 0,
    [ValidateRange(1,1000000)][int]$ReserveTokens = 4096,
    [string]$VisionModel,
    [string]$ReasoningModel,
    [string]$FallbackModel,
    [string]$KnowledgeOrigin,
    [string]$KnowledgeSourceRoot,
    [switch]$DisableKnowledge
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $Root
if ($cfg.mode -ne 'production') { throw 'Only existing production installations can be configured. Synthetic data is never promoted.' }
$python = Assert-OrdinaryPath (Join-Path $Root 'release\finance\python\python.exe') -Local
$helper = Assert-OrdinaryPath (Join-Path $Root 'release\projects\PRJ-202609-002\integration\deploy\model_migration.py') -Local
if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { throw 'Upgrade the installed package first. Do not reinstall or overwrite business data.' }
if (-not $Recover -and $MaxCalls -eq 0 -and $TotalTokens -eq 0) { throw 'Provide an explicit finite budget: -MaxCalls and/or -TotalTokens. No model request has been sent.' }
if ($Apply -and -not $Recover -and -not $ConfirmCloud) { throw 'Use -ConfirmCloud only after confirming the displayed data scopes. No settings changed.' }
$hasKnowledge = $DisableKnowledge -or $KnowledgeOrigin -or $KnowledgeSourceRoot
if ($Recover -and $hasKnowledge) { throw 'Recovery restores original configuration only; do not combine it with new knowledge options.' }
if ($DisableKnowledge -and ($KnowledgeOrigin -or $KnowledgeSourceRoot)) { throw 'Do not combine -DisableKnowledge with connection options.' }
if (-not $DisableKnowledge -and ($KnowledgeOrigin -or $KnowledgeSourceRoot) -and (-not $KnowledgeOrigin -or -not $KnowledgeSourceRoot)) { throw 'Provide both the same-host knowledge origin and its governed local source root.' }
$arguments = @('-I','-B',$helper,'--root',$Root)
if ($DisableKnowledge) { $arguments += '--disable-knowledge' }
elseif ($KnowledgeOrigin -and $KnowledgeSourceRoot) { $arguments += @('--knowledge-origin',$KnowledgeOrigin,'--knowledge-source-root',$KnowledgeSourceRoot) }
if ($Recover) { $arguments += '--recover' } else {
    $arguments += @('--domains',$Domains,'--reserve-tokens',[string]$ReserveTokens)
    if ($MaxCalls -gt 0) { $arguments += @('--max-calls',[string]$MaxCalls) }
    if ($TotalTokens -gt 0) { $arguments += @('--total-tokens',[string]$TotalTokens) }
    foreach ($pair in @(@('--vision-model',$VisionModel),@('--reasoning-model',$ReasoningModel),@('--fallback-model',$FallbackModel))) {
        if ($pair[1]) { $arguments += @($pair[0],$pair[1]) }
    }
}
function Invoke-ModelMaintenance([string[]]$More = @()) {
    $output = & $python @arguments @More
    $code = $LASTEXITCODE
    if (-not $output) { throw 'No configuration result. Preserve maintenance evidence; do not start the host.' }
    $value = ($output -join "`n") | ConvertFrom-Json
    if ($value.cloud_requests -ne 0) { throw 'Unexpected maintenance result; preserve evidence.' }
    return [pscustomobject]@{ Code=$code; Result=$value }
}
$preview = Invoke-ModelMaintenance
if ($preview.Code -ne 0) { throw 'Configuration preview refused. Keep existing files; inspect the installation before retrying.' }
$preview.Result | ConvertTo-Json -Depth 4
if (-not $Apply -or $preview.Result.status -eq 'unchanged') {
    Write-Host 'Read-only check complete. No service, credential, business data or cloud request was changed.'
    return
}
Assert-Admin
$ownAddress = @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -eq $cfg.address })
if ($ownAddress.Count -ne 1) { throw 'Run this command on the configured center host, not a client or network drive host.' }
$task = Assert-TaskBinding $Root $cfg
$wasRunning = $task.State -eq 'Running'
$install = Assert-OrdinaryPath (Join-Path $Root 'install.json') -Local
$beforeHash = (Get-FileHash -LiteralPath $install -Algorithm SHA256).Hash
# Do not weaken or replace the existing graceful-stop workflow.
& (Join-Path $PSScriptRoot 'Stop-Lan.ps1') -Root $Root
if (-not $?) { throw 'Graceful stop failed. No migration attempted; retain the stopped/failed state and logs.' }
if ((Get-FileHash -LiteralPath $install -Algorithm SHA256).Hash -ne $beforeHash) { throw 'Installation configuration changed during stop. No migration attempted.' }
$task = Assert-TaskBinding $Root $cfg
if ($task.State -eq 'Running') { throw 'Owned task still running. No settings changed.' }
# Requests that finished during graceful stop remain charged in the ledger.
$fresh = Invoke-ModelMaintenance
if ($fresh.Code -ne 0) { throw 'Stopped-state preview refused. Host remains stopped; preserve all evidence.' }
$more = @('--apply')
if (-not $Recover) { $more += @('--confirm-cloud','--expected-revision',$fresh.Result.revision) }
$outcome = Invoke-ModelMaintenance $more
$outcome.Result | ConvertTo-Json -Depth 4
$state = [string]$outcome.Result.status
$pending = Join-Path $Root 'state\model-settings-pending.json'
if ($state -in @('applied','recovered','unchanged','failed-rolled-back') -and -not (Test-Path -LiteralPath $pending)) {
    if ($wasRunning) {
        & (Join-Path $PSScriptRoot 'Start-Lan.ps1') -Root $Root
        if (-not $?) { throw 'Configuration complete but host restart was not confirmed. Run Check-Lan.ps1; do not repeat migration.' }
        Write-Host 'Startup requested. Run Check-Lan.ps1 to verify the local service; no model request was sent by this command.'
    } else { Write-Host 'Configuration complete. Host remains stopped because it was stopped before maintenance.' }
} else { throw 'Maintenance incomplete. Host remains stopped. Keep the pending marker and backups; use -Recover for read-only recovery inspection.' }
if ($outcome.Code -ne 0) { throw 'Migration did not complete; verified original configuration was retained. Preserve the failure receipt.' }
