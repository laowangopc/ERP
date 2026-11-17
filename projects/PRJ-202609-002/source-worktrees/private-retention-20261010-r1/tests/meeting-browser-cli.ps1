param([Parameter(ValueFromRemainingArguments = $true)][string[]]$BrowserArguments)
$ErrorActionPreference = 'Stop'
$taskFolder = 'D:\CodexRuntime\function-agents-integration\meeting-formal-browser-20260928-01'
$cliScript = 'D:\CodexRuntime\function-agents-integration\npm-cache-playwright-20260924\_npx\31e32ef8478fbf80\node_modules\playwright-core\lib\tools\cli-client\cli.js'
if ((Get-Location).Path -ne $taskFolder) { throw 'Owned browser output directory required' }
if ((Get-Item -LiteralPath $taskFolder).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Browser runtime links refused' }
$env:TEMP = $taskFolder
$env:TMP = $taskFolder
$cliOutput = & 'C:\nvm4w\nodejs\node.exe' $cliScript -s=meeting-formal @BrowserArguments
$cliExit = $LASTEXITCODE
$taskLog = Join-Path $taskFolder ('owned-cli-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfff') + '-' + [Guid]::NewGuid().ToString('N') + '.log')
if (Test-Path -LiteralPath $taskLog) { throw 'Log already exists; no overwrite allowed' }
[IO.File]::WriteAllText($taskLog, ($cliOutput -join "`n"), [Text.UTF8Encoding]::new($false))
Write-Output ('Owned runtime log: ' + $taskLog)
if ($cliExit -ne 0) { $cliOutput; throw ('Owned browser command failed: ' + $cliExit) }
$cliOutput
$snapshotMatches = [regex]::Matches(($cliOutput -join "`n"), '\[Snapshot\]\(([^)]+)\)')
if ($snapshotMatches.Count -gt 0) {
    $snapshotPath = [IO.Path]::GetFullPath((Join-Path $taskFolder $snapshotMatches[$snapshotMatches.Count - 1].Groups[1].Value))
    $expectedFolder = [IO.Path]::GetFullPath((Join-Path $taskFolder '.playwright-cli')) + '\'
    if (-not $snapshotPath.StartsWith($expectedFolder, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected snapshot path' }
    Get-Content -LiteralPath $snapshotPath -Encoding utf8
}
