[CmdletBinding()]
param([Parameter(Mandatory)][string]$InstanceFile)
. (Join-Path $PSScriptRoot 'Stage0-Process.ps1')

function Write-Stage0StopFailureReceipt([string]$Directory,$Failure) {
    $first=Join-Path $Directory 'stop-failure.json'
    if(-not(Test-Path -LiteralPath $first)) { Write-Stage0Json $first $Failure;return $first }
    $followup=[pscustomobject]@{schema_version=$Failure.schema_version;instance_id=$Failure.instance_id;
        failure_code=$Failure.failure_code;outcome=$Failure.outcome;recorded_at=$Failure.recorded_at;
        previous_receipt='stop-failure.json'}
    $next=Join-Path $Directory ("stop-failure-$([guid]::NewGuid().ToString('D')).json")
    Write-Stage0Json $next $followup
    return $next
}

function Read-Stage0SuccessReceipt($Owner,[string]$InstanceFile) {
    foreach($processIdentity in @($Owner.actual,$Owner.launcher)) {
        if($null-eq$processIdentity-or$processIdentity.PSObject.Properties.Name-notcontains'invocation_exe'-or
            [string]::IsNullOrWhiteSpace([string]$processIdentity.invocation_exe)) {
            throw 'Stopped owner lacks exact process invocation identity.'
        }
    }
    $receiptPath=Join-Path (Split-Path -Parent $InstanceFile) 'stop-receipt.json'
    $file=Assert-Stage0File $receiptPath
    $item=Get-Item -LiteralPath $file -Force
    if($item.Length-gt16384){throw 'Stop receipt exceeds its bound.'}
    $receipt=Get-Content -LiteralPath $file -Raw -Encoding UTF8|ConvertFrom-Json -DateKind String
    $required=@('schema_version','instance_id','actual_pid','launcher_pid','stopped_at','method','recovery','graceful_drain')
    $names=@($receipt.PSObject.Properties.Name)
    if($names.Count-ne$required.Count-or@($required|Where-Object{$_-notin$names}).Count-ne0-or
        $receipt.schema_version-cne'stage0-stop/v1'-or$receipt.instance_id-cne$Owner.instance_id-or
        [int64]$receipt.actual_pid-ne[int64]$Owner.actual.pid-or[int64]$receipt.launcher_pid-ne[int64]$Owner.launcher.pid-or
        $receipt.method-cne'exact-owned-forced-interruption'-or$receipt.recovery-cne'durable-worker-checkpoints'-or
        $receipt.graceful_drain-isnot[bool]-or[bool]$receipt.graceful_drain-or
        [string]$receipt.stopped_at-notmatch'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{7}Z$') {
        throw 'Stopped owner receipt is invalid.'
    }
    try{[void][DateTime]::ParseExact([string]$receipt.stopped_at,"yyyy-MM-dd'T'HH:mm:ss.fffffff'Z'",[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AssumeUniversal)}
    catch{throw 'Stopped owner receipt timestamp is invalid.'}
    return $receipt
}

function Assert-Stage0RecoveryIdentity($Expected) {
    if($null-eq$Expected-or$Expected.PSObject.Properties.Name-notcontains'pid'-or
        ($Expected.pid-isnot[int]-and$Expected.pid-isnot[long])-or
        [int64]$Expected.pid-le0-or[int64]$Expected.pid-gt[int]::MaxValue) {
        throw 'Committed stop owner has an invalid stable process PID.'
    }
    if($Expected.PSObject.Properties.Name-notcontains'creation_filetime_100ns'-or
        $Expected.creation_filetime_100ns-isnot[string]-or
        [string]$Expected.creation_filetime_100ns-notmatch'^[0-9]+$') {
        throw 'Committed stop owner has an invalid stable process creation identity.'
    }
    $filetime=[int64]0
    if(-not[int64]::TryParse([string]$Expected.creation_filetime_100ns,
        [Globalization.NumberStyles]::None,[Globalization.CultureInfo]::InvariantCulture,[ref]$filetime)) {
        throw 'Committed stop owner has an invalid stable process creation identity.'
    }
    return [pscustomobject]@{pid=[int]$Expected.pid;creation_filetime_100ns=$filetime}
}

function Assert-Stage0RecordedIdentityGone($Expected) {
    $stable=Assert-Stage0RecoveryIdentity $Expected
    $handle=[Stage0Native]::OpenProcess([uint32]0x101001,$false,$stable.pid)
    $openError=[Runtime.InteropServices.Marshal]::GetLastWin32Error()
    if($null-eq$handle-or$handle.IsInvalid) {
        if($null-ne$handle){$handle.Dispose()}
        if($openError-eq87){return}
        throw 'Committed stop process absence could not be proved.'
    }
    try {
        $nativePid=[int][Stage0Native]::GetProcessId($handle)
        if($nativePid-ne$stable.pid){throw 'Committed stop held process PID changed.'}
        $currentFiletime=[int64][Stage0Native]::CreationFileTime($handle)
        if($currentFiletime-eq$stable.creation_filetime_100ns) {
            throw 'Committed stop receipt conflicts with a still-live original process identity.'
        }
    } finally { $handle.Dispose() }
}

function Test-Stage0CommittedStop($Owner,[string]$InstanceFile) {
    $receiptPath=Join-Path (Split-Path -Parent $InstanceFile) 'stop-receipt.json'
    if(-not(Test-Path -LiteralPath $receiptPath)){return $null}
    [void](Assert-Stage0RecoveryIdentity $Owner.actual)
    [void](Assert-Stage0RecoveryIdentity $Owner.launcher)
    $receipt=Read-Stage0SuccessReceipt $Owner $InstanceFile
    Assert-Stage0RecordedIdentityGone $Owner.actual
    if($Owner.launcher.pid-ne$Owner.actual.pid){Assert-Stage0RecordedIdentityGone $Owner.launcher}
    Assert-Stage0PortReleased ([int]$Owner.port) 0
    return $receipt
}

$owner=$null
$context=Get-Stage0FailureContext $InstanceFile
try { $owner=Read-Stage0Owner $InstanceFile } catch {
    $failure=[pscustomobject]@{schema_version='stage0-stop-failure/v1';instance_id=$context.instance_id;
        failure_code='owner_record_unreadable';outcome='manual-recovery-required';recorded_at=[DateTime]::UtcNow.ToString('o')}
    [void](Write-Stage0StopFailureReceipt $context.directory $failure)
    throw
}
if($owner.status-eq'STOPPED') { return Read-Stage0SuccessReceipt $owner $InstanceFile }
$existingReceipt=Join-Path (Split-Path -Parent $InstanceFile) 'stop-receipt.json'
if(Test-Path -LiteralPath $existingReceipt) {
    if($owner.status-cne'RUNNING'){throw 'Success receipt exists for a nonrecoverable owner state.'}
    $receipt=Test-Stage0CommittedStop $owner $InstanceFile
    $owner.status='STOPPED'
    Write-Stage0AtomicJson $InstanceFile $owner
    return $receipt
}
$actualLease=$null;$launcherLease=$null;$successReceiptCommitted=$false
try {
    if($owner.status -ne 'RUNNING'){throw 'Owner record is stale or not ready; refusing to stop.'}
    $actualLease=Open-Stage0ProcessLease $owner.actual
    if($owner.actual.pid -eq $owner.launcher.pid){$launcherLease=$actualLease}else{$launcherLease=Open-Stage0ProcessLease $owner.launcher}
    [void](Confirm-Stage0ProcessLease $actualLease);[void](Confirm-Stage0ProcessLease $launcherLease)
    if($owner.actual.pid -ne $owner.launcher.pid -and $owner.actual.parent_pid -ne $owner.launcher.pid){throw 'Owned Python process chain changed.'}
    [void](Assert-Stage0Interpreter $owner.actual_executable $owner.actual_resolved_executable $owner.actual_executable_sha256)
    Assert-Stage0RuntimeCommand $owner.actual.command $owner
    $health=Invoke-RestMethod -Uri "http://127.0.0.1:$($owner.port)/runtime/health" -NoProxy -TimeoutSec 3
    if($health.instance_id -cne $owner.instance_id -or $health.pid -ne $owner.actual.pid -or $health.root_sha256 -cne $owner.root_sha256){throw 'Health instance does not own this root/process.'}
    if([Stage0Native]::WaitForSingleObject($actualLease.handle,0) -ne 258 -or [Stage0Native]::WaitForSingleObject($launcherLease.handle,0) -ne 258){throw 'Owned process changed during health verification.'}
    [void](Stop-Stage0HeldProcess $actualLease)
    Wait-Stage0ProcessAbsent ([int]$owner.actual.pid)
    if ($owner.actual.pid -ne $owner.launcher.pid) {
        [void](Stop-Stage0HeldProcess $launcherLease)
        Wait-Stage0ProcessAbsent ([int]$owner.launcher.pid)
    }
    Wait-Stage0ProcessAbsent ([int]$owner.actual.pid)
    Wait-Stage0ProcessAbsent ([int]$owner.launcher.pid)
    Assert-Stage0PortReleased ([int]$owner.port)
    $receipt = [pscustomobject]@{ schema_version='stage0-stop/v1'; instance_id=$owner.instance_id; actual_pid=$owner.actual.pid; launcher_pid=$owner.launcher.pid; stopped_at=[DateTime]::UtcNow.ToString('o'); method='exact-owned-forced-interruption'; recovery='durable-worker-checkpoints'; graceful_drain=$false }
    Write-Stage0AtomicJson (Join-Path (Split-Path -Parent $InstanceFile) 'stop-receipt.json') $receipt
    $successReceiptCommitted=$true
    $owner.status='STOPPED'
    Write-Stage0AtomicJson $InstanceFile $owner
    return $receipt
} catch {
    $originalError=$_
    if($successReceiptCommitted){throw $originalError}
    $committed=$null
    try{$committed=Test-Stage0CommittedStop $owner $InstanceFile}catch{$committed=$null}
    if($null-ne$committed){throw $originalError}
    if($null -ne $owner) {
        $actualPid=if($null -ne $owner.actual){[int]$owner.actual.pid}else{0}
        $launcherPid=if($null -ne $owner.launcher){[int]$owner.launcher.pid}else{0}
        $actualAlive=$actualPid -gt 0 -and $null -ne (Get-CimInstance Win32_Process -Filter "ProcessId = $actualPid")
        $launcherAlive=$launcherPid -gt 0 -and $null -ne (Get-CimInstance Win32_Process -Filter "ProcessId = $launcherPid")
        $failureCode='stop_identity_or_process_uncertain'
        if(-not $actualAlive -and -not $launcherAlive) {
            try { Assert-Stage0PortReleased ([int]$owner.port) 0 } catch {
                $owner.status='STOP_FAILED_PORT_OCCUPIED';$failureCode='recorded_port_not_released'
            }
        }
        if($owner.status -ne 'STOP_FAILED_PORT_OCCUPIED') { $owner.status='STOP_FAILED_MANUAL_RECOVERY' }
        Write-Stage0Json $InstanceFile $owner
        $failure=[pscustomobject]@{schema_version='stage0-stop-failure/v1';instance_id=$owner.instance_id;
            failure_code=$failureCode;outcome='manual-recovery-required';recorded_at=[DateTime]::UtcNow.ToString('o')}
        [void](Write-Stage0StopFailureReceipt (Split-Path -Parent $InstanceFile) $failure)
    }
    throw
} finally {
    if($null -ne $launcherLease -and $launcherLease -ne $actualLease){$launcherLease.handle.Dispose()}
    if($null -ne $actualLease){$actualLease.handle.Dispose()}
}
