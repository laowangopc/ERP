#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$DataRoot = 'D:\CodexRuntime\function-agents-integration\user-test-01',
    [string]$FinancePackage = '',
    [string]$ReleaseManifestSha256 = '',
    [int]$Port = 8872,
    [int]$FinancePort = 8873
)
$ErrorActionPreference = 'Stop'
if (-not $FinancePackage) {
    $FinancePackage = Join-Path (Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent) 'finance'
}
$taskFinanceRoot = (Resolve-Path -LiteralPath $FinancePackage).ProviderPath
$taskPython = Join-Path $taskFinanceRoot 'python\python.exe'
if (-not (Test-Path -LiteralPath $taskPython -PathType Leaf)) { throw 'Bundled Python is missing.' }
$taskManifest = Join-Path (Split-Path $taskFinanceRoot -Parent) 'integration-manifest.json'
$taskManifestPin = $ReleaseManifestSha256.ToLowerInvariant()
if ($taskManifestPin -and $taskManifestPin -notmatch '^[0-9a-f]{64}$') { throw '启动校验信息无效，请从发布包根目录重新启动。' }
if (Test-Path -LiteralPath $taskManifest) {
    if (-not $taskManifestPin) { throw '尚未完成发布包校验，请从发布包根目录运行 Start-Test.ps1。' }
    $taskManifestFile = Get-Item -LiteralPath $taskManifest -Force
    if ($taskManifestFile.PSIsContainer -or ($taskManifestFile.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw '发布包清单不是普通文件，请重新核对发布包。' }
    if ((Get-FileHash -LiteralPath $taskManifest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $taskManifestPin) { throw '发布包在校验后发生变化，请停止并重新核对。' }
} elseif ($taskManifestPin) { throw '发布包清单缺失，请重新核对发布包。' }
$taskArguments = @('-I','-B',(Join-Path $PSScriptRoot 'run.py'),'--data-root',$DataRoot,'--port',$Port,
    '--finance-port',$FinancePort,'--finance-package',$taskFinanceRoot,'--synthetic-only')
if ($taskManifestPin) { $taskArguments += @('--release-manifest-sha256',$taskManifestPin) }
$taskPassword = Read-Host '请输入测试账户密码（首次设置，至少 12 位；再次运行使用原密码）' -AsSecureString
$taskPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($taskPassword)
try {
    $env:FUNCTION_LAB_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($taskPointer)
    & $taskPython @taskArguments
    if ($LASTEXITCODE -ne 0) { throw '测试启动未完成，请查看上方提示。' }
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($taskPointer)
    Remove-Item Env:\FUNCTION_LAB_PASSWORD -ErrorAction SilentlyContinue
}
