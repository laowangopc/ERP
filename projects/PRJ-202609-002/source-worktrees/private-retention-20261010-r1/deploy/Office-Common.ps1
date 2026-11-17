Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-OfficeRuntimeRoot {
    $entry = Get-Item -LiteralPath $PSScriptRoot
    while ($null -ne $entry) {
        if ($entry.Name -eq 'runtime-office' -and $entry.Parent.Name -eq 'PRJ-202609-002') { return $entry.FullName }
        if ($entry.Name -eq 'PRJ-202609-002' -and (Test-Path -LiteralPath (Join-Path $entry.FullName 'source-worktrees') -PathType Container)) {
            return (Join-Path $entry.FullName 'runtime-office')
        }
        $entry = $entry.Parent
    }
    throw 'Project runtime root not found.'
}

function Get-OfficeLocalPath([string]$Value) {
    $path = [IO.Path]::GetFullPath($Value)
    $allowed = (Get-OfficeRuntimeRoot).TrimEnd('\') + '\'
    if (-not $path.StartsWith($allowed, [StringComparison]::OrdinalIgnoreCase) -or $path.StartsWith('\\')) {
        throw 'A dedicated project-owned runtime subdirectory is required.'
    }
    $entry = $path
    while ($entry) {
        if (Test-Path -LiteralPath $entry) {
            $item = Get-Item -LiteralPath $entry -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Linked runtime paths are refused.' }
        }
        $entry = [IO.Path]::GetDirectoryName($entry)
    }
    return $path
}

function Get-OfficeCandidate([string]$Value, [switch]$ControlOnly) {
    $candidate = Get-OfficeLocalPath $Value
    if (Test-Path -LiteralPath (Join-Path $candidate 'BUILD_INCOMPLETE')) { throw 'Candidate assembly incomplete.' }
    $manifest = Get-Content -LiteralPath (Join-Path $candidate 'source-runtime-manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.schema -ne 'prj002-office-candidate/1' -or $manifest.mode -ne 'synthetic-only') { throw 'Wrong candidate schema/mode.' }
    $bootstrap = @('python/python.exe')
    if (-not $ControlOnly) { $bootstrap += 'projects/PRJ-202609-002/integration/deploy/office_demo.py' }
    foreach ($relative in $bootstrap) {
        $file = Join-Path $candidate $relative
        $saved = $manifest.files.PSObject.Properties[$relative].Value
        $item = Get-Item -LiteralPath $file
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $item.Length -ne $saved.size -or
            (Get-OfficeSHA256 $file) -ne $saved.sha256) {
            throw 'Candidate bootstrap changed.'
        }
    }
    return $candidate
}

function Get-OfficeSHA256([string]$Path) {
    # The double-click entry uses Windows PowerShell, where this machine's
    # inherited module path does not expose Get-FileHash. Keep exact bootstrap
    # pins using the built-in .NET implementation in both PowerShell versions.
    $stream = [IO.File]::OpenRead($Path)
    $algorithm = $null
    try {
        $algorithm = [Security.Cryptography.SHA256]::Create()
        return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '').ToLowerInvariant()
    } finally {
        if ($null -ne $algorithm) { $algorithm.Dispose() }
        $stream.Dispose()
    }
}

function Invoke-OfficeControl([string]$Candidate, [string[]]$Arguments) {
    $python = Join-Path $Candidate 'python/python.exe'
    $script = Join-Path $Candidate 'projects/PRJ-202609-002/integration/deploy/office_demo.py'
    $result = & $python -I -B $script @Arguments
    if ($LASTEXITCODE -ne 0) { throw 'Office control failed; inspect its error and preserved logs.' }
    return ($result | ConvertFrom-Json)
}

function Quote-OfficeArgument([string]$Value) {
    if ($Value.Contains('"') -or $Value.Contains("`n") -or $Value.Contains("`r")) { throw 'Invalid process argument.' }
    return '"' + $Value + '"'
}
