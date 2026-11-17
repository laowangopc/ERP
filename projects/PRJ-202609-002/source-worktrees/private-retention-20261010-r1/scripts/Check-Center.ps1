#requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# Deliberately separate from the immutable release directory. This calls only
# the existing read-only check: package hashes, task identity and HTTPS health.
# No install, start, stop, repair, credential prompt or raw log collection.
$centerAddress = '192.168.1.10'
$installRoot = 'D:\CodexRuntime\function-agents-integration\lan-production-01'
try {
    $localAddresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Select-Object -ExpandProperty IPAddress)
    if ($centerAddress -notin $localAddresses) {
        Write-Host 'RESULT: WRONG_COMPUTER'
        Write-Host 'Run this check on the Windows center host 192.168.1.10, not a client PC.'
        exit 2
    }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host 'RESULT: ADMINISTRATOR_REQUIRED'
        Write-Host 'Right-click Check-Center.cmd and choose Run as administrator.'
        exit 3
    }

    # A mapped drive may disappear in the elevated session. Prefer the matching
    # adjacent package, then the already-authorized UNC distribution location.
    $packageRoot = Join-Path $PSScriptRoot 'function-agents-0.1.0-rc.1-lan-win64'
    if (-not (Test-Path -LiteralPath (Join-Path $packageRoot 'Check-Lan.ps1') -PathType Leaf)) {
        $packageRoot = '\\192.168.1.10\g\deploy\function-agents-0.1.0-rc.1-lan-win64'
    }
    $check = Join-Path $packageRoot 'Check-Lan.ps1'
    if (-not (Test-Path -LiteralPath $check -PathType Leaf)) {
        Write-Host 'RESULT: CHECK_PACKAGE_NOT_ACCESSIBLE'
        Write-Host 'The rc.1 distribution package could not be read. No installation was attempted.'
        exit 4
    }

    Write-Host ('Checking existing installation: ' + $installRoot)
    if (-not (Test-Path -LiteralPath (Join-Path $installRoot 'install.json') -PathType Leaf)) {
        Write-Host 'RESULT: EXPECTED_INSTALL_RECORD_NOT_FOUND'
        Write-Host 'No completed installation record was found at the expected location.'
        Write-Host 'An earlier test, a different installation directory or a failed install is still possible.'
        Write-Host 'Do not delete directories or reinstall yet. Send this result for diagnosis.'
        exit 5
    }

    & $check -Root $installRoot
    if (-not $?) { throw 'Service check returned an error.' }
    Write-Host 'RESULT: LOCAL_HTTPS_CHECK_PASSED'
    Write-Host 'The local service check passed. Client access and actual model recognition are separate checks.'
    exit 0
} catch {
    Write-Host 'RESULT: CHECK_NOT_PASSED'
    Write-Host ('DETAIL: ' + $_.Exception.Message)
    Write-Host 'No repair or restart was attempted. Send this output; do not include secrets or full business logs.'
    exit 1
}
