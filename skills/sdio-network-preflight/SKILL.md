---
name: sdio-network-preflight
description: Diagnose and verify the external hotspot/router LAN, direct Windows B-to-A MQTT TLS, and both Windows clients reaching Ubuntu WSL2 WSS before SDIO integration or networking changes.
---

# SDI/O network preflight

## Read first

Read [shared rules](../../../AGENTS.md), [endpoint/security/runbook contracts](../../../docs/implementation-specification.md) §§3, 11, 13, and the relevant [A](../../../docs/implementation-windows-a.md), [B](../../../docs/implementation-windows-b.md), or [Ubuntu](../../../docs/implementation-ubuntu-management.md) plan.

## Workflow

1. Confirm which environment this session can actually access. Inventory external phone/router model, adapters, addresses/subnets, Windows/WSL versions and WSL networking mode using read-only inspection. Do not run Windows administrative commands from Ubuntu as though it were native Windows, or treat localhost as a remote host.
2. Record client/AP isolation, hotspot auto-off/power saving, DHCP behavior and host sleep. Same SSID or successful ping does not prove TCP reachability. Prefer supported reservations; otherwise document address discovery/config refresh. Do not assume example .lab names resolve.
3. Coordinate a scoped temporary listener on A and test from B; then test actual authenticated peer MQTT/TLS B -> native A. Check listener binding, Windows network profile/firewall, source scope, server trust and hostname/IP SAN. Keep local MQTT loopback-only and authenticated. B needs no peer ingress listener for B -> A.
4. Verify BOTH A and B can reach project Ubuntu WSS. Distinguish Windows host addresses, WSL addresses, container/service addresses and client-local loopback. Check mirrored networking support and Windows/Hyper-V firewall, or the agreed NAT forwarding path. K3s NodePort inside WSL is not automatically exposed through Windows NAT. Re-test deployed exposure separately from host-mode smoke tests.
5. Inspect current listeners and existing S4T/internal Crossbar ports for conflicts before proposing exposure. Keep project/S4T realms and identities separate. Do not expose Kubernetes API, databases or internal management ports merely because an upstream guide lists them.
6. Verify clocks/skew for source freshness and one-way latency claims. Use host-local monotonic measurements when cross-host time accuracy is unverified. Do not silently relax freshness checks.
7. Report findings before changes. Ask before new listeners, firewall/port-forward edits, networking-mode changes, installations or disruptions outside authorization. Provide exact scope, verification and rollback/temporary-rule cleanup. Never disable the firewall/TLS checks globally, use default permanent credentials or add a central relay to mask isolation.

## Output

Return a table: origin environment, target/address/port, protocol, check, observed result, evidence time and blocker. Redact network details if exported beyond the lab. Mark checks requiring another device as **not run** and hand them to its owner; never infer a multi-host pass from this session alone.
