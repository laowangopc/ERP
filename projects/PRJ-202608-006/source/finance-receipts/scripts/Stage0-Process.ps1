Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$script:Stage0ProjectRoot = Split-Path -Parent $PSScriptRoot

if($null -eq ('Stage0Native' -as [type])) {
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;
public static class Stage0Native {
  [DllImport("kernel32.dll", SetLastError=true)] public static extern SafeProcessHandle OpenProcess(uint access, bool inherit, int pid);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern uint GetProcessId(SafeProcessHandle handle);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool GetProcessTimes(SafeProcessHandle handle, out long creation, out long exit, out long kernel, out long user);
  [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool QueryFullProcessImageNameW(SafeProcessHandle handle, int flags, StringBuilder text, ref int size);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool TerminateProcess(SafeProcessHandle handle, uint exitCode);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern uint WaitForSingleObject(SafeProcessHandle handle, uint milliseconds);
  [DllImport("shell32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CommandLineToArgvW(string command, out int count);
  [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr value);
  public static long CreationFileTime(SafeProcessHandle handle) {
    long creation, exit, kernel, user;
    if(!GetProcessTimes(handle,out creation,out exit,out kernel,out user)) throw new Win32Exception(Marshal.GetLastWin32Error());
    return creation;
  }
  public static string ImagePath(SafeProcessHandle handle) {
    var text=new StringBuilder(32768); int size=text.Capacity;
    if(!QueryFullProcessImageNameW(handle,0,text,ref size)) throw new Win32Exception(Marshal.GetLastWin32Error());
    return text.ToString();
  }
  public static string[] CommandArguments(string command) {
    int count; IntPtr block=CommandLineToArgvW(command,out count);
    if(block==IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
    try { var result=new string[count]; for(int i=0;i<count;i++) result[i]=Marshal.PtrToStringUni(Marshal.ReadIntPtr(block,i*IntPtr.Size)); return result; }
    finally { LocalFree(block); }
  }
}
'@
}

function Open-Stage0NativeHandle([int]$ProcessId) {
    $handle=[Stage0Native]::OpenProcess([uint32]0x101001,$false,$ProcessId)
    if($null -eq $handle -or $handle.IsInvalid) { if($null -ne $handle){$handle.Dispose()};throw 'Owned process handle is unavailable; refusing to stop.' }
    return $handle
}

function Assert-Stage0Directory([string]$Path) {
    if ($Path -notmatch '^[A-Za-z]:[\\/]' -or $Path -match '(^|[\\/])\.{1,2}([\\/]|$)') { throw 'An ordinary local absolute root is required.' }
    $full = [IO.Path]::GetFullPath($Path)
    if ($full.TrimEnd('\','/') -eq [IO.Path]::GetPathRoot($full).TrimEnd('\','/')) { throw 'A drive root is not a data root.' }
    $item = Get-Item -LiteralPath $full -Force
    $cursor = $item
    while ($null -ne $cursor) {
        if ($cursor -isnot [IO.DirectoryInfo] -or ($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Root ancestors must be ordinary directories.' }
        $cursor = $cursor.Parent
    }
    return $item.FullName.TrimEnd('\','/')
}

function Assert-Stage0File([string]$Path) {
    $parent = Assert-Stage0Directory (Split-Path -Parent $Path)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'An ordinary file is required.' }
    return $item.FullName
}

function Get-Stage0Process([int]$ProcessId) {
    if ($ProcessId -le 0) { throw 'Invalid process identity.' }
    $handle=Open-Stage0NativeHandle $ProcessId
    try {
        if([Stage0Native]::WaitForSingleObject($handle,0) -ne 258){throw 'Owned process is no longer live.'}
        $nativePid=[int][Stage0Native]::GetProcessId($handle)
        $filetime=[Stage0Native]::CreationFileTime($handle)
        $exe=[Stage0Native]::ImagePath($handle)
        $record = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId"
        if ($null -eq $record -or [int]$record.ProcessId-ne$nativePid -or -not $record.ExecutablePath -or
            -not $record.CommandLine) {
            throw 'Owned process identity is unavailable; refusing to stop.'
        }
        if([Stage0Native]::WaitForSingleObject($handle,0) -ne 258){throw 'Owned process changed during identity capture.'}
        return [pscustomobject]@{ pid=$nativePid; parent_pid=[int]$record.ParentProcessId;
            creation_filetime_100ns=$filetime.ToString([Globalization.CultureInfo]::InvariantCulture);
            started=[DateTime]::FromFileTimeUtc($filetime).ToString('o');exe=$exe;
            invocation_exe=[string]$record.ExecutablePath;command=[string]$record.CommandLine }
    } finally { $handle.Dispose() }
}

function Read-Stage0ProcessSnapshot($Handle,[int]$ProcessId) {
    if([Stage0Native]::WaitForSingleObject($Handle,0) -ne 258){throw 'Held process is no longer live.'}
    $nativePid=[int][Stage0Native]::GetProcessId($Handle)
    if($nativePid-ne$ProcessId){throw 'Held process PID changed.'}
    $filetime=[Stage0Native]::CreationFileTime($Handle)
    $exe=[Stage0Native]::ImagePath($Handle)
    $record=Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId"
    if($null-eq$record-or[int]$record.ProcessId-ne$nativePid-or-not$record.ExecutablePath-or-not$record.CommandLine){
        throw 'Held process identity is unavailable.'
    }
    if([Stage0Native]::WaitForSingleObject($Handle,0) -ne 258){throw 'Held process changed during identity capture.'}
    return [pscustomobject]@{pid=$nativePid;parent_pid=[int]$record.ParentProcessId;
        creation_filetime_100ns=$filetime.ToString([Globalization.CultureInfo]::InvariantCulture);
        started=[DateTime]::FromFileTimeUtc($filetime).ToString('o');exe=$exe;
        invocation_exe=[string]$record.ExecutablePath;command=[string]$record.CommandLine}
}

function Open-Stage0ProcessLease($Expected) {
    if($Expected.PSObject.Properties.Name -notcontains 'invocation_exe' -or
        [string]::IsNullOrWhiteSpace([string]$Expected.invocation_exe)){throw 'Owner lacks exact process invocation identity.'}
    if($null -eq $Expected.creation_filetime_100ns -or [string]$Expected.creation_filetime_100ns -notmatch '^[0-9]+$'){throw 'Owner lacks exact process creation identity.'}
    $handle=Open-Stage0NativeHandle ([int]$Expected.pid)
    try {
        if([Stage0Native]::GetProcessId($handle) -ne [uint32]$Expected.pid){throw 'Held process PID changed.'}
        $filetime=[Stage0Native]::CreationFileTime($handle)
        if($filetime.ToString([Globalization.CultureInfo]::InvariantCulture) -cne [string]$Expected.creation_filetime_100ns){throw 'Held process creation identity changed.'}
        $expectedStarted=$Expected.started
        if($expectedStarted -is [DateTime]){$expectedStarted=$expectedStarted.ToUniversalTime().ToString('o')}
        if([DateTime]::FromFileTimeUtc($filetime).ToString('o') -cne [string]$expectedStarted){throw 'Held process display identity changed.'}
        $exe=[Stage0Native]::ImagePath($handle)
        if(-not [StringComparer]::OrdinalIgnoreCase.Equals($exe,[string]$Expected.exe)){throw 'Held process executable changed.'}
        if([Stage0Native]::WaitForSingleObject($handle,0) -ne 258){throw 'Held process is no longer live.'}
        return [pscustomobject]@{handle=$handle;pid=[int]$Expected.pid;expected=$Expected}
    } catch { $handle.Dispose();throw }
}

function Confirm-Stage0ProcessLease($Lease) {
    if([Stage0Native]::WaitForSingleObject($Lease.handle,0) -ne 258){throw 'Held process is no longer live.'}
    $record=Get-CimInstance Win32_Process -Filter "ProcessId = $($Lease.pid)"
    if($null -eq $record -or -not $record.ExecutablePath -or
        -not [StringComparer]::OrdinalIgnoreCase.Equals([string]$record.ExecutablePath,[string]$Lease.expected.invocation_exe) -or
        [int]$record.ParentProcessId -ne [int]$Lease.expected.parent_pid -or
        [string]$record.CommandLine -cne [string]$Lease.expected.command){throw 'Held process command identity changed.'}
    if([Stage0Native]::WaitForSingleObject($Lease.handle,0) -ne 258){throw 'Held process changed during identity verification.'}
    return $record
}

function Assert-Stage0RuntimeCommand([string]$Command,$Owner) {
    $actual=@([Stage0Native]::CommandArguments($Command))
    $expected=@($Owner.actual_executable,'-m','finance_receipts.cli','serve','--data-root',$Owner.data_root,
        '--host','127.0.0.1','--port',([string]$Owner.port),'--instance-id',$Owner.instance_id)
    $offlinePreview=($Owner.PSObject.Properties.Name -contains 'offline_preview') -and [bool]$Owner.offline_preview
    if($offlinePreview){$expected+='--offline-preview'}
    $profile=if($Owner.PSObject.Properties.Name -contains 'provider_profile'){[string]$Owner.provider_profile}else{'offline'}
    if($profile -notin @('offline','glm-flash-synthetic','siliconflow-synthetic','siliconflow-receipts')){throw 'Unknown owned provider profile.'}
    if($offlinePreview -and $profile -ne 'offline'){throw 'Offline owner cannot enable cloud.'}
    $cloud=($Owner.PSObject.Properties.Name -contains 'allow_receipt_cloud') -and ($Owner.allow_receipt_cloud -is [bool]) -and $Owner.allow_receipt_cloud
    if([bool]$cloud -ne ($profile -eq 'siliconflow-receipts')){throw 'Owned cloud permission mismatch.'}
    if($profile -ne 'offline'){$expected+=@('--provider-profile',$profile)}
    if($cloud){$expected+='--allow-receipt-cloud'}
    if($Owner.PSObject.Properties.Name -contains 'backup_config'){
        if($offlinePreview){throw 'Offline owner cannot enable backup credentials.'}
        # Ownership compares the captured command, not the current config file.
        # Removing an operator config must not make its exact process un-stoppable.
        $backupConfig=$Owner.backup_config
        if($backupConfig -isnot [string] -or [string]::IsNullOrWhiteSpace($backupConfig) -or
            -not [IO.Path]::IsPathFullyQualified($backupConfig) -or
            -not [StringComparer]::OrdinalIgnoreCase.Equals([IO.Path]::GetFullPath($backupConfig),$backupConfig)){throw 'Owned backup configuration path is invalid.'}
        $expected+=@('--backup-config',$backupConfig)
    }
    if($actual.Count -ne $expected.Count){throw 'Owned runtime command argument count changed.'}
    for($index=0;$index-lt$expected.Count;$index++){
        if($index-eq0){if(-not[StringComparer]::OrdinalIgnoreCase.Equals([string]$actual[$index],[string]$expected[$index])){throw 'Owned runtime executable argument changed.'}}
        elseif([string]$actual[$index]-cne[string]$expected[$index]){throw 'Owned runtime command arguments changed.'}
    }
}

function Stop-Stage0HeldProcess($Lease,[int]$Seconds=10) {
    if($null -eq $Lease -or $null -eq $Lease.handle -or $Lease.handle.IsClosed -or $Lease.handle.IsInvalid){throw 'A live held process lease is required.'}
    $state=[Stage0Native]::WaitForSingleObject($Lease.handle,0)
    if($state -eq 0){return 'already-exited'}
    if($state -ne 258){throw 'Held process wait failed.'}
    if(-not [Stage0Native]::TerminateProcess($Lease.handle,1)){
        if([Stage0Native]::WaitForSingleObject($Lease.handle,[uint32]($Seconds*1000)) -eq 0){return 'already-exited'}
        throw 'Held process termination failed.'
    }
    $wait=[Stage0Native]::WaitForSingleObject($Lease.handle,[uint32]($Seconds*1000))
    if($wait -ne 0){throw 'Held process did not exit before the deadline.'}
    return 'terminated'
}

function Assert-Stage0ProcessMatch($Expected) {
    $current = Get-Stage0Process ([int]$Expected.pid)
    foreach ($field in @('pid','parent_pid','started','exe','invocation_exe','command')) {
        $expectedValue = $Expected.$field
        if ($field -eq 'started' -and $expectedValue -is [DateTime]) { $expectedValue = $expectedValue.ToUniversalTime().ToString('o') }
        if ($field -in @('exe','invocation_exe')) {
            if (-not [StringComparer]::OrdinalIgnoreCase.Equals([string]$current.$field,[string]$expectedValue)) { throw 'Process identity changed; refusing to stop.' }
        } elseif ($current.$field -cne $expectedValue) { throw 'Process identity changed; refusing to stop.' }
    }
    return $current
}

function Get-Stage0RootDigest([string]$Root) {
    $canonical = (Get-Item -LiteralPath (Assert-Stage0Directory $Root) -Force).FullName.TrimEnd('\','/')
    $bytes = [Text.Encoding]::UTF8.GetBytes($canonical)
    return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
}

function Assert-Stage0Interpreter([string]$Invocation,[string]$Resolved,[string]$ExpectedHash) {
    # uv's configured version alias may be a junction; this exception is never used for data roots.
    $ordinary = Assert-Stage0File $Resolved
    $directory = Get-Item -LiteralPath (Split-Path -Parent $Invocation) -Force
    [void](Assert-Stage0Directory $directory.Parent.FullName)
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        $target = $directory.ResolveLinkTarget($true)
        if ($null -eq $target -or -not [StringComparer]::OrdinalIgnoreCase.Equals((Join-Path $target.FullName 'python.exe'),$ordinary)) { throw 'Configured interpreter alias changed.' }
    } elseif (-not [StringComparer]::OrdinalIgnoreCase.Equals([IO.Path]::GetFullPath($Invocation),$ordinary)) { throw 'Interpreter physical identity changed.' }
    $digest = (Get-FileHash -LiteralPath $ordinary -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ExpectedHash -and $digest -cne $ExpectedHash) { throw 'Interpreter bytes changed.' }
    return $digest
}

function Read-Stage0Owner([string]$InstanceFile) {
    $project = Assert-Stage0Directory $script:Stage0ProjectRoot
    $file = Assert-Stage0File $InstanceFile
    $item = Get-Item -LiteralPath $file
    if ($item.Length -gt 65536) { throw 'Owner record exceeds its bound.' }
    $owner = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
    $id = [guid]::ParseExact($owner.instance_id,'D').ToString('D')
    $expected = Join-Path $project ".runtime/stage0-$id/owner.json"
    if (-not [StringComparer]::OrdinalIgnoreCase.Equals($file,[IO.Path]::GetFullPath($expected)) -or
        -not [StringComparer]::OrdinalIgnoreCase.Equals([string]$owner.project_root,$project) -or
        $owner.schema_version -notin @('stage0-owner/v1','stage0-owner/v2')) { throw 'Owner record is not in this project instance directory.' }
    $root = Assert-Stage0Directory $owner.data_root
    if ($owner.root_sha256 -cne (Get-Stage0RootDigest $root) -or $owner.port -lt 1024 -or $owner.port -gt 65535) { throw 'Owner root or port does not match.' }
    return $owner
}

function Get-Stage0FailureContext([string]$InstanceFile) {
    $project=Assert-Stage0Directory $script:Stage0ProjectRoot
    if($InstanceFile-notmatch'^[A-Za-z]:[\\/]' -or $InstanceFile-match'(^|[\\/])\.{1,2}([\\/]|$)'){
        throw 'Instance failure path is not trustworthy.'
    }
    $file=[IO.Path]::GetFullPath($InstanceFile)
    if((Split-Path -Leaf $file)-cne'owner.json'){throw 'Instance failure path is not trustworthy.'}
    $instanceDirectory=Assert-Stage0Directory (Split-Path -Parent $file)
    $name=Split-Path -Leaf $instanceDirectory
    if($name -notmatch '^stage0-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$'){throw 'Instance failure path is not trustworthy.'}
    $id=[guid]::ParseExact($Matches[1],'D').ToString('D')
    $expected=Join-Path $project ".runtime/stage0-$id/owner.json"
    if(-not [StringComparer]::OrdinalIgnoreCase.Equals($file,[IO.Path]::GetFullPath($expected))){throw 'Instance failure path is not trustworthy.'}
    return [pscustomobject]@{instance_id=$id;directory=$instanceDirectory}
}

function Assert-Stage0OwnerLive($Owner) {
    if ($Owner.status -ne 'RUNNING') { throw 'Owner record is stale or not ready; refusing to stop.' }
    $actualLease=$null;$launcherLease=$null
    try {
        $actualLease=Open-Stage0ProcessLease $Owner.actual
        if($Owner.actual.pid-eq$Owner.launcher.pid){$launcherLease=$actualLease}else{$launcherLease=Open-Stage0ProcessLease $Owner.launcher}
        [void](Confirm-Stage0ProcessLease $actualLease);[void](Confirm-Stage0ProcessLease $launcherLease)
        if ($Owner.actual.pid -ne $Owner.launcher.pid -and $Owner.actual.parent_pid -ne $Owner.launcher.pid) { throw 'Owned Python process chain changed.' }
        [void](Assert-Stage0Interpreter $Owner.actual_executable $Owner.actual_resolved_executable $Owner.actual_executable_sha256)
        Assert-Stage0RuntimeCommand $Owner.actual.command $Owner
        $health=Invoke-RestMethod -Uri "http://127.0.0.1:$($Owner.port)/runtime/health" -NoProxy -TimeoutSec 3
        if($health.instance_id-cne$Owner.instance_id-or$health.pid-ne$Owner.actual.pid-or$health.root_sha256-cne$Owner.root_sha256){throw 'Health instance does not own this root/process.'}
        return $health
    } finally {if($null-ne$launcherLease-and$launcherLease-ne$actualLease){$launcherLease.handle.Dispose()};if($null-ne$actualLease){$actualLease.handle.Dispose()}}
}

function Write-Stage0Json([string]$Path,$Value) {
    [IO.File]::WriteAllText($Path,($Value | ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
}

function Write-Stage0AtomicJson([string]$Path,$Value) {
    $directory=Assert-Stage0Directory (Split-Path -Parent $Path)
    $destination=[IO.Path]::GetFullPath($Path)
    if(-not [StringComparer]::OrdinalIgnoreCase.Equals((Split-Path -Parent $destination),$directory)) {
        throw 'Atomic JSON destination escaped its ordinary directory.'
    }
    if(Test-Path -LiteralPath $destination){[void](Assert-Stage0File $destination)}
    $temporary=Join-Path $directory ((Split-Path -Leaf $destination)+'.stage0-tmp-'+[guid]::NewGuid().ToString('N'))
    $bytes=[Text.UTF8Encoding]::new($false).GetBytes(($Value|ConvertTo-Json -Depth 8))
    $stream=$null
    $temporaryCreated=$false
    try {
        $stream=[IO.FileStream]::new($temporary,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,
            [IO.FileShare]::None,4096,[IO.FileOptions]::WriteThrough)
        $temporaryCreated=$true
        $stream.Write($bytes,0,$bytes.Length)
        $stream.Flush($true)
        $stream.Dispose();$stream=$null
        [IO.File]::Move($temporary,$destination,$true)
    } catch {
        $originalError=$_
        try {
            try { if($null-ne$stream){$stream.Dispose();$stream=$null} } catch {}
        } finally {
            if($temporaryCreated){try{if(Test-Path -LiteralPath $temporary){[IO.File]::Delete($temporary)}}catch{}}
        }
        throw $originalError
    }
}

function Wait-Stage0ProcessAbsent([int]$ProcessId,[int]$Seconds=10) {
    $deadline=[DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        if ($null -eq (Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId")) { return }
        Start-Sleep -Milliseconds 100
    } while([DateTime]::UtcNow -lt $deadline)
    throw 'Owned process did not exit before the deadline.'
}

function Assert-Stage0PortReleased([int]$Port,[int]$Seconds=10) {
    $deadline=[DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $probe=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,$Port)
        try { $probe.Start(); return } catch {
            if([DateTime]::UtcNow -ge $deadline) { throw 'Recorded loopback port is not released.' }
        } finally { $probe.Stop() }
        Start-Sleep -Milliseconds 100
    } while([DateTime]::UtcNow -lt $deadline)
    throw 'Recorded loopback port is not released.'
}

function Open-Stage0OwnedActualLease($Owner,$LauncherLease) {
    if($null-ne$Owner.actual){
        if($Owner.actual.pid-eq$LauncherLease.pid){return $LauncherLease}
        $known=Open-Stage0ProcessLease $Owner.actual
        try{[void](Confirm-Stage0ProcessLease $known);return $known}catch{$known.handle.Dispose();throw}
    }
    if($null-eq$LauncherLease){return $null}
    [void](Assert-Stage0Interpreter $Owner.actual_executable $Owner.actual_resolved_executable $Owner.actual_executable_sha256)
    $windowStart=[DateTimeOffset]::Parse([string]$Owner.launch_window_start).UtcDateTime
    $windowEnd=[DateTimeOffset]::Parse([string]$Owner.launch_window_end).UtcDateTime
    function Test-OwnedActualCandidate($Candidate) {
        $started=[DateTimeOffset]::Parse([string]$Candidate.started).UtcDateTime
        return ($started -ge $windowStart -and $started -le $windowEnd -and
            [StringComparer]::OrdinalIgnoreCase.Equals([string]$Candidate.exe,[string]$Owner.actual_resolved_executable) -and
            [StringComparer]::OrdinalIgnoreCase.Equals([string]$Candidate.invocation_exe,[string]$Owner.actual_executable) -and
            $Candidate.command.Contains($Owner.instance_id) -and $Candidate.command.Contains($Owner.data_root) -and
            $Candidate.command.Contains('finance_receipts.cli'))
    }
    if (Test-OwnedActualCandidate $LauncherLease.expected) { return $LauncherLease }
    $candidatePids=@(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($LauncherLease.pid)" |
        ForEach-Object{[int]$_.ProcessId}|Sort-Object -Unique)
    $leases=@()
    $selected=$null
    try{
        # No candidate identity is trusted until every candidate PID is bound to a held native handle.
        foreach($candidatePid in $candidatePids){
            $leases+=[pscustomobject]@{handle=(Open-Stage0NativeHandle $candidatePid);pid=$candidatePid;expected=$null}
        }
        $matches=@()
        foreach($lease in $leases){
            $lease.expected=Read-Stage0ProcessSnapshot $lease.handle $lease.pid
            if(Test-OwnedActualCandidate $lease.expected){$matches+=$lease}
        }
        if($matches.Count-gt1){throw 'Owned runtime process chain is ambiguous.'}
        if($matches.Count-eq0){return $null}
        $selected=$matches[0]
        foreach($lease in $leases){if($lease-ne$selected){$lease.handle.Dispose()}}
        $leases=@($selected)
        return $selected
    } finally {
        if($null-eq$selected){foreach($lease in $leases){$lease.handle.Dispose()}}
    }
}

function Complete-Stage0FailedStart($Owner,[string]$OwnerFile) {
    $outcome='manual-recovery-required'
    $launcherLease=$null;$actualLease=$null
    try {
        if($null -eq $Owner.launcher) { throw 'Launcher identity was not captured.' }
        $launcherLease=Open-Stage0ProcessLease $Owner.launcher
        [void](Confirm-Stage0ProcessLease $launcherLease)
        $actualLease=Open-Stage0OwnedActualLease $Owner $launcherLease
        if($null-eq$actualLease){throw 'Actual process identity is unavailable.'}
        $actual=$actualLease.expected
        [void](Confirm-Stage0ProcessLease $launcherLease);[void](Confirm-Stage0ProcessLease $actualLease)
        if($actual.pid-ne$Owner.launcher.pid-and$actual.parent_pid-ne$Owner.launcher.pid){throw 'Owned Python process chain changed.'}
        $Owner.actual=$actual;Write-Stage0Json $OwnerFile $Owner
        Assert-Stage0RuntimeCommand $actual.command $Owner
        [void](Stop-Stage0HeldProcess $actualLease);Wait-Stage0ProcessAbsent ([int]$actual.pid)
        if($actual.pid-ne$Owner.launcher.pid){[void](Stop-Stage0HeldProcess $launcherLease);Wait-Stage0ProcessAbsent ([int]$Owner.launcher.pid)}
        Wait-Stage0ProcessAbsent ([int]$Owner.launcher.pid)
        if ($null -ne $Owner.actual) { Wait-Stage0ProcessAbsent ([int]$Owner.actual.pid) }
        Assert-Stage0PortReleased ([int]$Owner.port)
        $Owner.status='START_FAILED_CLEANED'
        $outcome='owned-chain-stopped'
    } catch {
        $Owner.status='START_FAILED_MANUAL_RECOVERY'
    } finally {
        if($null-ne$actualLease-and$actualLease-ne$launcherLease){$actualLease.handle.Dispose()}
        if($null-ne$launcherLease){$launcherLease.handle.Dispose()}
    }
    Write-Stage0Json $OwnerFile $Owner
    $receipt=[pscustomobject]@{ schema_version='stage0-start-failure/v1'; instance_id=$Owner.instance_id;
        failure_code='runtime_health_not_verified'; outcome=$outcome; recorded_at=[DateTime]::UtcNow.ToString('o') }
    Write-Stage0Json (Join-Path (Split-Path -Parent $OwnerFile) 'start-failure.json') $receipt
    return $outcome
}
