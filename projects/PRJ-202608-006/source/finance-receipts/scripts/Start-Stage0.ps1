[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$DataRoot,
    [string]$PythonPath,
    [ValidateRange(0,65535)][int]$Port=8765,
    [switch]$OfflinePreview,
    [securestring]$OfflinePreviewPassword,
    [ValidateSet('offline','siliconflow-synthetic','siliconflow-receipts')][string]$ProviderProfile='offline',
    [switch]$AllowReceiptCloud,
    [string]$BackupConfigPath
)
. (Join-Path $PSScriptRoot 'Stage0-Process.ps1')
if ($OfflinePreview -and $ProviderProfile -ne 'offline') { throw 'Offline preview cannot enable cloud processing.' }
if ([bool]$AllowReceiptCloud -ne ($ProviderProfile -eq 'siliconflow-receipts')) { throw 'Ordinary receipt cloud processing requires explicit AllowReceiptCloud.' }
if ($OfflinePreview -and $BackupConfigPath) { throw 'Offline preview cannot use backup credentials.' }
if ($BackupConfigPath) { $BackupConfigPath = Assert-Stage0File $BackupConfigPath }
if (-not $IsWindows -or $PSVersionTable.PSVersion.Major -lt 7 -or -not (Get-Command Start-Process).Parameters.ContainsKey('Environment')) { throw 'PowerShell 7 with Hidden/Environment support is required; nothing will be installed.' }
$root = Assert-Stage0Directory $DataRoot
$project = Assert-Stage0Directory $script:Stage0ProjectRoot
if (-not $PythonPath) { $PythonPath = Join-Path $project 'app/.venv/Scripts/python.exe' }
$python = Assert-Stage0File $PythonPath
if ([IO.Path]::GetFileName($python) -ine 'python.exe') { throw 'The locked Python executable is required.' }
$baseOutput = & $python -c 'import sys,json; from pathlib import Path; print(json.dumps(dict(invocation=sys._base_executable,resolved=str(Path(sys._base_executable).resolve()))))'
if ($LASTEXITCODE -ne 0 -or @($baseOutput).Count -ne 1) { throw 'Python identity probe failed.' }
$baseIdentity = [string]$baseOutput | ConvertFrom-Json
$actualExecutable = $baseIdentity.invocation
$actualResolved = Assert-Stage0File $baseIdentity.resolved
$actualHash = Assert-Stage0Interpreter $actualExecutable $actualResolved ''
if ($Port -eq 0) {
    $probe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
    $probe.Start()
    try { $Port = $probe.LocalEndpoint.Port } finally { $probe.Stop() }
}
if ($Port -lt 1024) { throw 'Use a port from 1024 to 65535.' }
$listeners = @(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $Port)
if ($listeners.Count) { throw 'Port is occupied; no occupant was stopped.' }
if ($OfflinePreviewPassword -and -not $OfflinePreview) { throw 'Ephemeral credentials are allowed only with OfflinePreview.' }
if ($OfflinePreview -and -not $OfflinePreviewPassword) { $OfflinePreviewPassword = Read-Host 'One-time offline preview password (12+ characters)' -AsSecureString }
$instance = [guid]::NewGuid().ToString('D')
$runtimeDirectory = Join-Path $project '.runtime'
if (-not (Test-Path -LiteralPath $runtimeDirectory)) { [void](New-Item -ItemType Directory -Path $runtimeDirectory) }
[void](Assert-Stage0Directory $runtimeDirectory)
$instanceDirectory = Join-Path $runtimeDirectory "stage0-$instance"
[void](New-Item -ItemType Directory -Path $instanceDirectory)
[void](Assert-Stage0Directory $instanceDirectory)
$ownerFile = Join-Path $instanceDirectory 'owner.json'
$arguments = @('-m','finance_receipts.cli','serve','--data-root',('"'+$root+'"'),'--host','127.0.0.1','--port',"$Port",'--instance-id',$instance)
$launchWindowStart=[DateTime]::UtcNow.ToString('o')
$owner = [pscustomobject]@{ schema_version='stage0-owner/v2'; status='STARTING'; instance_id=$instance; project_root=$project;
    data_root=$root; root_sha256=(Get-Stage0RootDigest $root); port=$Port; launcher_executable=$python;
    actual_executable=$actualExecutable; actual_resolved_executable=$actualResolved; actual_executable_sha256=$actualHash;
    offline_preview=[bool]$OfflinePreview; launch_window_start=$launchWindowStart; launch_window_end=$null;
    launcher_pid=$null; launcher=$null; actual=$null }
if ($ProviderProfile -ne 'offline') { $owner | Add-Member -NotePropertyName provider_profile -NotePropertyValue $ProviderProfile }
if ($AllowReceiptCloud) { $owner | Add-Member -NotePropertyName allow_receipt_cloud -NotePropertyValue $true }
if ($BackupConfigPath) { $owner | Add-Member -NotePropertyName backup_config -NotePropertyValue $BackupConfigPath }
Write-Stage0Json $ownerFile $owner
$childEnvironment = @{}
$plain = $null
$bstr = [IntPtr]::Zero
$process=$null
try {
    try {
        if ($OfflinePreview) {
            $arguments += '--offline-preview'
            $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($OfflinePreviewPassword)
            $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            if ($plain.Length -lt 12 -or $plain.Length -gt 256) { throw 'Offline password must contain 12 to 256 characters.' }
            $childEnvironment['WZ_FINANCE_OFFLINE_PREVIEW_PASSWORD'] = $plain
        }
        if ($ProviderProfile -ne 'offline') { $arguments += @('--provider-profile',$ProviderProfile) }
        if ($AllowReceiptCloud) { $arguments += '--allow-receipt-cloud' }
        if ($BackupConfigPath) { $arguments += @('--backup-config',('"'+$BackupConfigPath+'"')) }
        $process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $project -WindowStyle Hidden -Environment $childEnvironment -RedirectStandardOutput (Join-Path $instanceDirectory 'stdout.log') -RedirectStandardError (Join-Path $instanceDirectory 'stderr.log') -PassThru
    } finally {
        $childEnvironment.Clear(); $plain=$null; $OfflinePreviewPassword=$null
        if ($bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    }
    $owner.launcher_pid=[int]$process.Id;$owner.launch_window_end=[DateTime]::UtcNow.ToString('o')
    Write-Stage0Json $ownerFile $owner
    $launcher = Get-Stage0Process $process.Id
    $owner.launcher=$launcher;$owner.launcher_executable=$launcher.exe
    Write-Stage0Json $ownerFile $owner
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $deadline) {
        $process.Refresh()
        if ($process.HasExited) { throw 'Runtime exited during startup.' }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/runtime/health" -NoProxy -TimeoutSec 1
        } catch {
            Start-Sleep -Milliseconds 100
            continue
        }
        if ($health.instance_id -cne $instance -or $health.root_sha256 -cne $owner.root_sha256) { throw 'Runtime health identity mismatch.' }
        $actual = Get-Stage0Process ([int]$health.pid)
        if ($actual.pid -ne $launcher.pid -and $actual.parent_pid -ne $launcher.pid) { throw 'Runtime process chain is not owned.' }
        if (-not [StringComparer]::OrdinalIgnoreCase.Equals([string]$actual.exe,[string]$actualResolved) -or
            -not [StringComparer]::OrdinalIgnoreCase.Equals([string]$actual.invocation_exe,[string]$actualExecutable) -or
            -not $actual.command.Contains($instance) -or -not $actual.command.Contains($root)) { throw 'Runtime executable/command/root is not owned.' }
        $owner.actual=$actual;$owner.status='RUNNING'
        Write-Stage0Json $ownerFile $owner
        [void](Assert-Stage0OwnerLive $owner)
        [void](& (Join-Path $PSScriptRoot 'Test-LoopbackOnly.ps1') -InstanceFile $ownerFile)
        return [pscustomobject]@{ InstanceFile=$ownerFile; Url="http://127.0.0.1:$Port"; ProcessId=$actual.pid; InstanceId=$instance }
    }
    throw 'Runtime health deadline expired.'
} catch {
    $owner.launch_window_end=[DateTime]::UtcNow.ToString('o')
    $outcome=Complete-Stage0FailedStart $owner $ownerFile
    if ($outcome -eq 'owned-chain-stopped') { throw "Runtime startup failed; exact owned chain stopped; evidence retained: $instanceDirectory" }
    throw "Runtime startup failed; manual recovery required; evidence retained: $instanceDirectory"
}
