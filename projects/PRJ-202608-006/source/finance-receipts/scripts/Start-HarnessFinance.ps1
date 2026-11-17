[CmdletBinding()]
param(
    [Parameter(DontShow)]
    [string]$ValidationHarnessRoot,

    [Parameter(DontShow)]
    [string]$ValidationProjectRoot,

    [Parameter(DontShow)]
    [string]$ValidationTokenReaderPath,

    [Parameter(DontShow)]
    [switch]$ValidationWait
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
Set-StrictMode -Version Latest

$projectId = 'PRJ-202608-006'
$markerName = '.managed-by-prj-202608-006'
$integrityName = '.finance-integrity.json'
$expectedDshVersion = '0.1.0-rc.7'
$workspaceContent = "packages:`n  - .`n`nnodeLinker: hoisted`nautoInstallPeers: false`n"
$lockContent = "lockfileVersion: '9.0'`n"
$scriptProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$roleRoot = [System.IO.Path]::GetFullPath((Join-Path $scriptProjectRoot '..\..'))
$appRoot = Join-Path $scriptProjectRoot 'app'
$defaultHarnessRoot = Join-Path $roleRoot '技术资产\deepseek-harness'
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

function Get-NativeInspection {
    param([Parameter(Mandatory)][string]$Path)
    return [FinanceHarness.NativePath]::Inspect([System.IO.Path]::GetFullPath($Path))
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
        $fields = (Get-NativeInspection -Path $current).Split(':')
        $attributes = [Convert]::ToUInt32($fields[3], 16)
        if (($attributes -band [uint32][System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "path component is a reparse point: $current"
        }
    }
}

function Assert-NormalFile {
    param([Parameter(Mandatory)][string]$Path)

    Assert-SafeComponents -Path $Path
    if (-not [System.IO.File]::Exists($Path)) {
        throw "required file is unavailable: $Path"
    }
    $fields = (Get-NativeInspection -Path $Path).Split(':')
    if ([uint32]$fields[2] -ne 1) {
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

function Get-TrustedProject {
    param([Parameter(Mandatory)][string]$ProjectRoot)

    Assert-SafeComponents -Path $ProjectRoot
    $paths = Get-TrustedInputPaths -ProjectRoot $ProjectRoot
    $hashes = [ordered]@{}
    foreach ($entry in $paths.GetEnumerator()) {
        Assert-NormalFile -Path $entry.Value
        $hashes[$entry.Key] = Get-Sha256 -Path $entry.Value
        if (-not $validationMode -and $hashes[$entry.Key] -ne $productionHashes[$entry.Key]) {
            throw "trusted project input hash changed: $($entry.Key)"
        }
    }
    $package = Get-Content -Raw -Encoding UTF8 -LiteralPath $paths['plugin/package.json'] | ConvertFrom-Json
    if ($package.name -ne '@weizhi/finance-tools' -or $package.version -ne '0.1.0' -or
        $package.main -ne 'lib/index.js' -or $package.types -ne 'lib/index.d.ts') {
        throw 'trusted finance-tools package identity changed'
    }
    return @{ Paths = $paths; Hashes = $hashes }
}

function New-IntegrityJson {
    param([Parameter(Mandatory)]$Hashes)
    return (([ordered]@{
        schema = 1
        project = $projectId
        sha256 = [ordered]@{
            'profile/cordis.patch.yml' = $Hashes['profile/cordis.patch.yml']
            'preset/agent.cordis.yml' = $Hashes['preset/agent.cordis.yml']
            'plugin/package.json' = $Hashes['plugin/package.json']
            'plugin/lib/index.js' = $Hashes['plugin/lib/index.js']
            'plugin/lib/index.d.ts' = $Hashes['plugin/lib/index.d.ts']
        }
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
                Assert-NormalFile -Path $item.FullName
            }
        }
    }
    $actual = @($entries | Sort-Object)
    $difference = @(Compare-Object -ReferenceObject @($Expected | Sort-Object) -DifferenceObject $actual)
    if ($difference.Count -ne 0) {
        throw "managed target contains an unexpected child or is incomplete: $Root"
    }
}

function Assert-InstalledFinanceProfile {
    param(
        [Parameter(Mandatory)][string]$HarnessRoot,
        [Parameter(Mandatory)][string]$ProjectRoot
    )

    Assert-NormalDirectory -Path $HarnessRoot
    $trusted = Get-TrustedProject -ProjectRoot $ProjectRoot
    $profile = Join-Path $HarnessRoot 'home\profiles\finance'
    $preset = Join-Path $HarnessRoot 'home\.agent-presets\finance'
    $profileExpected = @(
        $integrityName,
        $markerName,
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
    Assert-ExactTree -Root $profile -Expected $profileExpected
    Assert-ExactTree -Root $preset -Expected @($markerName, 'agent.cordis.yml')
    foreach ($marker in @((Join-Path $profile $markerName), (Join-Path $preset $markerName))) {
        if ([System.IO.File]::ReadAllText($marker, [System.Text.Encoding]::UTF8) -ne "$projectId`n") {
            throw "managed target has wrong marker content: $marker"
        }
    }

    $expectedFinanceToolsRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $trusted.Paths['plugin/package.json']))
    $profileManifestPath = Join-Path $profile 'package.json'
    if ([System.IO.File]::ReadAllText($profileManifestPath, [System.Text.Encoding]::UTF8) -ne
        (New-ProfileJson -FinanceToolsRoot $expectedFinanceToolsRoot)) {
        throw 'finance profile manifest does not match the trusted canonical profile'
    }
    $profileManifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $profileManifestPath | ConvertFrom-Json
    $dependencies = @($profileManifest.dependencies.PSObject.Properties.Name)
    $bundles = @($profileManifest.dsh.profile.bundles)
    if ($profileManifest.name -ne 'dsh-profile-finance' -or -not $profileManifest.private -or
        $dependencies.Count -ne 1 -or $dependencies[0] -ne '@weizhi/finance-tools' -or
        $profileManifest.dependencies.'@weizhi/finance-tools' -ne "file:$expectedFinanceToolsRoot" -or
        $bundles.Count -ne 2 -or $bundles[0] -ne '@deepseek-ai/dsh-base' -or
        $bundles[1] -ne '@deepseek-ai/dsh-web-app') {
        throw 'finance profile identity or bundle boundary changed unexpectedly'
    }
    if ([System.IO.File]::ReadAllText((Join-Path $profile 'pnpm-workspace.yaml'), [System.Text.Encoding]::UTF8) -ne
        $workspaceContent -or
        [System.IO.File]::ReadAllText((Join-Path $profile 'pnpm-lock.yaml'), [System.Text.Encoding]::UTF8) -ne
        $lockContent) {
        throw 'finance profile workspace metadata changed unexpectedly'
    }
    if ([System.IO.File]::ReadAllText((Join-Path $profile $integrityName), [System.Text.Encoding]::UTF8) -ne
        (New-IntegrityJson -Hashes $trusted.Hashes)) {
        throw 'finance integrity manifest does not match trusted project inputs'
    }

    $installed = [ordered]@{
        'profile/cordis.patch.yml' = Join-Path $profile 'cordis.patch.yml'
        'preset/agent.cordis.yml' = Join-Path $preset 'agent.cordis.yml'
        'plugin/package.json' = Join-Path $profile 'node_modules\@weizhi\finance-tools\package.json'
        'plugin/lib/index.js' = Join-Path $profile 'node_modules\@weizhi\finance-tools\lib\index.js'
        'plugin/lib/index.d.ts' = Join-Path $profile 'node_modules\@weizhi\finance-tools\lib\index.d.ts'
    }
    foreach ($entry in $installed.GetEnumerator()) {
        if ((Get-Sha256 -Path $entry.Value) -ne $trusted.Hashes[$entry.Key]) {
            throw "installed finance payload hash changed: $($entry.Key)"
        }
    }
}

$validationMode = -not [string]::IsNullOrWhiteSpace($ValidationHarnessRoot)
if ($validationMode) {
    if ([string]::IsNullOrWhiteSpace($ValidationProjectRoot) -or
        [string]::IsNullOrWhiteSpace($ValidationTokenReaderPath)) {
        throw 'validation mode requires a synthetic project root and token reader'
    }
    $harnessRoot = Resolve-ValidationPath -Path $ValidationHarnessRoot
    $projectRoot = Resolve-ValidationPath -Path $ValidationProjectRoot
    $tokenReader = Resolve-ValidationPath -Path $ValidationTokenReaderPath
}
else {
    if (-not [string]::IsNullOrWhiteSpace($ValidationProjectRoot) -or
        -not [string]::IsNullOrWhiteSpace($ValidationTokenReaderPath) -or $ValidationWait) {
        throw 'validation-only options require ValidationHarnessRoot'
    }
    $harnessRoot = [System.IO.Path]::GetFullPath($defaultHarnessRoot)
    $projectRoot = $scriptProjectRoot
    $tokenReader = $null
}

# This entire authentication gate deliberately runs before the credential reader.
$runtimeManifestPath = Join-Path $harnessRoot 'package.json'
Assert-NormalFile -Path $runtimeManifestPath
$runtimeManifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $runtimeManifestPath | ConvertFrom-Json
if ($runtimeManifest.dependencies.'@deepseek-ai/dsh' -ne $expectedDshVersion) {
    throw "Harness top-level @deepseek-ai/dsh must remain $expectedDshVersion"
}
Assert-InstalledFinanceProfile -HarnessRoot $harnessRoot -ProjectRoot $projectRoot
$dshScript = Join-Path $harnessRoot 'dsh.ps1'
Assert-NormalFile -Path $dshScript
if ($validationMode) {
    Assert-NormalFile -Path $tokenReader
}

if ($validationMode) {
    $tokenOutput = @(& $tokenReader)
    $tokenReadSucceeded = $true
}
else {
    Push-Location $appRoot
    try {
        $tokenOutput = @(& uv run finance-receipts secrets get-harness-token)
        $tokenReadSucceeded = $LASTEXITCODE -eq 0
    }
    finally {
        Pop-Location
    }
}
if (-not $tokenReadSucceeded -or $tokenOutput.Count -ne 1) {
    throw 'Harness credential retrieval failed'
}
$token = [string]$tokenOutput[0]
if ([string]::IsNullOrWhiteSpace($token) -or $token.Contains("`r") -or
    $token.Contains("`n") -or $token.Contains([char]0)) {
    throw 'Harness credential retrieval returned an invalid value'
}

try {
    $env:WZ_FINANCE_HARNESS_TOKEN = $token
    $startArguments = @(
        '-NoLogo',
        '-NoProfile',
        '-File',
        '.\dsh.ps1',
        '--profile',
        'finance'
    )
    $startOptions = @{
        FilePath = (Get-Process -Id $PID).Path
        ArgumentList = $startArguments
        WorkingDirectory = $harnessRoot
        WindowStyle = 'Hidden'
        PassThru = $true
    }
    if ($ValidationWait) {
        $startOptions.Wait = $true
    }
    $childProcess = Start-Process @startOptions
}
finally {
    Remove-Item Env:WZ_FINANCE_HARNESS_TOKEN -ErrorAction SilentlyContinue
    $token = $null
    $tokenOutput = $null
}

if ($ValidationWait -and $childProcess.ExitCode -ne 0) {
    throw 'Harness validation child failed'
}
