#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^release-[0-9]{8}-[0-9]{6}-[0-9a-f]{12}$')][string]$BackupId,
    [string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01',
    [switch]$Apply,
    [ValidatePattern('^[A-Za-z0-9_.@ -]{1,80}$')][string]$Actor = 'admin',
    [ValidateLength(0,240)][string]$Reason = '本人核对备份版本后执行回退'
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'Common.ps1')

function Remove-Staging([string]$Path) {
    if (Test-Path -LiteralPath $Path -PathType Container) {
        $resolved = Assert-OrdinaryPath $Path -Local
        if (-not $resolved.StartsWith('D:\CodexRuntime\function-agents-integration\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Staging path escaped the dedicated runtime.' }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}

$rootFull = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $rootFull
$null = Assert-TaskBinding $rootFull $cfg
$currentRelease = Assert-OrdinaryPath (Join-Path $rootFull 'release') -Local
$current = Read-LanManifest $currentRelease
$backupRoot = Assert-OrdinaryPath (Join-Path $rootFull ('backups\releases\' + $BackupId)) -Local
$targetRelease = Assert-OrdinaryPath (Join-Path $backupRoot 'release') -Local
$savedInstall = Assert-OrdinaryPath (Join-Path $backupRoot 'install.json') -Local
if (-not (Test-Path -LiteralPath $targetRelease -PathType Container) -or -not (Test-Path -LiteralPath $savedInstall -PathType Leaf)) { throw 'Release backup is incomplete; no change made.' }
$null = Verify-LanPackage $targetRelease
$target = Read-LanManifest $targetRelease
if ($target.manifest_sha256 -eq $current.manifest_sha256) { throw 'The selected rollback release is already active.' }
$operationId = [guid]::NewGuid().ToString('N')
$startedUtc = [DateTime]::UtcNow.ToString('o')
$stageRoot = Assert-OrdinaryPath (Join-Path $rootFull ('state\rollback-staging\' + $operationId)) -Local
$stageRelease = Join-Path $stageRoot 'release'
$baseOperation = @{
    schema='function-agents-release-operation/1'; operation='rollback'; from_version=$current.version; to_version=$target.version
    from_manifest_sha256=$current.manifest_sha256; to_manifest_sha256=$target.manifest_sha256
    started_utc=$startedUtc; finished_utc=$null; status='started'; reason=$Reason; actor=$Actor; backup_id=$BackupId; operation_id=$operationId
}

Write-Host 'Release rollback preflight PASS.'
Write-Host ('  Current: ' + $current.version + ' / ' + $current.manifest_sha256)
Write-Host ('  Target:  ' + $target.version + ' / ' + $target.manifest_sha256)
Write-Host ('  Source:  ' + $BackupId + ' (candidate and install record already verified)')
Write-Host '  Preserved: state, data, secrets, certificates and scheduled-task identity.'
if (-not $Apply) {
    Write-Host 'Check only. Re-run with -Apply after reviewing the target hash; no files, task or service were changed.'
    exit 0
}

Assert-Admin
$swapped = $false
$currentBackup = Join-Path $backupRoot ('rollback-current-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$currentInstallBackup = Join-Path $currentBackup 'install.json'
try {
    if (Test-Path -LiteralPath $currentBackup) { throw 'Rollback destination already exists; no change made.' }
    [IO.Directory]::CreateDirectory((Split-Path -Path $stageRoot -Parent)) | Out-Null
    [IO.Directory]::CreateDirectory($stageRoot) | Out-Null
    Copy-Item -LiteralPath $targetRelease -Destination $stageRelease -Recurse -Force:$false
    $null = Verify-LanPackage $stageRelease
    Write-ReleaseOperation $rootFull $baseOperation
    [IO.Directory]::CreateDirectory($currentBackup) | Out-Null
    Copy-Item -LiteralPath (Join-Path $rootFull 'install.json') -Destination $currentInstallBackup -Force:$false
    Move-Item -LiteralPath $currentRelease -Destination $currentBackup -Force:$false
    Move-Item -LiteralPath $stageRelease -Destination $currentRelease -Force:$false
    $swapped = $true
    $null = Verify-LanPackage $currentRelease
    $saved = Get-Content -LiteralPath $savedInstall -Encoding utf8 -Raw | ConvertFrom-Json
    Write-AtomicUtf8Json (Join-Path $rootFull 'install.json') $saved $rootFull
    & (Join-Path $PSScriptRoot 'Start-Lan.ps1') -Root $rootFull
    & (Join-Path $PSScriptRoot 'Check-Lan.ps1') -Root $rootFull
    $baseOperation.status = 'success'
    $baseOperation.finished_utc = [DateTime]::UtcNow.ToString('o')
    Write-ReleaseOperation $rootFull $baseOperation
    Remove-Staging $stageRoot
    Write-Host ('Rollback completed and health check passed. Previous release retained under ' + $BackupId + '\rollback-current-* .')
    exit 0
} catch {
    $failure = $_.Exception.Message
    $baseOperation.status = 'failed'
    $baseOperation.finished_utc = [DateTime]::UtcNow.ToString('o')
    $baseOperation.reason = ('回退失败：' + $failure)
    try { Write-ReleaseOperation $rootFull $baseOperation } catch { Write-Host 'Could not append failure record; preserve the installation directory.' -ForegroundColor Red }
    if (-not $swapped) { Write-Host ('ROLLBACK_NOT_APPLIED: ' + $failure) -ForegroundColor Red; throw }
    $recoverySucceeded = $false
    try {
        & (Join-Path $PSScriptRoot 'Stop-Lan.ps1') -Root $rootFull
        Move-Item -LiteralPath $currentRelease -Destination (Join-Path $backupRoot 'failed-rollback-release') -Force:$false
        Move-Item -LiteralPath $currentBackup -Destination $currentRelease -Force:$false
        $oldInstall = Join-Path $rootFull 'install.json'
        Copy-Item -LiteralPath $currentInstallBackup -Destination $oldInstall -Force
        & (Join-Path $PSScriptRoot 'Start-Lan.ps1') -Root $rootFull
        & (Join-Path $PSScriptRoot 'Check-Lan.ps1') -Root $rootFull
        Write-ReleaseOperation $rootFull @{
            schema='function-agents-release-operation/1'; operation='rollback'; from_version=$target.version; to_version=$current.version
            from_manifest_sha256=$target.manifest_sha256; to_manifest_sha256=$current.manifest_sha256
            started_utc=$startedUtc; finished_utc=[DateTime]::UtcNow.ToString('o'); status='success'; reason='回退健康检查失败，已恢复原运行版本并通过检查。'
            actor=$Actor; backup_id=$BackupId; operation_id=([guid]::NewGuid().ToString('N'))
        }
        $recoverySucceeded = $true
    } catch {
        $recoverySucceeded = $false
    }
    if ($recoverySucceeded) {
        Write-Host 'ROLLBACK_RESTORED: target failed health check; original release restored.' -ForegroundColor Yellow
        throw $failure
    }
    try {
        Write-ReleaseOperation $rootFull @{
            schema='function-agents-release-operation/1'; operation='rollback'; from_version=$target.version; to_version=$current.version
            from_manifest_sha256=$target.manifest_sha256; to_manifest_sha256=$current.manifest_sha256
            started_utc=$startedUtc; finished_utc=[DateTime]::UtcNow.ToString('o'); status='rollback_failed'; reason='回退失败后恢复原版本未通过，请保留目录并人工处理。'
            actor=$Actor; backup_id=$BackupId; operation_id=([guid]::NewGuid().ToString('N'))
        }
    } catch { }
    Write-Host 'ROLLBACK_RECOVERY_FAILED. Do not retry or delete directories; preserve logs and release copies.' -ForegroundColor Red
    throw
}
