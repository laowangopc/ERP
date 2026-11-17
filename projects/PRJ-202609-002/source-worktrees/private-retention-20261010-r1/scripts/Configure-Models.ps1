#requires -Version 5.1
# Package-root entry: use only the already installed, dedicated local runtime.
[CmdletBinding()]
param(
    [string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01',
    [switch]$Apply, [switch]$Recover, [switch]$ConfirmCloud,
    [string]$Domains = 'finance,legal,people,admin',
    [int]$MaxCalls = 0, [int]$TotalTokens = 0, [int]$ReserveTokens = 4096,
    [string]$VisionModel, [string]$ReasoningModel, [string]$FallbackModel,
    [string]$KnowledgeOrigin, [string]$KnowledgeSourceRoot, [switch]$DisableKnowledge
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$full = [IO.Path]::GetFullPath($Root)
if (-not $full.StartsWith('D:\CodexRuntime\function-agents-integration\',[StringComparison]::OrdinalIgnoreCase)) {
    throw 'Use the installed local runtime Root, not the extracted package or a network share.'
}
$cursor = $full
while ($cursor) {
    if (Test-Path -LiteralPath $cursor) {
        if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked runtime path refused.' }
    }
    $next = Split-Path $cursor -Parent
    if ($next -eq $cursor) { break }
    $cursor = $next
}
$implementation = Join-Path $full 'release\projects\PRJ-202609-002\integration\deploy\Configure-Models.ps1'
if (-not (Test-Path -LiteralPath $implementation -PathType Leaf)) { throw 'The installed version lacks model migration. Upgrade the full package first; do not reinstall over existing data.' }
& $implementation @PSBoundParameters
if (-not $?) { throw 'Model configuration did not complete. Keep all evidence and the current host state.' }
