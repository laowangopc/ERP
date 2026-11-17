#requires -Version 7.0
param([string]$DataRoot='D:\CodexRuntime\function-agents-integration\user-test-01')
$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'projects\PRJ-202609-002\integration\scripts\Stop-Test.ps1') -DataRoot $DataRoot
