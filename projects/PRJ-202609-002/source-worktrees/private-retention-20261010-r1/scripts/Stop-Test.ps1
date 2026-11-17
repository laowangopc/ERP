[CmdletBinding()]
param([string]$DataRoot = 'D:\CodexRuntime\function-agents-integration\user-test-01')
$ErrorActionPreference = 'Stop'
$taskResolved = (Resolve-Path -LiteralPath $DataRoot).ProviderPath
if (-not $taskResolved.StartsWith('D:\CodexRuntime\function-agents-integration\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected test data directory.' }
$taskPart = Get-Item -LiteralPath $taskResolved
while ($null -ne $taskPart) {
    if ($taskPart.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked path refused.' }
    $taskPart = $taskPart.Parent
}
$taskMarker = Join-Path $taskResolved 'SYNTHETIC_ONLY'
if ((Get-Content -LiteralPath $taskMarker -Encoding UTF8 -Raw) -ne "function-agents-integration/1`n") { throw 'Wrong test marker.' }
$taskStatus = Get-Content -LiteralPath (Join-Path $taskResolved 'run-status.json') -Encoding UTF8 -Raw | ConvertFrom-Json
if ($taskStatus.mode -ne 'synthetic-only' -or $taskStatus.instance -notmatch '^[0-9a-f-]{36}$') { throw 'Wrong run identity.' }
$taskStop = Join-Path $taskResolved 'STOP.request'
if ((Test-Path -LiteralPath $taskStop) -and ((Get-Item -LiteralPath $taskStop).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Linked stop file refused.' }
[IO.File]::WriteAllText($taskStop, $taskStatus.instance, [Text.UTF8Encoding]::new($false))
Write-Output '已请求本次测试程序退出，未删除数据。'
