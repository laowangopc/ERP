#requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$Install,
    [switch]$AcceptSyntheticScope,
    [switch]$Production,
    [ValidatePattern('^[a-z0-9-]{1,32}$')][string]$InstanceName = 'staging-01',
    [string]$Address = '192.168.1.10',
    [int]$PortalPort = 8443,
    [int]$FinancePort = 8444,
    [int]$PortalBackend = 8872,
    [int]$FinanceBackend = 8873,
    [switch]$EnableHarness,
    [string]$HarnessModelOrigin,
    [string]$HarnessModelId,
    [switch]$ConfirmLocalModelOnly,
    [ValidateSet('local','siliconflow')][string]$HarnessModelProvider = 'local',
    [switch]$ConfirmCloudModel,
    [ValidateSet('finance','legal','people','admin')][string[]]$ModelCloudDomains = @('finance'),
    [ValidateRange(1,1000000)][int]$ModelBudgetMaxCalls = 100,
    [ValidateRange(1,1000000000)][int]$ModelBudgetTotalTokens = 100000,
    [ValidateRange(1,1000000)][int]$ModelBudgetReserveTokens = 4096,
    [string]$VisionModel = 'Qwen/Qwen3.5-9B',
    [string]$ReasoningModel = 'Qwen/Qwen3.5-9B',
    [string]$FallbackModel = 'Qwen/Qwen3-VL-32B-Instruct',
    [switch]$EnableKnowledge,
    [string]$KnowledgeOrigin,
    [string]$KnowledgeSourceRoot
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$package = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\..\..')).ProviderPath
$manifestHash = Verify-LanPackage $package
$modelConfiguration = $null
if ($Production) {
    $modelJson = & (Join-Path $package 'finance\python\python.exe') -I -B (Join-Path $PSScriptRoot 'model_settings.py') --domains ($ModelCloudDomains -join ',') --max-calls $ModelBudgetMaxCalls --total-tokens $ModelBudgetTotalTokens --reserve-tokens $ModelBudgetReserveTokens --vision-model $VisionModel --reasoning-model $ReasoningModel --fallback-model $FallbackModel
    if ($LASTEXITCODE -ne 0) { throw 'Cloud model scope or budget preflight failed; nothing installed.' }
    $modelConfiguration = $modelJson | ConvertFrom-Json
} elseif (@('ModelCloudDomains','ModelBudgetMaxCalls','ModelBudgetTotalTokens','ModelBudgetReserveTokens','VisionModel','ReasoningModel','FallbackModel') | Where-Object { $PSBoundParameters.ContainsKey($_) }) {
    throw 'Cloud model settings require explicit -Production; synthetic staging never enables cloud calls.'
}
$knowledgeConfiguration = $null
if ($EnableKnowledge) {
    if (-not $Production) { throw 'Company knowledge requires explicit -Production; staging never adopts company sources.' }
    $plannedKnowledgeRoot = Assert-OrdinaryPath ('D:\CodexRuntime\function-agents-integration\lan-' + $InstanceName) -Local
    $knowledgeJson = & (Join-Path $package 'finance\python\python.exe') -I -B (Join-Path $PSScriptRoot 'knowledge_settings.py') --root $plannedKnowledgeRoot --origin $KnowledgeOrigin --source-root $KnowledgeSourceRoot --portal-port $PortalPort --finance-port $FinancePort --portal-backend $PortalBackend --finance-backend $FinanceBackend
    if ($LASTEXITCODE -ne 0) { throw 'Knowledge source configuration preflight failed; nothing installed.' }
    $knowledgeConfiguration = $knowledgeJson | ConvertFrom-Json
} elseif ($KnowledgeOrigin -or $KnowledgeSourceRoot) { throw 'Knowledge connection options require explicit -EnableKnowledge.' }
$harnessManifestHash = $null
if ($EnableHarness) {
    $harnessBundle = Assert-OrdinaryPath (Join-Path $package 'harness')
    $harnessManifest = Assert-OrdinaryPath (Join-Path $harnessBundle 'harness-runtime-manifest.json')
    $harnessManifestHash = (Get-FileHash -LiteralPath $harnessManifest -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($HarnessModelProvider -eq 'siliconflow') {
        if (-not $Production -or -not $ConfirmCloudModel -or $ConfirmLocalModelOnly) { throw 'Cloud Harness requires production scope and explicit -ConfirmCloudModel, not local-only confirmation.' }
        $broker = 'http://127.0.0.1:' + $PortalBackend
        if ($HarnessModelOrigin -and $HarnessModelOrigin -cne $broker) { throw 'Cloud Harness must use the same-host application broker.' }
        if ($HarnessModelId -and $HarnessModelId -cne $ReasoningModel) { throw 'Cloud Harness model must match the configured reasoning model.' }
        $HarnessModelOrigin = $broker
        $HarnessModelId = $ReasoningModel
        & (Join-Path $package 'finance\python\python.exe') -I -B (Join-Path $PSScriptRoot 'harness_bundle.py') --bundle $harnessBundle --expected-sha256 $harnessManifestHash --model-origin $HarnessModelOrigin --model-id $HarnessModelId --model-provider siliconflow --backend-port $PortalBackend --confirm-cloud
    } else {
        if (-not $ConfirmLocalModelOnly) { throw 'Explicit same-host model confirmation required for Harness.' }
        if ($ConfirmCloudModel) { throw 'Do not mix cloud confirmation with a local Harness model.' }
        & (Join-Path $package 'finance\python\python.exe') -I -B (Join-Path $PSScriptRoot 'harness_bundle.py') --bundle $harnessBundle --expected-sha256 $harnessManifestHash --model-origin $HarnessModelOrigin --model-id $HarnessModelId --confirm-local-only
    }
    if ($LASTEXITCODE -ne 0) { throw 'Harness component or model configuration preflight failed; nothing installed.' }
} elseif ($HarnessModelOrigin -or $HarnessModelId -or $ConfirmLocalModelOnly -or $ConfirmCloudModel -or $HarnessModelProvider -ne 'local') {
    throw 'Harness settings require explicit -EnableHarness.'
}
$addressValue = $null
if (-not [Net.IPAddress]::TryParse($Address, [ref]$addressValue) -or $addressValue.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or $addressValue.ToString() -ne $Address) { throw 'Canonical IPv4 address required.' }
$octets = $addressValue.GetAddressBytes()
if (-not ($octets[0] -eq 10 -or ($octets[0] -eq 172 -and $octets[1] -ge 16 -and $octets[1] -le 31) -or ($octets[0] -eq 192 -and $octets[1] -eq 168))) { throw 'Private LAN address required.' }
if (-not (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Where-Object IPAddress -eq $Address)) { throw 'This is not the specified central host. Nothing installed.' }
$ports = @($PortalPort, $FinancePort, $PortalBackend, $FinanceBackend)
if (@($ports | Select-Object -Unique).Count -ne 4 -or @($ports | Where-Object { $_ -lt 1024 -or $_ -gt 65535 }).Count) { throw 'Four distinct unprivileged ports required.' }
foreach ($entry in @(@($Address,$PortalPort), @($Address,$FinancePort), @('127.0.0.1',$PortalBackend), @('127.0.0.1',$FinanceBackend))) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Parse($entry[0]), [int]$entry[1])
    $listener.Server.ExclusiveAddressUse = $true
    try { $listener.Start() } finally { $listener.Stop() }
}
$root = Assert-OrdinaryPath ('D:\CodexRuntime\function-agents-integration\lan-' + $InstanceName) -Local
if (Test-Path -LiteralPath $root) { throw 'Target already exists. No existing installation or data will be overwritten.' }
$drive = Get-Volume -DriveLetter D -ErrorAction Stop
if ($drive.FileSystem -ne 'NTFS' -or $drive.SizeRemaining -lt 2GB) { throw 'D: must be NTFS with at least 2 GB free.' }
$taskName = 'Mingshu-FunctionAgents-LAN-' + $InstanceName
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'Task name already exists.' }
if (Get-ScheduledTask -TaskName ($taskName + '-Backup') -ErrorAction SilentlyContinue) { throw 'Backup task name already exists.' }
if (Get-NetFirewallRule -Name $taskName -ErrorAction SilentlyContinue) { throw 'Firewall rule name already exists.' }
$interfaces = @(Get-NetIPAddress -IPAddress $Address -AddressFamily IPv4)
$profile = Get-NetConnectionProfile -InterfaceIndex $interfaces[0].InterfaceIndex
if ($profile.NetworkCategory -ne 'Private') { throw 'The selected LAN interface must already use the Private firewall profile. No network profile was changed.' }
Write-Host 'Preflight PASS. Planned installation:'
Write-Host "  New directory: $root"
Write-Host "  Startup task: $taskName, built-in LocalService, limited privileges"
if ($Production) { Write-Host '  Daily 03:00 local-time cold backup task (SYSTEM); short service interruption; retains all backups.' }
Write-Host "  Firewall: inbound TCP $PortalPort,$FinancePort; exact local IP $Address; LocalSubnet; Private profile"
Write-Host '  No change to existing finance data, users, certificate trust, SMB shares or other tasks.'
Write-Host $(if ($Production) { '  Real-data workspace. SiliconFlow scope: ' + ($ModelCloudDomains -join ',') + '; each request still needs explicit consent.' } else { '  Synthetic staging ONLY. No real HR/contracts; no cloud model calls.' })
if ($Production) { Write-Host ('  Portal model ceilings: ' + $ModelBudgetMaxCalls + ' calls / ' + $ModelBudgetTotalTokens + ' tokens; no automatic reset. Not a currency quote.') }
if (-not $Install) { Write-Host 'Check only. Re-run with -Install -AcceptSyntheticScope to perform these changes.'; return }
if (-not $Production -and -not $AcceptSyntheticScope) { throw 'Select -Production or explicitly accept synthetic scope.' }
Assert-Admin
$password = Read-Host 'Set NEW admin password (12+ chars; does not reset any old account)' -AsSecureString
if ($password.Length -lt 12) { throw 'At least 12 characters required.' }
$confirm = Read-Host 'Repeat NEW password' -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($password)
$confirmPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($confirm)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if ($plain -cne [Runtime.InteropServices.Marshal]::PtrToStringBSTR($confirmPointer)) { throw 'Passwords differ. Nothing installed.' }
    Add-Type -AssemblyName System.Security
    $bytes = [Text.Encoding]::UTF8.GetBytes($plain)
    try { $protected = [Security.Cryptography.ProtectedData]::Protect($bytes, $null, [Security.Cryptography.DataProtectionScope]::LocalMachine) } finally { [Array]::Clear($bytes, 0, $bytes.Length) }
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($confirmPointer)
    $plain = $null
}
if ($Production) {
    $apiSecret = Read-Host 'SiliconFlow API key (hidden; configured cloud functions only)' -AsSecureString
    $apiPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($apiSecret)
    try {
        $apiPlain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($apiPointer)
        if ($apiPlain -notmatch '^sk-[A-Za-z0-9_-]{16,200}$') { throw 'Invalid SiliconFlow key format. Nothing installed.' }
        $apiBytes = [Text.Encoding]::UTF8.GetBytes($apiPlain)
        try { $apiProtected = [Security.Cryptography.ProtectedData]::Protect($apiBytes, $null, [Security.Cryptography.DataProtectionScope]::LocalMachine) } finally { [Array]::Clear($apiBytes, 0, $apiBytes.Length) }
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($apiPointer)
        $apiPlain = $null
    }
}
# New root is created with protected ACL before any credentials/data are written.
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
}
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new('S-1-5-19'), 'ReadAndExecute', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
# Validate the instance (strictly BELOW the runtime), not the shared runtime
# parent itself. The parent is allowed here only as that validated instance's
# ancestor. Recheck before and after creation, retaining link/escape rejection.
$root = Assert-OrdinaryPath $root -Local
$parent = Assert-OrdinaryPath (Split-Path -Path $root -Parent)
[IO.Directory]::CreateDirectory($parent) | Out-Null
Assert-OrdinaryPath $root -Local | Out-Null
$directory = [IO.DirectoryInfo]::new($root)
$directory.Create($acl)
foreach ($name in @('state', 'data', 'secrets', 'backups')) {
    $target = Join-Path $root $name
    [IO.Directory]::CreateDirectory($target) | Out-Null
    if ($name -ne 'backups') {
        $childAcl = Get-Acl -LiteralPath $target
        $rights = if ($name -eq 'secrets') { 'ReadAndExecute' } else { 'Modify' }
        $childAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new('S-1-5-19'), $rights, 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        Set-Acl -LiteralPath $target -AclObject $childAcl
    } else {
        $backupAcl = [Security.AccessControl.DirectorySecurity]::new()
        $backupAcl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) { $backupAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')) }
        Set-Acl -LiteralPath $target -AclObject $backupAcl
    }
}
[IO.Directory]::CreateDirectory((Join-Path $root 'state\temp')) | Out-Null
[IO.File]::WriteAllBytes((Join-Path $root 'secrets\password.dpapi'), $protected)
if ($Production) { [IO.File]::WriteAllBytes((Join-Path $root 'secrets\siliconflow.dpapi'), $apiProtected) }
Copy-Item -LiteralPath $package -Destination (Join-Path $root 'release') -Recurse -ErrorAction Stop
$installedHash = Verify-LanPackage (Join-Path $root 'release')
if ($installedHash -ne $manifestHash) { throw 'Copied package hash mismatch. No task installed. Preserve directory for diagnosis.' }
$configuration = [ordered]@{ schema='function-agents-lan-staging/1'; mode='synthetic-only'; address=$Address; portal_port=$PortalPort; finance_port=$FinancePort; portal_backend=$PortalBackend; finance_backend=$FinanceBackend; task_name=$taskName; manifest_sha256=$manifestHash; installed_utc=[DateTime]::UtcNow.ToString('o') }
if ($Production) {
    $configuration.schema='function-agents-lan-real/1'; $configuration.mode='production'
    $configuration.model_provider = $modelConfiguration.model_provider
    $configuration.model_cloud_domains = @($modelConfiguration.model_cloud_domains)
    $configuration.model_budget_max_calls = $modelConfiguration.model_budget_max_calls
    $configuration.model_budget_total_tokens = $modelConfiguration.model_budget_total_tokens
    $configuration.model_budget_reserve_tokens = $modelConfiguration.model_budget_reserve_tokens
    $configuration.model_vision_model = $modelConfiguration.model_vision_model
    $configuration.model_reasoning_model = $modelConfiguration.model_reasoning_model
    $configuration.model_fallback_model = $modelConfiguration.model_fallback_model
}
if ($EnableHarness) {
    $configuration.enable_harness = $true
    $configuration.harness_model_origin = $HarnessModelOrigin
    $configuration.harness_model_id = $HarnessModelId
    $configuration.harness_local_only_confirmed = ($HarnessModelProvider -eq 'local')
    $configuration.harness_model_provider = $HarnessModelProvider
    if ($HarnessModelProvider -eq 'siliconflow') { $configuration.harness_cloud_confirmed = $true }
    $configuration.harness_manifest_sha256 = $harnessManifestHash
}
if ($null -ne $knowledgeConfiguration) {
    $configuration.knowledge_enabled = $true
    $configuration.knowledge_origin = $knowledgeConfiguration.knowledge_origin
    $configuration.knowledge_source_root = $knowledgeConfiguration.knowledge_source_root
}
Write-NewUtf8 (Join-Path $root 'install.json') ($configuration | ConvertTo-Json)
$python = Join-Path $root 'release\finance\python\python.exe'
$hostScript = Join-Path $root 'release\projects\PRJ-202609-002\integration\deploy\host.py'
$action = New-ScheduledTaskAction -Execute $python -Argument ('-I -B "' + $hostScript + '" --root "' + $root + '"') -WorkingDirectory (Join-Path $root 'state')
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $action -Principal $principal -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings -Description ($configuration.mode + ': ' + $root) | Out-Null
if ($Production) {
    $backupScript = Join-Path $root 'release\projects\PRJ-202609-002\integration\deploy\Backup-Cycle.ps1'
    $backupAction = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -Argument ('-NoLogo -NoProfile -ExecutionPolicy Bypass -File "' + $backupScript + '" -Root "' + $root + '"') -WorkingDirectory (Join-Path $root 'state')
    $backupPrincipal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
    $backupSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName ($taskName + '-Backup') -TaskPath '\' -Action $backupAction -Principal $backupPrincipal -Trigger (New-ScheduledTaskTrigger -Daily -At '03:00') -Settings $backupSettings -Description ('Local cold backup, preserve all snapshots: ' + $root) | Out-Null
}
# Firewall is created only after files, ACLs and task binding are established.
New-NetFirewallRule -Name $taskName -DisplayName $taskName -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $Address -LocalPort $PortalPort,$FinancePort -RemoteAddress LocalSubnet -Profile Private -Program (Join-Path $root 'release\gateway\caddy.exe') | Out-Null
Start-ScheduledTask -TaskName $taskName -TaskPath '\'
Write-Host "Installation created. Run .\Check-Lan.ps1 -Root '$root' after about one minute."
Write-Host 'This message is NOT a successful host/browser acceptance result. Preserve failed logs; do not overwrite the directory.'
