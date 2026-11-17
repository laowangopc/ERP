#requires -Version 5.1
param([Parameter(Mandatory=$true)][string]$Root)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
Assert-Admin
$Root = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $Root
$task = Assert-TaskBinding $Root $cfg
# Deliberate maintenance stops are never automatically undone by a backup.
if ($task.State -ne 'Running') { Write-Host 'Instance is stopped; backup cycle skipped.'; exit 0 }
$pause = Join-Path $Root 'state\PAUSED'
if ((Test-Path -LiteralPath $pause) -and (Get-Content -LiteralPath $pause -Raw -Encoding utf8).Trim() -ne 'false') { exit 0 }
$eventPath = Join-Path $Root ('backups\cycle-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
if (Test-Path -LiteralPath $eventPath) { throw 'Backup cycle record already exists.' }
$stopped = $false
$result = [ordered]@{ started_utc=[DateTime]::UtcNow.ToString('o'); backup='not-started'; restart='not-started' }
try {
    & (Join-Path $PSScriptRoot 'Stop-Lan.ps1') -Root $Root
    $stopped = $true
    $volume = Get-Volume -DriveLetter D -ErrorAction Stop
    if ($volume.SizeRemaining -lt 2GB) { throw 'Insufficient backup space. Existing backups retained.' }
    $receipt = & (Join-Path $PSScriptRoot 'Backup-Lan.ps1') -Root $Root -PassThru
    if ($receipt -isnot [pscustomobject] -or $receipt.schema -ne 'function-agents-backup-receipt/1') { throw 'Backup did not return a verified archive receipt.' }
    $result.archive_receipt = $receipt
    $result.backup = 'created'
} catch {
    $result.backup = 'failed'
    throw
} finally {
    try {
        if ($stopped) {
            & (Join-Path $PSScriptRoot 'Start-Lan.ps1') -Root $Root
            $result.restart = 'requested'
        }
    } finally {
        $result.finished_utc = [DateTime]::UtcNow.ToString('o')
        Write-NewUtf8 $eventPath ($result | ConvertTo-Json -Depth 4)
    }
}
