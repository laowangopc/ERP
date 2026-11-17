#requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$Apply,
    [string]$Root = 'D:\CodexRuntime\function-agents-integration\lan-production-01',
    [ValidatePattern('^[A-Za-z0-9_.@ -]{1,80}$')][string]$Actor = 'admin',
    [ValidateLength(0,240)][string]$Reason = '本人核对候选发布包后执行整包升级'
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Test-PlainDirectory([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw '候选包目录不是普通目录，已停止。'
    }
    return $item.FullName
}

try {
    $source = Test-PlainDirectory $PSScriptRoot
    $implementation = Join-Path $source 'projects\PRJ-202609-002\integration\deploy\Upgrade-Lan.ps1'
    if (-not (Test-Path -LiteralPath $implementation -PathType Leaf)) {
        throw '候选包不完整，请解压完整发布包后重试。'
    }

    # Upgrade-Lan.ps1 deliberately rejects UNC/mapped candidates. Copying to
    # this dedicated local runtime makes that boundary explicit and avoids the
    # recurring "local path outside the dedicated runtime" failure.
    $runtime = 'D:\CodexRuntime\function-agents-integration'
    $runtimeItem = Test-PlainDirectory $runtime
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $staging = Join-Path $runtimeItem ('upgrade-candidate-' + $stamp)
    if (Test-Path -LiteralPath $staging) { throw '本次升级临时目录已存在，请保留现场并人工核对。' }
    New-Item -ItemType Directory -Path $staging -Force:$false | Out-Null
    try {
        foreach ($entry in Get-ChildItem -LiteralPath $source -Force) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw ('候选包包含不允许复制的链接或重解析点：' + $entry.FullName)
            }
            $destination = Join-Path $staging $entry.Name
            Copy-Item -LiteralPath $entry.FullName -Destination $destination -Recurse -Force:$false -ErrorAction Stop
        }
    } catch {
        Write-Host ('候选包复制失败，临时目录已保留：' + $staging) -ForegroundColor Red
        throw
    }
    $localImplementation = Join-Path $staging 'projects\PRJ-202609-002\integration\deploy\Upgrade-Lan.ps1'
    if (-not (Test-Path -LiteralPath $localImplementation -PathType Leaf)) {
        throw ('候选包复制后不完整，已保留：' + $staging)
    }

    $parameters = @{ Package = $staging; Root = $Root; Actor = $Actor; Reason = $Reason }
    if ($Apply) { $parameters.Apply = $true }
    & $localImplementation @parameters
    if (-not $?) { throw '升级脚本未成功返回。' }
    Write-Host ('候选包已复制到本机：' + $staging)
    if (-not $Apply) {
        Write-Host '这是只读预检。确认候选清单和哈希后，再以管理员重新运行本脚本 -Apply。'
    } else {
        Write-Host '升级完成；旧版本和回滚记录由 Upgrade-Lan.ps1 保留。'
    }
} catch {
    Write-Host ('STOPPED: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host '不要删除现有数据或临时候选包；保留窗口输出和候选目录供回滚/诊断。'
    exit 1
}
