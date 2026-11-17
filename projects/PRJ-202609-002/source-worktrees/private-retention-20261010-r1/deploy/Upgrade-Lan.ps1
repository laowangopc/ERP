#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Package,
    [string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01',
    [switch]$Apply,
    [ValidatePattern('^[A-Za-z0-9_.@ -]{1,80}$')][string]$Actor = 'admin',
    [ValidateLength(0,240)][string]$Reason = '本人核对候选发布包后执行整包升级'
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
$packageFull = Assert-OrdinaryPath $Package -Local
if ($packageFull.TrimEnd('\').StartsWith(($rootFull.TrimEnd('\') + '\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Candidate package must not be inside the installed instance.' }
$currentRelease = Assert-OrdinaryPath (Join-Path $rootFull 'release') -Local
$current = Read-LanManifest $currentRelease
$null = Verify-LanPackage $packageFull
$candidate = Read-LanManifest $packageFull
if ($candidate.manifest_sha256 -eq $current.manifest_sha256) { throw 'Candidate package is identical to the installed release.' }
$now = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupId = 'release-' + $now + '-' + $current.manifest_sha256.Substring(0,12)
$backupRoot = Assert-OrdinaryPath (Join-Path $rootFull ('backups\releases\' + $backupId)) -Local
$backupRelease = Join-Path $backupRoot 'release'
$backupInstall = Join-Path $backupRoot 'install.json'
$stageRoot = Assert-OrdinaryPath (Join-Path $rootFull ('state\upgrade-staging\' + $backupId)) -Local
$stageRelease = Join-Path $stageRoot 'release'
$operationId = [guid]::NewGuid().ToString('N')

Write-Host 'Release upgrade preflight PASS.'
Write-Host ('  Current:   ' + $current.version + ' / ' + $current.manifest_sha256)
Write-Host ('  Candidate: ' + $candidate.version + ' / ' + $candidate.manifest_sha256)
Write-Host ('  Backup:    ' + $backupId + ' (existing release and install record retained)')
Write-Host '  Preserved: state, data, secrets, certificates and existing scheduled-task identity.'
Write-Host '  Required:  stop, copy and verify the complete candidate package, then health-check before success.'
if (-not $Apply) {
    Write-Host 'Check only. Re-run with -Apply after reviewing the candidate hash; no files, task or service were changed.'
    exit 0
}

Assert-Admin
$swapped = $false
$started = $false
$startedUtc = [DateTime]::UtcNow.ToString('o')
$baseOperation = @{
    schema='function-agents-release-operation/1'; operation='upgrade'; from_version=$current.version; to_version=$candidate.version
    from_manifest_sha256=$current.manifest_sha256; to_manifest_sha256=$candidate.manifest_sha256
    started_utc=$startedUtc; finished_utc=$null; status='started'; reason=$Reason; actor=$Actor; backup_id=$backupId; operation_id=$operationId
}
Write-ReleaseOperation $rootFull $baseOperation
try {
    if (Test-Path -LiteralPath $backupRoot) { throw 'Release backup target already exists; no change made.' }
    [IO.Directory]::CreateDirectory((Split-Path -Path $backupRoot -Parent)) | Out-Null
    [IO.Directory]::CreateDirectory($backupRoot) | Out-Null
    Assert-OrdinaryPath $backupRoot -Local | Out-Null
    Copy-Item -LiteralPath (Join-Path $rootFull 'install.json') -Destination $backupInstall -Force:$false
    [IO.Directory]::CreateDirectory((Split-Path -Path $stageRoot -Parent)) | Out-Null
    [IO.Directory]::CreateDirectory($stageRoot) | Out-Null
    Copy-Item -LiteralPath $packageFull -Destination $stageRelease -Recurse -Force:$false
    $null = Verify-LanPackage $stageRelease
    & (Join-Path $PSScriptRoot 'Stop-Lan.ps1') -Root $rootFull
    Move-Item -LiteralPath $currentRelease -Destination $backupRelease -Force:$false
    Move-Item -LiteralPath $stageRelease -Destination $currentRelease -Force:$false
    $swapped = $true
    $null = Verify-LanPackage $currentRelease
    $cfg.manifest_sha256 = $candidate.manifest_sha256
    $cfg.release_version = $candidate.version
    $cfg.last_operation_id = $operationId
    $cfg.last_operation_utc = [DateTime]::UtcNow.ToString('o')
    Write-AtomicUtf8Json (Join-Path $rootFull 'install.json') $cfg $rootFull
    & (Join-Path $PSScriptRoot 'Start-Lan.ps1') -Root $rootFull
    $started = $true
    & (Join-Path $PSScriptRoot 'Check-Lan.ps1') -Root $rootFull
    $baseOperation.status = 'success'
    $baseOperation.finished_utc = [DateTime]::UtcNow.ToString('o')
    Write-ReleaseOperation $rootFull $baseOperation
    Remove-Staging $stageRoot
    Write-Host ('Upgrade completed and health check passed. Backup retained as ' + $backupId + '.')
    exit 0
} catch {
    $failure = $_.Exception.Message
    $baseOperation.status = 'failed'
    $baseOperation.finished_utc = [DateTime]::UtcNow.ToString('o')
    $baseOperation.reason = ('升级失败：' + $failure)
    try { Write-ReleaseOperation $rootFull $baseOperation } catch { Write-Host 'Could not append failure record; preserve the installation directory.' -ForegroundColor Red }
    if (-not $swapped) {
        Write-Host ('UPGRADE_NOT_APPLIED: ' + $failure) -ForegroundColor Red
        Write-Host 'The old release was not moved. Preserve the staging directory for diagnosis.'
        throw
    }
    $rollbackSucceeded = $false
    try {
        if ($started) { & (Join-Path $PSScriptRoot 'Stop-Lan.ps1') -Root $rootFull }
        $failedRelease = Join-Path $backupRoot 'failed-release'
        if (Test-Path -LiteralPath $failedRelease) { throw 'Failed-release target already exists; automatic rollback stopped.' }
        Move-Item -LiteralPath $currentRelease -Destination $failedRelease -Force:$false
        Move-Item -LiteralPath $backupRelease -Destination $currentRelease -Force:$false
        Copy-Item -LiteralPath $backupInstall -Destination (Join-Path $rootFull 'install.json') -Force
        & (Join-Path $PSScriptRoot 'Start-Lan.ps1') -Root $rootFull
        & (Join-Path $PSScriptRoot 'Check-Lan.ps1') -Root $rootFull
        Write-ReleaseOperation $rootFull @{
            schema='function-agents-release-operation/1'; operation='rollback'; from_version=$candidate.version; to_version=$current.version
            from_manifest_sha256=$candidate.manifest_sha256; to_manifest_sha256=$current.manifest_sha256
            started_utc=$startedUtc; finished_utc=[DateTime]::UtcNow.ToString('o'); status='success'; reason='升级健康检查失败，已自动恢复上一版并通过检查。'
            actor=$Actor; backup_id=$backupId; operation_id=([guid]::NewGuid().ToString('N'))
        }
        $rollbackSucceeded = $true
    } catch {
        $rollbackSucceeded = $false
    }
    if ($rollbackSucceeded) {
        Write-Host ('UPGRADE_ROLLED_BACK: ' + $failure) -ForegroundColor Yellow
        Write-Host ('Previous release restored and health check passed. Failed candidate retained under ' + $backupId + '\failed-release.')
        throw $failure
    }
    try {
        Write-ReleaseOperation $rootFull @{
            schema='function-agents-release-operation/1'; operation='rollback'; from_version=$candidate.version; to_version=$current.version
            from_manifest_sha256=$candidate.manifest_sha256; to_manifest_sha256=$current.manifest_sha256
            started_utc=$startedUtc; finished_utc=[DateTime]::UtcNow.ToString('o'); status='rollback_failed'; reason='升级失败后自动恢复未通过，请保留目录并人工处理。'
            actor=$Actor; backup_id=$backupId; operation_id=([guid]::NewGuid().ToString('N'))
        }
    } catch { }
    Write-Host 'UPGRADE_ROLLBACK_FAILED. Do not retry or delete directories; preserve logs and both release copies.' -ForegroundColor Red
    throw
}
