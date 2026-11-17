#requires -Version 5.1
$ErrorActionPreference = 'Stop'
try {
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Select-Object -ExpandProperty IPAddress)
    if ('192.168.1.10' -notin $addresses) { Write-Host 'RESULT: WRONG_COMPUTER'; exit 2 }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host 'RESULT: ADMINISTRATOR_REQUIRED'; exit 3
    }
    $python = 'D:\CodexRuntime\function-agents-integration\lan-production-01\release\finance\python\python.exe'
    $check = Join-Path $PSScriptRoot 'Check-Login.py'
    foreach ($file in @($python, $check)) {
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Check unavailable' }
        $cursor = $file
        while ($cursor) {
            if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked path' }
            $cursor = Split-Path -Path $cursor -Parent
        }
    }
    & $python -I -B $check
    exit $LASTEXITCODE
} catch {
    Write-Host 'RESULT: CHECK_UNAVAILABLE_NO_CHANGES'
    exit 1
}
