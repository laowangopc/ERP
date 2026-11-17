#requires -Version 7.0
$ErrorActionPreference='Stop'
$taskPackage = (Resolve-Path -LiteralPath $PSScriptRoot).ProviderPath
$taskManifest = Get-Content -LiteralPath (Join-Path $taskPackage 'integration-manifest.json') -Encoding utf8 -Raw | ConvertFrom-Json -AsHashtable
if ($taskManifest.schema -ne 'function-lab-package/1') { throw 'Unexpected package schema.' }
for ($taskParent = Get-Item -LiteralPath $taskPackage; $null -ne $taskParent; $taskParent = $taskParent.Parent) {
    if ($taskParent.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked package path refused.' }
}
# Walk one directory at a time and reject reparse points before descent.
$taskQueue = [Collections.Generic.Queue[string]]::new()
$taskQueue.Enqueue($taskPackage)
$taskSeen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
while ($taskQueue.Count) {
    foreach ($taskItem in Get-ChildItem -LiteralPath $taskQueue.Dequeue() -Force) {
        if ($taskItem.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked package entry refused.' }
        if ($taskItem.PSIsContainer) { $taskQueue.Enqueue($taskItem.FullName); continue }
        $taskRelative = [IO.Path]::GetRelativePath($taskPackage, $taskItem.FullName).Replace('\','/')
        if ($taskRelative -eq 'integration-manifest.json') { continue }
        if (-not $taskManifest.files.ContainsKey($taskRelative)) { throw "Unexpected package file: $taskRelative" }
        $taskExpected = $taskManifest.files[$taskRelative]
        if ($taskItem.Length -ne $taskExpected.size -or (Get-FileHash -LiteralPath $taskItem.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $taskExpected.sha256) { throw "Package verification failed: $taskRelative" }
        if (-not $taskSeen.Add($taskRelative)) { throw 'Duplicate package entry.' }
    }
}
if ($taskSeen.Count -ne $taskManifest.files.Count) { throw 'Package files missing.' }
Write-Host "Package integrity OK: $($taskSeen.Count) files. This is not a digital signature."
