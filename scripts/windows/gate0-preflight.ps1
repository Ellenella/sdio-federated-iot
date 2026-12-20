<#
.SYNOPSIS
  READ-ONLY Gate 0 preflight for a Windows edge PC (spec §13 Gate 0).

.DESCRIPTION
  Reports this PC's hotspot address, WSL Hyper-V firewall state (effective),
  port-only Defender allow rules that also reach WSL (AllowHostPolicyMerge),
  listeners and loopback reachability on the project ports, Mosquitto and
  W32Time service state, and the project venv's Python version.

  Changes nothing: no firewall, service, network or file changes. One TCP
  connect probe per port to 127.0.0.1 only. Run in Windows PowerShell 5.1
  (no elevation needed for these reads). Output is safe to paste into a
  handoff: no credentials are read.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\gate0-preflight.ps1
#>
[CmdletBinding()]
param(
  [int[]]$Ports = @(1883, 1884, 8443, 8883),
  [string]$WslVmCreatorId = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
)
$ErrorActionPreference = 'Continue'

function Write-Section([string]$Title) { "`n=== $Title ===" }

Write-Section 'Host'
"Computer: $env:COMPUTERNAME   Time (UTC): $((Get-Date).ToUniversalTime().ToString('o'))"

Write-Section 'Addresses (adapters with a default gateway)'
Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | ForEach-Object {
  $profile = Get-NetConnectionProfile -InterfaceIndex $_.InterfaceIndex -ErrorAction SilentlyContinue
  [pscustomobject]@{
    Interface = $_.InterfaceAlias
    IPv4      = ($_.IPv4Address.IPAddress -join ',')
    Prefix    = ($_.IPv4Address.PrefixLength -join ',')
    Gateway   = $_.IPv4DefaultGateway.NextHop
    Network   = $profile.Name
    Category  = $profile.NetworkCategory
  }
} | Format-List | Out-String -Width 200

Write-Section 'WSL Hyper-V firewall (effective, ActiveStore)'
try {
  Get-NetFirewallHyperVVMSetting -PolicyStore ActiveStore -Name $WslVmCreatorId -ErrorAction Stop |
    Select-Object Enabled, DefaultInboundAction, DefaultOutboundAction, LoopbackEnabled, AllowHostPolicyMerge |
    Format-List | Out-String
} catch { "unavailable: $($_.Exception.Message)" }
try {
  Get-NetFirewallHyperVRule -VMCreatorId $WslVmCreatorId -ErrorAction Stop |
    Select-Object Name, Direction, Action, Enabled, Protocol, LocalPorts, RemoteAddresses |
    Format-Table -AutoSize | Out-String -Width 220
} catch { "unavailable: $($_.Exception.Message)" }

Write-Section 'Defender inbound ALLOW rules that are port-scoped (not program-scoped), enabled'
Get-NetFirewallRule -Direction Inbound -Action Allow -Enabled True -ErrorAction SilentlyContinue | ForEach-Object {
  $pf = $_ | Get-NetFirewallPortFilter
  $app = ($_ | Get-NetFirewallApplicationFilter).Program
  if ($pf.Protocol -eq 'TCP' -and "$($pf.LocalPort)" -ne 'Any' -and ($app -eq 'Any' -or -not $app)) {
    $af = $_ | Get-NetFirewallAddressFilter
    [pscustomobject]@{ Rule = $_.DisplayName; Profile = $_.Profile; LocalPort = ($pf.LocalPort -join ','); Remote = ($af.RemoteAddress -join ',') }
  }
} | Format-Table -AutoSize | Out-String -Width 220

Write-Section "Listeners on $($Ports -join ',') (Windows processes)"
$listen = Get-NetTCPConnection -State Listen -LocalPort $Ports -ErrorAction SilentlyContinue
if ($listen) {
  $listen | ForEach-Object {
    $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue
    [pscustomobject]@{ Address = $_.LocalAddress; Port = $_.LocalPort; PID = $_.OwningProcess; Process = $p.ProcessName }
  } | Format-Table -AutoSize | Out-String
} else { 'none' }

Write-Section 'Loopback connect probe (mirrored WSL listeners show up here too)'
foreach ($port in $Ports) {
  $client = New-Object System.Net.Sockets.TcpClient
  try { $ok = $client.ConnectAsync('127.0.0.1', $port).Wait(1000) -and $client.Connected } catch { $ok = $false } finally { $client.Dispose() }
  "127.0.0.1:$port accepts=$ok"
}

Write-Section 'Services'
foreach ($name in @('mosquitto', 'w32time')) {
  $svc = Get-Service -Name $name -ErrorAction SilentlyContinue
  if ($svc) { "$($svc.Name): $($svc.Status) ($($svc.StartType))" } else { "${name}: not installed" }
}

Write-Section 'Project venv'
$py = Join-Path $PSScriptRoot '..\..\.venv\Scripts\python.exe'
if (Test-Path $py) { & $py --version } else { 'no .venv found' }

"`nRead-only preflight complete. Remote checks (B->A 8883, A/B->WSL 8443, ACL by delivery) need the other PC."
