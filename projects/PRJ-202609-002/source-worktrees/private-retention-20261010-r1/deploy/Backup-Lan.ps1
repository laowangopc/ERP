#requires -Version 5.1
param([string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01', [string]$Output = '', [switch]$PassThru)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Assert-OrdinaryPath $Root -Local
$cfg = Read-Install $Root
Assert-TaskBinding $Root $cfg | Out-Null
if (-not $Output) { $Output = Join-Path $Root ('backups\lan-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.zip') }
$Output = [IO.Path]::GetFullPath($Output)
if (-not $Output.StartsWith((Join-Path $Root 'backups\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Backup output must stay in this installation backups directory.' }
$Output = Assert-OrdinaryPath $Output -Local
$python = Join-Path $Root 'release\finance\python\python.exe'
$moduleRoot = Join-Path $Root 'release\projects\PRJ-202609-002\integration'
$nativeOutput = @(& $python -I -B (Join-Path $moduleRoot 'deploy\recovery.py') backup (Join-Path $Root 'data') $Output)
if ($LASTEXITCODE -ne 0) { throw 'Backup was not created. Stop the instance and preserve logs.' }
if ($nativeOutput.Count -ne 1 -or $nativeOutput[0] -isnot [string] -or $nativeOutput[0].Length -gt 16384) { throw 'Backup output receipt is invalid. Preserve existing backups.' }
try { $nativeReceipt = $nativeOutput[0] | ConvertFrom-Json } catch { throw 'Backup output receipt is invalid. Preserve existing backups.' }
if ($nativeReceipt -isnot [pscustomobject] -or @($nativeReceipt.PSObject.Properties).Count -ne 3) { throw 'Backup output receipt is invalid. Preserve existing backups.' }
$names = @($nativeReceipt.PSObject.Properties.Name)
if ('path' -notin $names -or 'files' -notin $names -or 'sha256' -notin $names) { throw 'Backup output receipt is incomplete. Preserve existing backups.' }
if ($nativeReceipt.path -isnot [string] -or [string]::IsNullOrWhiteSpace($nativeReceipt.path) -or [IO.Path]::GetFullPath($nativeReceipt.path) -ne $Output) { throw 'Backup output receipt belongs to another path.' }
if (($nativeReceipt.files -isnot [int] -and $nativeReceipt.files -isnot [long]) -or $nativeReceipt.files -lt 1 -or $nativeReceipt.sha256 -isnot [string] -or $nativeReceipt.sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'Backup output receipt has invalid file count or digest.' }
$Output = Assert-OrdinaryPath $Output -Local
if (-not (Test-Path -LiteralPath $Output -PathType Leaf)) { throw 'Backup archive is missing despite the native receipt.' }
$stream = $null
$hasher = $null
try {
    # Deny writes/deletion while the newly created archive is being hashed.
    $stream = [IO.File]::Open($Output, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    $archiveBytes = $stream.Length
    if ($archiveBytes -lt 1) { throw 'Backup archive is empty.' }
    $hasher = [Security.Cryptography.SHA256]::Create()
    $actualDigest = [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-','').ToLowerInvariant()
    if ($actualDigest -cne $nativeReceipt.sha256 -or $stream.Length -ne $archiveBytes) { throw 'Backup archive does not match its native receipt.' }
} finally {
    if ($hasher) { $hasher.Dispose() }
    if ($stream) { $stream.Dispose() }
}
if ($PassThru) {
    [pscustomobject]@{
        schema = 'function-agents-backup-receipt/1'
        archive_name = [IO.Path]::GetFileName($Output)
        bytes = $archiveBytes
        files = $nativeReceipt.files
        sha256 = $actualDigest
        verified_utc = [DateTime]::UtcNow.ToString('o')
    }
} else {
    # Keep the existing standalone CLI output contract after verification.
    Write-Output $nativeOutput[0]
}
