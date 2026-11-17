$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Assert-OrdinaryPath([string]$Path, [switch]$Local) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($Local -and -not $full.StartsWith('D:\CodexRuntime\function-agents-integration\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Local path outside the dedicated runtime refused.' }
    $cursor = $full
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked path refused.' }
        }
        $next = Split-Path -Path $cursor -Parent
        if ($next -eq $cursor) { break }
        $cursor = $next
    }
    return $full
}

function Assert-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run PowerShell as administrator on the central host.' }
}

function Write-NewUtf8([string]$Path, [string]$Text) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $bytes = [Text.UTF8Encoding]::new($false).GetBytes($Text); $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
}

function Read-Install([string]$Root) {
    $full = Assert-OrdinaryPath $Root -Local
    $path = Assert-OrdinaryPath (Join-Path $full 'install.json') -Local
    $cfg = Get-Content -LiteralPath $path -Encoding utf8 -Raw | ConvertFrom-Json
    if (-not (($cfg.schema -eq 'function-agents-lan-staging/1' -and $cfg.mode -eq 'synthetic-only') -or ($cfg.schema -eq 'function-agents-lan-real/1' -and $cfg.mode -eq 'production'))) { throw 'Unrecognized installation.' }
    if ($cfg.task_name -notmatch '^Mingshu-FunctionAgents-LAN-[a-z0-9-]{1,32}$') { throw 'Unexpected task identity.' }
    return $cfg
}

function Assert-TaskBinding([string]$Root, $Config) {
    $task = Get-ScheduledTask -TaskName $Config.task_name -TaskPath '\' -ErrorAction Stop
    $expected = Join-Path $Root 'release\finance\python\python.exe'
    $hostScript = Join-Path $Root 'release\projects\PRJ-202609-002\integration\deploy\host.py'
    $arguments = '-I -B "' + $hostScript + '" --root "' + $Root + '"'
    if (@($task.Actions).Count -ne 1 -or $task.Actions[0].Execute -ne $expected -or $task.Actions[0].Arguments -ne $arguments) { throw 'Scheduled task belongs to another installation; no change made.' }
    return $task
}

function Verify-LanPackage([string]$Root) {
    $full = (Assert-OrdinaryPath $Root).TrimEnd('\')
    $manifestPath = Assert-OrdinaryPath (Join-Path $full 'integration-manifest.json')
    $manifest = Get-Content -LiteralPath $manifestPath -Encoding utf8 -Raw | ConvertFrom-Json
    if ($manifest.schema -ne 'function-lab-package/1' -or $manifest.version -ne '0.1.0-rc.1-lan' -or $manifest.mode -ne 'EXPLICIT_REAL_OR_SYNTHETIC') { throw 'Not the expected LAN package.' }
    $expected = @{}
    foreach ($property in $manifest.files.PSObject.Properties) {
        $name = $property.Name
        if ($name -match '(^/|\\|:|(^|/)\.\.(/|$))' -or $expected.ContainsKey($name)) { throw 'Unsafe manifest entry.' }
        $expected[$name] = $property.Value
    }
    $queue = [Collections.Generic.Queue[string]]::new()
    $queue.Enqueue($full)
    $count = 0
    while ($queue.Count) {
        foreach ($item in Get-ChildItem -LiteralPath $queue.Dequeue() -Force) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked package entry.' }
            if ($item.PSIsContainer) { $queue.Enqueue($item.FullName); continue }
            $name = $item.FullName.Substring($full.Length + 1).Replace('\','/')
            if ($name -eq 'integration-manifest.json') { continue }
            if (-not $expected.ContainsKey($name)) { throw "Unexpected package file: $name" }
            if ($item.Length -ne $expected[$name].size -or (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected[$name].sha256) { throw "Package verification failed: $name" }
            $count++
        }
    }
    if ($count -ne $expected.Count) { throw 'Missing package files.' }
    Write-Host "Package integrity checked: $count files (not a digital signature)."
    return (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Read-LanManifest([string]$Root) {
    $full = (Assert-OrdinaryPath $Root).TrimEnd('\')
    $path = Assert-OrdinaryPath (Join-Path $full 'integration-manifest.json')
    $raw = Get-Content -LiteralPath $path -Encoding utf8 -Raw | ConvertFrom-Json
    if ($raw.schema -ne 'function-lab-package/1' -or $raw.version -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$') { throw 'Release manifest identity is invalid.' }
    if ($raw.mode -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$' -or @($raw.files.PSObject.Properties).Count -lt 1) { throw 'Release manifest is incomplete.' }
    return [pscustomobject]@{
        version = [string]$raw.version
        mode = [string]$raw.mode
        manifest_sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        file_count = @($raw.files.PSObject.Properties).Count
    }
}

function Write-ReleaseOperation([string]$Root, [hashtable]$Data) {
    $path = Assert-OrdinaryPath (Join-Path $Root 'state\release-operations.jsonl') -Local
    if ($Data.schema -ne 'function-agents-release-operation/1') { throw 'Unexpected release operation schema.' }
    $line = ($Data | ConvertTo-Json -Compress -Depth 4)
    if ($line.Length -gt 4096 -or $line.Contains("`r") -or $line.Contains("`n")) { throw 'Release operation record is invalid.' }
    [IO.File]::AppendAllText($path, $line + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
}

function Write-AtomicUtf8Json([string]$Path, $Value, [string]$Root) {
    $target = Assert-OrdinaryPath $Path -Local
    $temp = $target + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        Write-NewUtf8 $temp ($Value | ConvertTo-Json -Depth 8)
        Move-Item -LiteralPath $temp -Destination $target -Force
    } finally {
        if (Test-Path -LiteralPath $temp -PathType Leaf) { Remove-Item -LiteralPath $temp -Force }
    }
}
