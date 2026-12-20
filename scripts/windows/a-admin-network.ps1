# Windows A network setup for the SDIO lab. RUN IN AN ELEVATED POWERSHELL ON PC A.
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\a-admin-network.ps1 -BAddress 10.174.114.56
# Rollback:
#   ... a-admin-network.ps1 -Rollback
# Records the previous Hyper-V default inbound action in .local\a-admin-rollback.json.
param(
    [string]$BAddress = "10.174.114.56",
    [switch]$Rollback
)
$ErrorActionPreference = "Stop"
$wsl = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$marker = "# sdio-lab"
$state = Join-Path $PSScriptRoot "..\..\.local\a-admin-rollback.json"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this in an elevated (Administrator) PowerShell."
}

if ($Rollback) {
    Remove-NetFirewallHyperVRule -Name 'SDIO-WSS-8443' -ErrorAction SilentlyContinue
    if (Test-Path $state) {
        $old = Get-Content $state | ConvertFrom-Json
        Set-NetFirewallHyperVVMSetting -Name $wsl -DefaultInboundAction $old.DefaultInboundAction
    }
    (Get-Content $hosts) | Where-Object { $_ -notmatch [regex]::Escape($marker) } | Set-Content $hosts -Encoding ascii
    "Rolled back: Hyper-V rule removed, default inbound restored, sdio hosts lines removed."
    return
}

# 1. Record current Hyper-V setting for rollback (only the first time).
$current = Get-NetFirewallHyperVVMSetting -Name $wsl
if (-not (Test-Path $state)) {
    New-Item -ItemType Directory -Force (Split-Path $state) | Out-Null
    @{ DefaultInboundAction = "$($current.DefaultInboundAction)" } | ConvertTo-Json | Set-Content $state -Encoding utf8
}
"Before: Hyper-V DefaultInboundAction = $($current.DefaultInboundAction)"

# 2. hosts: management name resolves to loopback on A (mirrored WSL shares it).
if (-not (Select-String -Path $hosts -Pattern "sdio-mgmt\.lab" -Quiet)) {
    Add-Content -Path $hosts -Value "127.0.0.1  sdio-mgmt.lab  $marker" -Encoding ascii
}

# 3. Hyper-V firewall: WSS 8443 from B only, everything else inbound to WSL blocked.
if (-not (Get-NetFirewallHyperVRule -Name 'SDIO-WSS-8443' -ErrorAction SilentlyContinue)) {
    New-NetFirewallHyperVRule -Name 'SDIO-WSS-8443' -DisplayName 'SDIO WSS 8443 from Windows B' `
        -Direction Inbound -VMCreatorId $wsl -Protocol TCP -LocalPorts 8443 -RemoteAddresses $BAddress -Action Allow | Out-Null
}
Set-NetFirewallHyperVVMSetting -Name $wsl -DefaultInboundAction Block

# 4. Report.
Get-NetFirewallHyperVVMSetting -Name $wsl | Format-List Name, DefaultInboundAction
Get-NetFirewallHyperVRule -Name 'SDIO-WSS-8443' | Format-List DisplayName, Action, LocalPorts, RemoteAddresses
Select-String -Path $hosts -Pattern "sdio-mgmt\.lab"
"Done. Defender rule for Broker A 8883 is separate (SDIO MQTT TLS 8883 from B)."
