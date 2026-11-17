[CmdletBinding()]
param(
    [Parameter(DontShow)]
    [string]$ValidationHarnessRoot,

    [Parameter(DontShow)]
    [string]$ValidationProjectRoot,

    [Parameter(DontShow)]
    [ValidateSet(
        'before-stage-write',
        'during-stage-write',
        'plugin-execution',
        'after-profile-publish',
        'final-validation',
        'cleanup-stage',
        'rollback-withdraw-profile',
        'rollback-restore-profile',
        'post-move-backup-profile',
        'post-move-backup-preset',
        'post-move-publish-profile',
        'post-move-publish-preset',
        'post-move-withdraw-profile',
        'post-move-withdraw-preset',
        'post-move-restore-profile',
        'post-move-restore-preset',
        'cleanup-publish-after-prior-file-delete',
        'cleanup-publish-after-child-directory-delete',
        'cleanup-publish-before-owner-delete',
        'cleanup-publish-after-owner-delete',
        'cleanup-publish-before-root-delete',
        'cleanup-publish-permanent-before-root-delete',
        'root-stage-after-create',
        'root-stage-after-owner-write',
        'root-stage-before-owner-inspect',
        'root-publish-after-create',
        'root-publish-after-owner-write',
        'root-publish-before-owner-inspect'
    )]
    [string]$ValidationFailurePoint
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
Set-StrictMode -Version Latest

$projectId = 'PRJ-202608-006'
$markerName = '.managed-by-prj-202608-006'
$integrityName = '.finance-integrity.json'
$operationOwnerName = '.finance-operation-owner'
$expectedDshVersion = '0.1.0-rc.7'
$workspaceContent = "packages:`n  - .`n`nnodeLinker: hoisted`nautoInstallPeers: false`n"
$lockContent = "lockfileVersion: '9.0'`n"
$scriptProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$roleRoot = [System.IO.Path]::GetFullPath((Join-Path $scriptProjectRoot '..\..'))
$defaultHarnessRoot = Join-Path $roleRoot '技术资产\deepseek-harness'
$injectedFailures = [System.Collections.Generic.HashSet[string]]::new(
    [System.StringComparer]::OrdinalIgnoreCase
)

$productionHashes = [ordered]@{
    'profile/cordis.patch.yml' = 'd3f0092d1bf9c15870b850b118ae20c968012bfdf465e5ac433efe8841ad477f'
    'preset/agent.cordis.yml' = 'c47f45585d17a3006be225f889d13560aff3bc37c23cb8bbf3a00270984a8431'
    'plugin/package.json' = 'df9c247bc0f4312b7759eb1768ea450efafc8040cb5cd26c1d2844cc71133328'
    'plugin/package-lock.json' = '48928450bddeae943fa2dfc2c6bcc19b18f806f559765df07b8c7371ecf004ba'
    'plugin/src/index.ts' = 'c41ddcb279679084b873c12d818d62bd13a73a4f7fd8e59930a3de6b32583da2'
    'plugin/lib/index.js' = '95c71d4318a8085b014ae1d6cf2f8edc95e30d92b4ebf139b4c1672c6e286089'
    'plugin/lib/index.d.ts' = 'eaf0dd8e7503a903fd4621abc807ab8978f622042ffe7fd4fc8fa525d574336b'
}

if (-not ('FinanceHarness.NativePath' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace FinanceHarness {
    public sealed class NativePath {
        [StructLayout(LayoutKind.Sequential)]
        private struct BY_HANDLE_FILE_INFORMATION {
            public uint FileAttributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME CreationTime;
            public System.Runtime.InteropServices.ComTypes.FILETIME LastAccessTime;
            public System.Runtime.InteropServices.ComTypes.FILETIME LastWriteTime;
            public uint VolumeSerialNumber;
            public uint FileSizeHigh;
            public uint FileSizeLow;
            public uint NumberOfLinks;
            public uint FileIndexHigh;
            public uint FileIndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFileW(
            string name, uint access, uint share, IntPtr security,
            uint creation, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetFileInformationByHandle(
            SafeFileHandle handle, out BY_HANDLE_FILE_INFORMATION information);

        public static string Inspect(string path) {
            const uint OPEN_EXISTING = 3;
            const uint FILE_SHARE_ALL = 7;
            const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
            const uint FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;
            string nativePath = path.StartsWith(@"\\?\") ? path :
                (path.StartsWith(@"\\") ? @"\\?\UNC\" + path.Substring(2) : @"\\?\" + path);
            using (SafeFileHandle handle = CreateFileW(
                nativePath, 0, FILE_SHARE_ALL, IntPtr.Zero, OPEN_EXISTING,
                FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                IntPtr.Zero)) {
                if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                BY_HANDLE_FILE_INFORMATION info;
                if (!GetFileInformationByHandle(handle, out info)) {
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                }
                ulong index = ((ulong)info.FileIndexHigh << 32) | info.FileIndexLow;
                return String.Format(
                    "{0:x8}:{1:x16}:{2}:{3:x8}",
                    info.VolumeSerialNumber, index, info.NumberOfLinks, info.FileAttributes);
            }
        }
    }
}
'@
}

function Resolve-ValidationPath {
    param([Parameter(Mandatory)][string]$Path)

    $resolved = [System.IO.Path]::GetFullPath($Path)
    $validationRoots = @('C:\Temp', 'D:\CodexRuntime\PRJ-202608-006') | ForEach-Object {
        [System.IO.Path]::GetFullPath($_) + [System.IO.Path]::DirectorySeparatorChar
    }
    if (-not ($validationRoots | Where-Object {
        $resolved.StartsWith($_, [System.StringComparison]::OrdinalIgnoreCase)
    })) {
        throw 'validation overrides must remain under an approved project test root'
    }
    return $resolved.TrimEnd('\')
}

function Get-NativeInspection {
    param([Parameter(Mandatory)][string]$Path)
    return [FinanceHarness.NativePath]::Inspect([System.IO.Path]::GetFullPath($Path))
}

function Test-PathExistsNoFollow {
    param([Parameter(Mandatory)][string]$Path)
    try {
        Get-Item -LiteralPath $Path -ErrorAction Stop | Out-Null
        return $true
    }
    catch [System.Management.Automation.ItemNotFoundException] {
        return $false
    }
}

function Assert-SafeComponents {
    param([Parameter(Mandatory)][string]$Path)

    $full = [System.IO.Path]::GetFullPath($Path)
    $root = [System.IO.Path]::GetPathRoot($full)
    $current = $root.TrimEnd('\')
    foreach ($component in $full.Substring($root.Length).Split(
        [System.IO.Path]::DirectorySeparatorChar,
        [System.StringSplitOptions]::RemoveEmptyEntries
    )) {
        $current = Join-Path $current $component
        if (-not (Test-PathExistsNoFollow -Path $current)) {
            continue
        }
        $inspection = Get-NativeInspection -Path $current
        $fields = $inspection.Split(':')
        $attributes = [Convert]::ToUInt32($fields[3], 16)
        if (($attributes -band [uint32][System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "path component is a reparse point: $current"
        }
    }
}

function Assert-NormalFile {
    param(
        [Parameter(Mandatory)][string]$Path,
        [switch]$SingleLink
    )

    Assert-SafeComponents -Path $Path
    if (-not [System.IO.File]::Exists($Path)) {
        throw "required file is unavailable: $Path"
    }
    $inspection = Get-NativeInspection -Path $Path
    $fields = $inspection.Split(':')
    if ($SingleLink -and [uint32]$fields[2] -ne 1) {
        throw "file has multiple hard links: $Path"
    }
}

function Assert-NormalDirectory {
    param([Parameter(Mandatory)][string]$Path)

    Assert-SafeComponents -Path $Path
    if (-not [System.IO.Directory]::Exists($Path)) {
        throw "required directory is unavailable: $Path"
    }
}

function Get-Sha256 {
    param([Parameter(Mandatory)][string]$Path)
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}

function Write-NewUtf8File {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$Content
    )

    Assert-SafeComponents -Path (Split-Path -Parent $Path)
    if (Test-PathExistsNoFollow -Path $Path) {
        throw "refusing to overwrite a staged destination: $Path"
    }
    $encoding = [System.Text.UTF8Encoding]::new($false)
    $bytes = $encoding.GetBytes($Content)
    $stream = [System.IO.File]::Open(
        $Path,
        [System.IO.FileMode]::CreateNew,
        [System.IO.FileAccess]::Write,
        [System.IO.FileShare]::None
    )
    try {
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    }
    finally {
        $stream.Dispose()
    }
}

function Invoke-InjectedFailure {
    param([Parameter(Mandatory)][string]$Point)
    if ($validationMode -and $ValidationFailurePoint -eq $Point -and
        $injectedFailures.Add($Point)) {
        throw "injected validation failure: $Point"
    }
}

function Assert-OperationRootBoundary {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$HomeRoot,
        [Parameter(Mandatory)][string]$OperationId,
        [Parameter(Mandatory)][ValidateSet('stage', 'publish')][string]$Kind
    )

    $operationHome = [System.IO.Path]::GetFullPath($HomeRoot).TrimEnd('\')
    $full = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    $expected = [System.IO.Path]::GetFullPath(
        (Join-Path $operationHome ".finance-$Kind-$OperationId")
    ).TrimEnd('\')
    if (-not $full.Equals($expected, [System.StringComparison]::OrdinalIgnoreCase) -or
        -not ([System.IO.Path]::GetDirectoryName($full)).Equals(
            $operationHome,
            [System.StringComparison]::OrdinalIgnoreCase
        ) -or
        $full.Equals(
            [System.IO.Path]::GetPathRoot($full).TrimEnd('\'),
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
        throw "refusing broad or non-operation path: $Path"
    }
    Assert-SafeComponents -Path $operationHome
}

function Get-OperationOwnerContent {
    param(
        [Parameter(Mandatory)][string]$OperationId,
        [Parameter(Mandatory)][ValidateSet('stage', 'publish')][string]$Kind
    )
    return "$projectId`n$OperationId`n$Kind`n"
}

function New-OwnedOperationRoot {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$HomeRoot,
        [Parameter(Mandatory)][string]$OperationId,
        [Parameter(Mandatory)][ValidateSet('stage', 'publish')][string]$Kind
    )

    Assert-OperationRootBoundary -Path $Path -HomeRoot $HomeRoot -OperationId $OperationId -Kind $Kind
    if (Test-PathExistsNoFollow -Path $Path) {
        throw "operation staging collision: $Path"
    }
    $rootCreated = $false
    $rootIdentity = $null
    $owner = Join-Path $Path $operationOwnerName
    $ownerWriteCompleted = $false
    try {
        [System.IO.Directory]::CreateDirectory($Path) | Out-Null
        $rootCreated = $true
        $rootIdentity = Get-NativeInspection -Path $Path
        Invoke-InjectedFailure -Point "root-$Kind-after-create"
        Assert-NormalDirectory -Path $Path
        if ((Get-NativeInspection -Path $Path) -ne $rootIdentity) {
            throw "operation root identity changed during creation: $Path"
        }
        Write-NewUtf8File -Path $owner -Content (
            Get-OperationOwnerContent -OperationId $OperationId -Kind $Kind
        )
        $ownerWriteCompleted = $true
        Invoke-InjectedFailure -Point "root-$Kind-after-owner-write"
        Invoke-InjectedFailure -Point "root-$Kind-before-owner-inspect"
        Assert-NormalFile -Path $owner -SingleLink
        return [pscustomobject]@{
            RootIdentity = $rootIdentity
            OwnerIdentity = Get-NativeInspection -Path $owner
        }
    }
    catch {
        $creationError = $_.Exception.Message
        $cleanupError = $null
        if ($rootCreated -and (Test-PathExistsNoFollow -Path $Path)) {
            try {
                Assert-OperationRootBoundary `
                    -Path $Path `
                    -HomeRoot $HomeRoot `
                    -OperationId $OperationId `
                    -Kind $Kind
                if ($null -eq $rootIdentity) {
                    throw 'new operation root identity was not captured'
                }
                Assert-NormalDirectory -Path $Path
                if ((Get-NativeInspection -Path $Path) -ne $rootIdentity) {
                    throw "new operation root identity changed: $Path"
                }
                $entries = @(Get-ChildItem -LiteralPath $Path -Force)
                foreach ($entry in $entries) {
                    if (-not $entry.FullName.Equals(
                        $owner,
                        [System.StringComparison]::OrdinalIgnoreCase
                    )) {
                        throw "new operation root gained an unexpected child: $($entry.FullName)"
                    }
                    Assert-NormalFile -Path $owner -SingleLink
                    if ($ownerWriteCompleted -and [System.IO.File]::ReadAllText(
                        $owner,
                        [System.Text.Encoding]::UTF8
                    ) -ne (Get-OperationOwnerContent -OperationId $OperationId -Kind $Kind)) {
                        throw "new operation owner content changed: $owner"
                    }
                    [System.IO.File]::Delete($owner)
                }
                if (@(Get-ChildItem -LiteralPath $Path -Force).Count -ne 0) {
                    throw "new operation root is not empty: $Path"
                }
                Assert-NormalDirectory -Path $Path
                if ((Get-NativeInspection -Path $Path) -ne $rootIdentity) {
                    throw "new operation root identity changed before cleanup: $Path"
                }
                [System.IO.Directory]::Delete($Path, $false)
            }
            catch {
                $cleanupError = $_.Exception.Message
            }
        }
        if ($null -ne $cleanupError) {
            throw "$creationError$([System.Environment]::NewLine)operation root creation cleanup failed; residue: $Path$([System.Environment]::NewLine)$cleanupError"
        }
        throw $creationError
    }
}

function Move-NormalDirectory {
    param(
        [Parameter(Mandatory)][string]$Source,
        [Parameter(Mandatory)][string]$Destination,
        [Parameter(Mandatory)][string]$ExpectedIdentity,
        [Parameter(Mandatory)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Journal,
        [Parameter(Mandatory)][string]$JournalEntry,
        [string]$PostMoveFailurePoint
    )

    Assert-NormalDirectory -Path $Source
    if ((Get-NativeInspection -Path $Source) -ne $ExpectedIdentity) {
        throw "source directory identity changed before move: $Source"
    }
    $destinationParent = Split-Path -Parent $Destination
    Assert-NormalDirectory -Path $destinationParent
    Assert-SafeComponents -Path $Destination
    if (Test-PathExistsNoFollow -Path $Destination) {
        throw "refusing to overwrite move destination: $Destination"
    }
    [System.IO.Directory]::Move($Source, $Destination)
    $Journal.Add($JournalEntry)
    if (-not [string]::IsNullOrWhiteSpace($PostMoveFailurePoint)) {
        Invoke-InjectedFailure -Point $PostMoveFailurePoint
    }
    Assert-NormalDirectory -Path $Destination
    if ((Get-NativeInspection -Path $Destination) -ne $ExpectedIdentity) {
        throw "directory identity changed during move: $Destination"
    }
}

function Test-ExpectedDirectoryIdentity {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$ExpectedIdentity
    )

    if (-not (Test-PathExistsNoFollow -Path $Path)) {
        return $false
    }
    Assert-NormalDirectory -Path $Path
    return (Get-NativeInspection -Path $Path) -eq $ExpectedIdentity
}

function Remove-OwnedOperationTree {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$HomeRoot,
        [Parameter(Mandatory)][string]$OperationId,
        [Parameter(Mandatory)][ValidateSet('stage', 'publish')][string]$Kind,
        [Parameter(Mandatory)][string]$RootIdentity,
        [Parameter(Mandatory)][string]$OwnerIdentity
    )

    Assert-OperationRootBoundary -Path $Path -HomeRoot $HomeRoot -OperationId $OperationId -Kind $Kind
    Assert-NormalDirectory -Path $Path
    if ((Get-NativeInspection -Path $Path) -ne $RootIdentity) {
        throw "operation root identity changed: $Path"
    }
    $owner = Join-Path $Path $operationOwnerName
    $ownerExists = Test-PathExistsNoFollow -Path $owner

    # A previous attempt may have removed the owner and then failed to remove
    # the root. Only the captured, completely empty root is safe to retry in
    # that state.
    if (-not $ownerExists) {
        $ownerlessEntries = @(Get-ChildItem -LiteralPath $Path -Force)
        if ($ownerlessEntries.Count -ne 0) {
            throw "operation owner is missing while children remain: $Path"
        }
        if ($Kind -eq 'publish') {
            Invoke-InjectedFailure -Point 'cleanup-publish-before-root-delete'
            if ($validationMode -and
                $ValidationFailurePoint -eq 'cleanup-publish-permanent-before-root-delete') {
                throw 'injected validation failure: cleanup-publish-permanent-before-root-delete'
            }
        }
        Assert-NormalDirectory -Path $Path
        if ((Get-NativeInspection -Path $Path) -ne $RootIdentity) {
            throw "operation root identity changed before retry deletion: $Path"
        }
        [System.IO.Directory]::Delete($Path, $false)
        return
    }

    Assert-NormalFile -Path $owner -SingleLink
    if ((Get-NativeInspection -Path $owner) -ne $OwnerIdentity -or
        [System.IO.File]::ReadAllText($owner, [System.Text.Encoding]::UTF8) -ne
        (Get-OperationOwnerContent -OperationId $OperationId -Kind $Kind)) {
        throw "operation ownership changed: $Path"
    }

    $allowedTopLevel = if ($Kind -eq 'stage') {
        @($operationOwnerName, 'profiles')
    }
    else {
        @(
            $operationOwnerName,
            'new-profile',
            'new-preset',
            'prior-profile',
            'prior-preset',
            'failed-profile',
            'failed-preset'
        )
    }
    $entries = [System.Collections.Generic.List[object]]::new()
    $pending = [System.Collections.Generic.Stack[string]]::new()
    $pending.Push($Path)
    while ($pending.Count -gt 0) {
        $current = $pending.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $current -Force) {
            Assert-SafeComponents -Path $item.FullName
            $inspection = Get-NativeInspection -Path $item.FullName
            $fields = $inspection.Split(':')
            $attributes = [Convert]::ToUInt32($fields[3], 16)
            if (($attributes -band [uint32][System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "operation tree contains a reparse point: $($item.FullName)"
            }
            $relative = $item.FullName.Substring($Path.Length).TrimStart('\').Replace('\', '/')
            $topLevel = $relative.Split('/')[0]
            if ($topLevel -notin $allowedTopLevel) {
                throw "operation tree contains an unexpected child: $($item.FullName)"
            }
            $isDirectory = ($attributes -band [uint32][System.IO.FileAttributes]::Directory) -ne 0
            if (-not $isDirectory -and [uint32]$fields[2] -ne 1) {
                throw "operation tree file has multiple hard links: $($item.FullName)"
            }
            if ($item.FullName.Equals($owner, [System.StringComparison]::OrdinalIgnoreCase)) {
                continue
            }
            $entries.Add([pscustomobject]@{
                FullName = $item.FullName
                Identity = $inspection
                IsDirectory = $isDirectory
            })
            if ($isDirectory) {
                $pending.Push($item.FullName)
            }
        }
    }

    $priorFileFailureInjected = $false
    foreach ($entry in @($entries | Where-Object { -not $_.IsDirectory } |
        Sort-Object -Property @{ Expression = { $_.FullName.Length }; Descending = $true })) {
        Assert-SafeComponents -Path $entry.FullName
        if ((Get-NativeInspection -Path $entry.FullName) -ne $entry.Identity) {
            throw "operation file identity changed before deletion: $($entry.FullName)"
        }
        [System.IO.File]::Delete($entry.FullName)
        $relative = $entry.FullName.Substring($Path.Length).TrimStart('\').Replace('\', '/')
        if ($Kind -eq 'publish' -and -not $priorFileFailureInjected -and
            $relative.StartsWith('prior-profile/', [System.StringComparison]::OrdinalIgnoreCase)) {
            $priorFileFailureInjected = $true
            Invoke-InjectedFailure -Point 'cleanup-publish-after-prior-file-delete'
        }
    }
    $directoryFailureInjected = $false
    foreach ($entry in @($entries | Where-Object { $_.IsDirectory } |
        Sort-Object -Property @{ Expression = { $_.FullName.Length }; Descending = $true })) {
        Assert-SafeComponents -Path $entry.FullName
        if ((Get-NativeInspection -Path $entry.FullName) -ne $entry.Identity) {
            throw "operation directory identity changed before deletion: $($entry.FullName)"
        }
        [System.IO.Directory]::Delete($entry.FullName, $false)
        if ($Kind -eq 'publish' -and -not $directoryFailureInjected) {
            $directoryFailureInjected = $true
            Invoke-InjectedFailure -Point 'cleanup-publish-after-child-directory-delete'
        }
    }
    Assert-NormalDirectory -Path $Path
    if ((Get-NativeInspection -Path $Path) -ne $RootIdentity) {
        throw "operation root identity changed before deletion: $Path"
    }
    $remaining = @(Get-ChildItem -LiteralPath $Path -Force)
    if ($remaining.Count -ne 1 -or
        -not $remaining[0].FullName.Equals($owner, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "operation root is not reduced to its owner: $Path"
    }
    Assert-NormalFile -Path $owner -SingleLink
    if ((Get-NativeInspection -Path $owner) -ne $OwnerIdentity -or
        [System.IO.File]::ReadAllText($owner, [System.Text.Encoding]::UTF8) -ne
        (Get-OperationOwnerContent -OperationId $OperationId -Kind $Kind)) {
        throw "operation ownership changed before deletion: $Path"
    }
    if ($Kind -eq 'publish') {
        Invoke-InjectedFailure -Point 'cleanup-publish-before-owner-delete'
    }
    [System.IO.File]::Delete($owner)
    if ($Kind -eq 'publish') {
        Invoke-InjectedFailure -Point 'cleanup-publish-after-owner-delete'
    }
    if (@(Get-ChildItem -LiteralPath $Path -Force).Count -ne 0) {
        throw "operation root is not empty after owner deletion: $Path"
    }
    if ($Kind -eq 'publish') {
        Invoke-InjectedFailure -Point 'cleanup-publish-before-root-delete'
        if ($validationMode -and
            $ValidationFailurePoint -eq 'cleanup-publish-permanent-before-root-delete') {
            throw 'injected validation failure: cleanup-publish-permanent-before-root-delete'
        }
    }
    [System.IO.Directory]::Delete($Path, $false)
}

function Assert-ExactTree {
    param(
        [Parameter(Mandatory)][string]$Root,
        [Parameter(Mandatory)][string[]]$Expected
    )

    Assert-NormalDirectory -Path $Root
    $entries = [System.Collections.Generic.List[string]]::new()
    $pending = [System.Collections.Generic.Stack[string]]::new()
    $pending.Push($Root)
    while ($pending.Count -gt 0) {
        $current = $pending.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $current -Force) {
            Assert-SafeComponents -Path $item.FullName
            $entries.Add($item.FullName.Substring($Root.Length).TrimStart('\').Replace('\', '/'))
            if ($item.PSIsContainer) {
                $pending.Push($item.FullName)
            }
            else {
                Assert-NormalFile -Path $item.FullName -SingleLink
            }
        }
    }
    $actual = @($entries | Sort-Object)
    $expectedSorted = @($Expected | Sort-Object)
    $difference = @(Compare-Object -ReferenceObject $expectedSorted -DifferenceObject $actual)
    if ($difference.Count -ne 0) {
        throw "managed target contains an unexpected child or is incomplete: $Root"
    }
}

function Get-TrustedInputPaths {
    param([Parameter(Mandatory)][string]$ProjectRoot)
    return [ordered]@{
        'profile/cordis.patch.yml' = Join-Path $ProjectRoot 'harness-profile\profile\cordis.patch.yml'
        'preset/agent.cordis.yml' = Join-Path $ProjectRoot 'harness-profile\agent-preset\finance\agent.cordis.yml'
        'plugin/package.json' = Join-Path $ProjectRoot 'harness-profile\finance-tools\package.json'
        'plugin/package-lock.json' = Join-Path $ProjectRoot 'harness-profile\finance-tools\package-lock.json'
        'plugin/src/index.ts' = Join-Path $ProjectRoot 'harness-profile\finance-tools\src\index.ts'
        'plugin/lib/index.js' = Join-Path $ProjectRoot 'harness-profile\finance-tools\lib\index.js'
        'plugin/lib/index.d.ts' = Join-Path $ProjectRoot 'harness-profile\finance-tools\lib\index.d.ts'
    }
}

function Assert-TrustedProject {
    param([Parameter(Mandatory)][string]$ProjectRoot)

    Assert-SafeComponents -Path $ProjectRoot
    $paths = Get-TrustedInputPaths -ProjectRoot $ProjectRoot
    $actualHashes = [ordered]@{}
    foreach ($entry in $paths.GetEnumerator()) {
        Assert-NormalFile -Path $entry.Value -SingleLink
        $actualHashes[$entry.Key] = Get-Sha256 -Path $entry.Value
        if (-not $validationMode -and $actualHashes[$entry.Key] -ne $productionHashes[$entry.Key]) {
            throw "trusted project input hash changed: $($entry.Key)"
        }
    }
    $package = Get-Content -Raw -Encoding UTF8 -LiteralPath $paths['plugin/package.json'] | ConvertFrom-Json
    if ($package.name -ne '@weizhi/finance-tools' -or $package.version -ne '0.1.0' -or
        $package.main -ne 'lib/index.js' -or $package.types -ne 'lib/index.d.ts') {
        throw 'trusted finance-tools package identity changed'
    }
    return @{ Paths = $paths; Hashes = $actualHashes }
}

function New-IntegrityJson {
    param([Parameter(Mandatory)]$TrustedHashes)

    $installedHashes = [ordered]@{
        'profile/cordis.patch.yml' = $TrustedHashes['profile/cordis.patch.yml']
        'preset/agent.cordis.yml' = $TrustedHashes['preset/agent.cordis.yml']
        'plugin/package.json' = $TrustedHashes['plugin/package.json']
        'plugin/lib/index.js' = $TrustedHashes['plugin/lib/index.js']
        'plugin/lib/index.d.ts' = $TrustedHashes['plugin/lib/index.d.ts']
    }
    return (([ordered]@{
        schema = 1
        project = $projectId
        sha256 = $installedHashes
    } | ConvertTo-Json -Depth 6) + "`n")
}

function New-ProfileJson {
    param([Parameter(Mandatory)][string]$FinanceToolsRoot)

    return (([ordered]@{
        name = 'dsh-profile-finance'
        private = $true
        dependencies = [ordered]@{
            '@weizhi/finance-tools' = "file:$FinanceToolsRoot"
        }
        dsh = [ordered]@{
            profile = [ordered]@{
                bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app')
            }
        }
    } | ConvertTo-Json -Depth 8) + "`n")
}

function Assert-ManagedTargets {
    param(
        [Parameter(Mandatory)][string]$Profile,
        [Parameter(Mandatory)][string]$Preset,
        [Parameter(Mandatory)]$Trusted,
        [switch]$RequireMarkers
    )

    $profileExpected = @(
        $integrityName,
        'cordis.patch.yml',
        'node_modules',
        'node_modules/@weizhi',
        'node_modules/@weizhi/finance-tools',
        'node_modules/@weizhi/finance-tools/lib',
        'node_modules/@weizhi/finance-tools/lib/index.d.ts',
        'node_modules/@weizhi/finance-tools/lib/index.js',
        'node_modules/@weizhi/finance-tools/package.json',
        'package.json',
        'pnpm-lock.yaml',
        'pnpm-workspace.yaml'
    )
    $presetExpected = @('agent.cordis.yml')
    if ($RequireMarkers) {
        $profileExpected += $markerName
        $presetExpected += $markerName
    }
    Assert-ExactTree -Root $Profile -Expected $profileExpected
    Assert-ExactTree -Root $Preset -Expected $presetExpected

    if ($RequireMarkers) {
        foreach ($marker in @((Join-Path $Profile $markerName), (Join-Path $Preset $markerName))) {
            Assert-NormalFile -Path $marker -SingleLink
            if ([System.IO.File]::ReadAllText($marker, [System.Text.Encoding]::UTF8) -ne "$projectId`n") {
                throw "managed target has wrong marker content: $marker"
            }
        }
    }

    $expectedFinanceToolsRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $Trusted.Paths['plugin/package.json']))
    $profileManifestPath = Join-Path $Profile 'package.json'
    if ([System.IO.File]::ReadAllText($profileManifestPath, [System.Text.Encoding]::UTF8) -ne
        (New-ProfileJson -FinanceToolsRoot $expectedFinanceToolsRoot)) {
        throw 'finance profile manifest does not match the trusted canonical profile'
    }
    $profileManifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $profileManifestPath | ConvertFrom-Json
    $dependencyNames = @($profileManifest.dependencies.PSObject.Properties.Name)
    $bundleNames = @($profileManifest.dsh.profile.bundles)
    if ($profileManifest.name -ne 'dsh-profile-finance' -or -not $profileManifest.private -or
        $dependencyNames.Count -ne 1 -or $dependencyNames[0] -ne '@weizhi/finance-tools' -or
        $profileManifest.dependencies.'@weizhi/finance-tools' -ne "file:$expectedFinanceToolsRoot" -or
        $bundleNames.Count -ne 2 -or $bundleNames[0] -ne '@deepseek-ai/dsh-base' -or
        $bundleNames[1] -ne '@deepseek-ai/dsh-web-app') {
        throw 'finance profile identity or bundle boundary changed unexpectedly'
    }
    if ([System.IO.File]::ReadAllText((Join-Path $Profile 'pnpm-workspace.yaml'), [System.Text.Encoding]::UTF8) -ne
        $workspaceContent -or
        [System.IO.File]::ReadAllText((Join-Path $Profile 'pnpm-lock.yaml'), [System.Text.Encoding]::UTF8) -ne
        $lockContent) {
        throw 'finance profile workspace metadata changed unexpectedly'
    }

    $integrityPath = Join-Path $Profile $integrityName
    if ([System.IO.File]::ReadAllText($integrityPath, [System.Text.Encoding]::UTF8) -ne
        (New-IntegrityJson -TrustedHashes $Trusted.Hashes)) {
        throw 'finance integrity manifest does not match trusted project inputs'
    }

    $installed = [ordered]@{
        'profile/cordis.patch.yml' = Join-Path $Profile 'cordis.patch.yml'
        'preset/agent.cordis.yml' = Join-Path $Preset 'agent.cordis.yml'
        'plugin/package.json' = Join-Path $Profile 'node_modules\@weizhi\finance-tools\package.json'
        'plugin/lib/index.js' = Join-Path $Profile 'node_modules\@weizhi\finance-tools\lib\index.js'
        'plugin/lib/index.d.ts' = Join-Path $Profile 'node_modules\@weizhi\finance-tools\lib\index.d.ts'
    }
    foreach ($entry in $installed.GetEnumerator()) {
        if ((Get-Sha256 -Path $entry.Value) -ne $Trusted.Hashes[$entry.Key]) {
            throw "installed finance payload hash changed: $($entry.Key)"
        }
    }
}

$validationMode = -not [string]::IsNullOrWhiteSpace($ValidationHarnessRoot)
if ($validationMode) {
    if ([string]::IsNullOrWhiteSpace($ValidationProjectRoot)) {
        throw 'validation mode requires ValidationProjectRoot'
    }
    $harnessRoot = Resolve-ValidationPath -Path $ValidationHarnessRoot
    $projectRoot = Resolve-ValidationPath -Path $ValidationProjectRoot
}
else {
    if (-not [string]::IsNullOrWhiteSpace($ValidationProjectRoot) -or
        -not [string]::IsNullOrWhiteSpace($ValidationFailurePoint)) {
        throw 'validation-only options require ValidationHarnessRoot'
    }
    $harnessRoot = [System.IO.Path]::GetFullPath($defaultHarnessRoot)
    $projectRoot = $scriptProjectRoot
}

Assert-NormalDirectory -Path $harnessRoot
$manifestPath = Join-Path $harnessRoot 'package.json'
$dshScript = Join-Path $harnessRoot 'dsh.ps1'
Assert-NormalFile -Path $manifestPath -SingleLink
Assert-NormalFile -Path $dshScript -SingleLink
$manifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifestPath | ConvertFrom-Json
if ($manifest.dependencies.'@deepseek-ai/dsh' -ne $expectedDshVersion) {
    throw "Harness top-level @deepseek-ai/dsh must remain $expectedDshVersion"
}

$trusted = Assert-TrustedProject -ProjectRoot $projectRoot
$financeToolsRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $trusted.Paths['plugin/package.json']))
$homeRoot = Join-Path $harnessRoot 'home'
$profileTarget = Join-Path $homeRoot 'profiles\finance'
$presetTarget = Join-Path $homeRoot '.agent-presets\finance'
Assert-SafeComponents -Path $profileTarget
Assert-SafeComponents -Path $presetTarget

$profileExists = Test-PathExistsNoFollow -Path $profileTarget
$presetExists = Test-PathExistsNoFollow -Path $presetTarget
if ($profileExists) {
    $profileMarker = Join-Path $profileTarget $markerName
    if (-not [System.IO.File]::Exists($profileMarker)) {
        throw "Harness finance target exists without the $projectId marker: $profileTarget"
    }
}
if ($presetExists) {
    $presetMarker = Join-Path $presetTarget $markerName
    if (-not [System.IO.File]::Exists($presetMarker)) {
        throw "Harness finance target exists without the $projectId marker: $presetTarget"
    }
}
if ($profileExists -ne $presetExists) {
    throw 'Harness finance targets are not an atomic managed pair'
}
if ($profileExists) {
    Assert-ManagedTargets -Profile $profileTarget -Preset $presetTarget -Trusted $trusted -RequireMarkers
    $profileIdentity = Get-NativeInspection -Path $profileTarget
    $presetIdentity = Get-NativeInspection -Path $presetTarget
}
else {
    $profileIdentity = $null
    $presetIdentity = $null
}

$operationId = [Guid]::NewGuid().ToString('N')
$stageHome = Join-Path $homeRoot ".finance-stage-$operationId"
$publishRoot = Join-Path $homeRoot ".finance-publish-$operationId"
$legacyBackupRoot = Join-Path $homeRoot ".finance-backup-$operationId"
$legacyFailedRoot = Join-Path $homeRoot ".finance-failed-$operationId"
$stageProfile = Join-Path $stageHome 'profiles\finance'
$publishProfile = Join-Path $publishRoot 'new-profile'
$publishPreset = Join-Path $publishRoot 'new-preset'
$profileBackup = Join-Path $publishRoot 'prior-profile'
$presetBackup = Join-Path $publishRoot 'prior-preset'
$failedProfile = Join-Path $publishRoot 'failed-profile'
$failedPreset = Join-Path $publishRoot 'failed-preset'
$stageOwnership = $null
$publishOwnership = $null
$publishProfileIdentity = $null
$publishPresetIdentity = $null
$moveJournal = [System.Collections.Generic.List[string]]::new()
$committed = $false

try {
    Invoke-InjectedFailure -Point 'before-stage-write'
    if (-not [System.IO.Directory]::Exists($homeRoot)) {
        [System.IO.Directory]::CreateDirectory($homeRoot) | Out-Null
    }
    Assert-NormalDirectory -Path $homeRoot
    foreach ($operationPath in @(
        $stageHome,
        $publishRoot,
        $legacyBackupRoot,
        $legacyFailedRoot
    )) {
        Assert-SafeComponents -Path $operationPath
        if (Test-PathExistsNoFollow -Path $operationPath) {
            throw "operation staging collision: $operationPath"
        }
    }

    $stageOwnership = New-OwnedOperationRoot `
        -Path $stageHome `
        -HomeRoot $homeRoot `
        -OperationId $operationId `
        -Kind 'stage'
    $publishOwnership = New-OwnedOperationRoot `
        -Path $publishRoot `
        -HomeRoot $homeRoot `
        -OperationId $operationId `
        -Kind 'publish'
    foreach ($directory in @($stageProfile, $publishProfile, $publishPreset)) {
        if (Test-PathExistsNoFollow -Path $directory) {
            throw "staging collision: $directory"
        }
        [System.IO.Directory]::CreateDirectory($directory) | Out-Null
        Assert-NormalDirectory -Path $directory
    }
    $publishProfileIdentity = Get-NativeInspection -Path $publishProfile
    $publishPresetIdentity = Get-NativeInspection -Path $publishPreset

    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText((Join-Path $stageProfile 'package.json'), (New-ProfileJson -FinanceToolsRoot $financeToolsRoot), $utf8)
    [System.IO.File]::WriteAllText((Join-Path $stageProfile 'pnpm-workspace.yaml'), $workspaceContent, $utf8)
    Copy-Item -LiteralPath $trusted.Paths['profile/cordis.patch.yml'] -Destination (Join-Path $stageProfile 'cordis.patch.yml')
    Invoke-InjectedFailure -Point 'during-stage-write'

    $previousDshHome = $env:DSH_HOME
    try {
        $env:DSH_HOME = $stageHome
        if ($validationMode) {
            & $dshScript plugin --profile finance add $financeToolsRoot
        }
        else {
            $dshBin = Join-Path $harnessRoot 'node_modules\@deepseek-ai\dsh\lib\bin.js'
            Assert-NormalFile -Path $dshBin -SingleLink
            $node = (Get-Command node.exe -ErrorAction Stop).Source
            & $node $dshBin plugin --profile finance add $financeToolsRoot
        }
        if ($LASTEXITCODE -ne 0) {
            throw 'dsh finance plugin installation failed'
        }
    }
    finally {
        if ($null -eq $previousDshHome) {
            Remove-Item Env:DSH_HOME -ErrorAction SilentlyContinue
        }
        else {
            $env:DSH_HOME = $previousDshHome
        }
    }
    Invoke-InjectedFailure -Point 'plugin-execution'

    $stagePlugin = Join-Path $stageProfile 'node_modules\@weizhi\finance-tools'
    foreach ($entry in ([ordered]@{
        'plugin/package.json' = Join-Path $stagePlugin 'package.json'
        'plugin/lib/index.js' = Join-Path $stagePlugin 'lib\index.js'
        'plugin/lib/index.d.ts' = Join-Path $stagePlugin 'lib\index.d.ts'
    }).GetEnumerator()) {
        if (-not [System.IO.File]::Exists($entry.Value) -or
            (Get-Sha256 -Path $entry.Value) -ne $trusted.Hashes[$entry.Key]) {
            throw "dsh staged plugin validation failed: $($entry.Key)"
        }
    }

    [System.IO.Directory]::CreateDirectory((Join-Path $publishProfile 'node_modules\@weizhi\finance-tools\lib')) | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $publishProfile 'package.json'), (New-ProfileJson -FinanceToolsRoot $financeToolsRoot), $utf8)
    [System.IO.File]::WriteAllText((Join-Path $publishProfile 'pnpm-workspace.yaml'), $workspaceContent, $utf8)
    [System.IO.File]::WriteAllText((Join-Path $publishProfile 'pnpm-lock.yaml'), $lockContent, $utf8)
    [System.IO.File]::WriteAllText((Join-Path $publishProfile $integrityName), (New-IntegrityJson -TrustedHashes $trusted.Hashes), $utf8)
    Copy-Item -LiteralPath $trusted.Paths['profile/cordis.patch.yml'] -Destination (Join-Path $publishProfile 'cordis.patch.yml')
    Copy-Item -LiteralPath $trusted.Paths['preset/agent.cordis.yml'] -Destination (Join-Path $publishPreset 'agent.cordis.yml')
    Copy-Item -LiteralPath $trusted.Paths['plugin/package.json'] -Destination (Join-Path $publishProfile 'node_modules\@weizhi\finance-tools\package.json')
    Copy-Item -LiteralPath $trusted.Paths['plugin/lib/index.js'] -Destination (Join-Path $publishProfile 'node_modules\@weizhi\finance-tools\lib\index.js')
    Copy-Item -LiteralPath $trusted.Paths['plugin/lib/index.d.ts'] -Destination (Join-Path $publishProfile 'node_modules\@weizhi\finance-tools\lib\index.d.ts')
    Assert-ManagedTargets -Profile $publishProfile -Preset $publishPreset -Trusted $trusted

    Invoke-InjectedFailure -Point 'cleanup-stage'
    Remove-OwnedOperationTree `
        -Path $stageHome `
        -HomeRoot $homeRoot `
        -OperationId $operationId `
        -Kind 'stage' `
        -RootIdentity $stageOwnership.RootIdentity `
        -OwnerIdentity $stageOwnership.OwnerIdentity

    Assert-SafeComponents -Path $profileTarget
    Assert-SafeComponents -Path $presetTarget
    if ($profileExists) {
        Assert-ManagedTargets -Profile $profileTarget -Preset $presetTarget -Trusted $trusted -RequireMarkers
        if ((Get-NativeInspection -Path $profileTarget) -ne $profileIdentity -or
            (Get-NativeInspection -Path $presetTarget) -ne $presetIdentity) {
            throw 'managed target identity changed during installation'
        }
    }
    foreach ($targetParent in @((Split-Path -Parent $profileTarget), (Split-Path -Parent $presetTarget))) {
        if (-not [System.IO.Directory]::Exists($targetParent)) {
            [System.IO.Directory]::CreateDirectory($targetParent) | Out-Null
        }
        Assert-NormalDirectory -Path $targetParent
    }

    if ($profileExists) {
        Move-NormalDirectory `
            -Source $profileTarget `
            -Destination $profileBackup `
            -ExpectedIdentity $profileIdentity `
            -Journal $moveJournal `
            -JournalEntry 'backup-profile' `
            -PostMoveFailurePoint 'post-move-backup-profile'
        Move-NormalDirectory `
            -Source $presetTarget `
            -Destination $presetBackup `
            -ExpectedIdentity $presetIdentity `
            -Journal $moveJournal `
            -JournalEntry 'backup-preset' `
            -PostMoveFailurePoint 'post-move-backup-preset'
    }
    Move-NormalDirectory `
        -Source $publishProfile `
        -Destination $profileTarget `
        -ExpectedIdentity $publishProfileIdentity `
        -Journal $moveJournal `
        -JournalEntry 'publish-profile' `
        -PostMoveFailurePoint 'post-move-publish-profile'
    Invoke-InjectedFailure -Point 'after-profile-publish'
    Move-NormalDirectory `
        -Source $publishPreset `
        -Destination $presetTarget `
        -ExpectedIdentity $publishPresetIdentity `
        -Journal $moveJournal `
        -JournalEntry 'publish-preset' `
        -PostMoveFailurePoint 'post-move-publish-preset'
    Write-NewUtf8File -Path (Join-Path $profileTarget $markerName) -Content "$projectId`n"
    Write-NewUtf8File -Path (Join-Path $presetTarget $markerName) -Content "$projectId`n"
    if ($validationMode -and $ValidationFailurePoint -in @(
        'rollback-withdraw-profile',
        'rollback-restore-profile',
        'post-move-withdraw-profile',
        'post-move-withdraw-preset',
        'post-move-restore-profile',
        'post-move-restore-preset'
    )) {
        throw "injected validation rollback trigger: $ValidationFailurePoint"
    }
    Invoke-InjectedFailure -Point 'final-validation'
    Assert-ManagedTargets -Profile $profileTarget -Preset $presetTarget -Trusted $trusted -RequireMarkers
    if ($profileExists) {
        Assert-ManagedTargets -Profile $profileBackup -Preset $presetBackup -Trusted $trusted -RequireMarkers
        if ((Get-NativeInspection -Path $profileBackup) -ne $profileIdentity -or
            (Get-NativeInspection -Path $presetBackup) -ne $presetIdentity) {
            throw 'managed backup identity changed before cleanup'
        }
    }
    $committed = $true
}
catch {
    $originalError = $_
    $recoveryErrors = [System.Collections.Generic.List[string]]::new()

    if ($null -ne $publishProfileIdentity) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $profileTarget -ExpectedIdentity $publishProfileIdentity) {
                Invoke-InjectedFailure -Point 'rollback-withdraw-profile'
                Move-NormalDirectory `
                    -Source $profileTarget `
                    -Destination $failedProfile `
                    -ExpectedIdentity $publishProfileIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'withdraw-profile' `
                    -PostMoveFailurePoint 'post-move-withdraw-profile'
            }
        }
        catch {
            $recoveryErrors.Add("withdraw profile: $($_.Exception.Message)")
        }
    }
    if ($null -ne $publishPresetIdentity) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $presetTarget -ExpectedIdentity $publishPresetIdentity) {
                Move-NormalDirectory `
                    -Source $presetTarget `
                    -Destination $failedPreset `
                    -ExpectedIdentity $publishPresetIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'withdraw-preset' `
                    -PostMoveFailurePoint 'post-move-withdraw-preset'
            }
        }
        catch {
            $recoveryErrors.Add("withdraw preset: $($_.Exception.Message)")
        }
    }
    if ($profileExists) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $profileBackup -ExpectedIdentity $profileIdentity) {
                Invoke-InjectedFailure -Point 'rollback-restore-profile'
                Move-NormalDirectory `
                    -Source $profileBackup `
                    -Destination $profileTarget `
                    -ExpectedIdentity $profileIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'restore-profile' `
                    -PostMoveFailurePoint 'post-move-restore-profile'
            }
        }
        catch {
            $recoveryErrors.Add("restore profile: $($_.Exception.Message)")
        }
    }
    if ($profileExists) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $presetBackup -ExpectedIdentity $presetIdentity) {
                Move-NormalDirectory `
                    -Source $presetBackup `
                    -Destination $presetTarget `
                    -ExpectedIdentity $presetIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'restore-preset' `
                    -PostMoveFailurePoint 'post-move-restore-preset'
            }
        }
        catch {
            $recoveryErrors.Add("restore preset: $($_.Exception.Message)")
        }
    }

    # Reconcile actual native identities only after all first-pass actions were
    # attempted. The journal records raw-move success before fallible postchecks,
    # but flags are never trusted to decide recovery.
    if ($null -ne $publishProfileIdentity) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $profileTarget -ExpectedIdentity $publishProfileIdentity) {
                Move-NormalDirectory `
                    -Source $profileTarget `
                    -Destination $failedProfile `
                    -ExpectedIdentity $publishProfileIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'retry-withdraw-profile' `
                    -PostMoveFailurePoint 'post-move-withdraw-profile'
            }
        }
        catch {
            $recoveryErrors.Add("retry withdraw profile: $($_.Exception.Message)")
        }
    }
    if ($null -ne $publishPresetIdentity) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $presetTarget -ExpectedIdentity $publishPresetIdentity) {
                Move-NormalDirectory `
                    -Source $presetTarget `
                    -Destination $failedPreset `
                    -ExpectedIdentity $publishPresetIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'retry-withdraw-preset' `
                    -PostMoveFailurePoint 'post-move-withdraw-preset'
            }
        }
        catch {
            $recoveryErrors.Add("retry withdraw preset: $($_.Exception.Message)")
        }
    }
    if ($profileExists) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $profileBackup -ExpectedIdentity $profileIdentity) {
                Move-NormalDirectory `
                    -Source $profileBackup `
                    -Destination $profileTarget `
                    -ExpectedIdentity $profileIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'retry-restore-profile' `
                    -PostMoveFailurePoint 'post-move-restore-profile'
            }
        }
        catch {
            $recoveryErrors.Add("retry restore profile: $($_.Exception.Message)")
        }
    }
    if ($profileExists) {
        try {
            if (Test-ExpectedDirectoryIdentity -Path $presetBackup -ExpectedIdentity $presetIdentity) {
                Move-NormalDirectory `
                    -Source $presetBackup `
                    -Destination $presetTarget `
                    -ExpectedIdentity $presetIdentity `
                    -Journal $moveJournal `
                    -JournalEntry 'retry-restore-preset' `
                    -PostMoveFailurePoint 'post-move-restore-preset'
            }
        }
        catch {
            $recoveryErrors.Add("retry restore preset: $($_.Exception.Message)")
        }
    }

    try {
        if ($profileExists) {
            Assert-ManagedTargets -Profile $profileTarget -Preset $presetTarget -Trusted $trusted -RequireMarkers
            if ((Get-NativeInspection -Path $profileTarget) -ne $profileIdentity -or
                (Get-NativeInspection -Path $presetTarget) -ne $presetIdentity) {
                throw 'restored managed target identity does not match the prior pair'
            }
        }
        elseif ((Test-PathExistsNoFollow -Path $profileTarget) -or
            (Test-PathExistsNoFollow -Path $presetTarget)) {
            throw 'fresh failed install left a finance target'
        }
    }
    catch {
        $recoveryErrors.Add("verify recovered targets: $($_.Exception.Message)")
    }

    if ($null -ne $stageOwnership -and (Test-PathExistsNoFollow -Path $stageHome)) {
        try {
            Remove-OwnedOperationTree `
                -Path $stageHome `
                -HomeRoot $homeRoot `
                -OperationId $operationId `
                -Kind 'stage' `
                -RootIdentity $stageOwnership.RootIdentity `
                -OwnerIdentity $stageOwnership.OwnerIdentity
        }
        catch {
            $recoveryErrors.Add("cleanup stage: $($_.Exception.Message)")
        }
    }
    if ($null -ne $publishOwnership -and (Test-PathExistsNoFollow -Path $publishRoot)) {
        try {
            Remove-OwnedOperationTree `
                -Path $publishRoot `
                -HomeRoot $homeRoot `
                -OperationId $operationId `
                -Kind 'publish' `
                -RootIdentity $publishOwnership.RootIdentity `
                -OwnerIdentity $publishOwnership.OwnerIdentity
        }
        catch {
            $recoveryErrors.Add("cleanup publish: $($_.Exception.Message)")
        }
    }

    $errorMessages = [System.Collections.Generic.List[string]]::new()
    $errorMessages.Add($originalError.Exception.Message)
    foreach ($recoveryError in $recoveryErrors) {
        $errorMessages.Add($recoveryError)
    }
    throw ($errorMessages -join [System.Environment]::NewLine)
}

if (-not $committed) {
    throw 'finance install reached cleanup without a committed target pair'
}

$cleanupErrors = [System.Collections.Generic.List[string]]::new()
foreach ($attempt in 1..2) {
    try {
        Remove-OwnedOperationTree `
            -Path $publishRoot `
            -HomeRoot $homeRoot `
            -OperationId $operationId `
            -Kind 'publish' `
            -RootIdentity $publishOwnership.RootIdentity `
            -OwnerIdentity $publishOwnership.OwnerIdentity
        break
    }
    catch {
        $cleanupErrors.Add("attempt $attempt`: $($_.Exception.Message)")
        if ($attempt -eq 1 -and $validationMode) {
            Write-Warning "post-commit cleanup retry: $($_.Exception.Message)"
        }
    }
}

if (Test-PathExistsNoFollow -Path $publishRoot) {
    $retainedErrors = [System.Collections.Generic.List[string]]::new()
    try {
        Assert-ManagedTargets -Profile $profileTarget -Preset $presetTarget -Trusted $trusted -RequireMarkers
        if ((Get-NativeInspection -Path $profileTarget) -ne $publishProfileIdentity -or
            (Get-NativeInspection -Path $presetTarget) -ne $publishPresetIdentity) {
            throw 'committed finance target identity changed during cleanup'
        }
    }
    catch {
        $retainedErrors.Add("verify committed pair: $($_.Exception.Message)")
    }
    $message = [System.Collections.Generic.List[string]]::new()
    if ($retainedErrors.Count -eq 0) {
        $message.Add("post-commit cleanup failed; valid finance targets retained; residue: $publishRoot")
    }
    else {
        $message.Add("post-commit cleanup failed; committed finance targets retained but validation failed; residue: $publishRoot")
    }
    foreach ($cleanupError in $cleanupErrors) {
        $message.Add($cleanupError)
    }
    foreach ($retainedError in $retainedErrors) {
        $message.Add($retainedError)
    }
    throw ($message -join [System.Environment]::NewLine)
}
