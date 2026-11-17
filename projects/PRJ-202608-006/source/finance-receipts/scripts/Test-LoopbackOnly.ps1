[CmdletBinding()]
param([Parameter(Mandatory)][string]$InstanceFile)
. (Join-Path $PSScriptRoot 'Stage0-Process.ps1')
$owner = Read-Stage0Owner $InstanceFile
[void](Assert-Stage0OwnerLive $owner)
$identities = @([int]$owner.actual.pid,[int]$owner.launcher.pid) | Select-Object -Unique
$listeners = @(Get-NetTCPConnection -State Listen | Where-Object { $_.OwningProcess -in $identities })
if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -cne '127.0.0.1' -or $listeners[0].LocalPort -ne $owner.port -or $listeners[0].OwningProcess -ne $owner.actual.pid) { throw 'Owned listener is not exactly the designated IPv4 loopback port.' }
return [pscustomobject]@{ LoopbackOnly=$true; ProcessId=$owner.actual.pid; Port=$owner.port; InstanceId=$owner.instance_id }
