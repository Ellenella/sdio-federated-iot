# Gate 0 — Ubuntu WSL2 read-only inventory

- Evidence time: 2026-12-17 ~16:15 UTC. Re-run: `bash scripts/gate0_inventory.sh`
- Environment: Ubuntu WSL2 **on Windows A** (not a third PC). Read-only commands only, with no Windows executables, sudo, installs or writes.
- Redact this file before sharing outside the lab.

## Platform

| Item | Observed |
|---|---|
| Kernel | 6.18.58.1-microsoft-standard-WSL2 |
| Distro | Ubuntu 22.04.5 LTS |
| WSL | 3.0.5.0 (`wslinfo`) |
| Networking mode | **mirrored** (`wslinfo --networking-mode`) |
| systemd | PID 1 = systemd, state `running` (`/etc/wsl.conf [boot] systemd=true`) |
| Clock | NTP active, synchronized: yes (TZ Europe/Berlin) |
| Python | system 3.10.12 (pytest 6.2.5 system-wide); uv-managed 3.12.16 available |
| Resources | 8 vCPU, 7.6 GiB RAM, ~938 GiB free |
| Tools | k3s/kubectl v1.37.3+k3s1, openssl, uv, mosquitto. **crossbar: not installed. autobahn: not installed.** |
| sudo | Password required (not used) |

## Network

| Interface | Address | Note |
|---|---|---|
| eth1 (mirrored Windows A NIC) | **10.174.114.82/24**, gw 10.174.114.98 | **≠ 10.99.201.82 from the brief.** That address isn't assigned now. The LAN or DHCP lease has changed. B's 10.99.201.56 is presumably stale too. |
| lo | 127.0.0.1, 10.255.255.254 (WSL DNS proxy) | Mirrored mode **shares loopback with Windows A**. |
| cni0 / flannel.1 | 10.42.0.0/24 | K3s pod network (internal) |

## Listeners and exposure

Under mirrored networking, anything listening on a non-loopback address is a LAN exposure candidate. Actual reachability from B also depends on Windows A's Hyper-V firewall, which can't be observed from WSL.

| Port | Bind | Owner | Assessment |
|---|---|---|---|
| 6443 | `*` | K3s API server | **LAN-exposed candidate.** Answers 401 on 10.174.114.82 (authenticated, but reachable). Must not be on the LAN. |
| 10250 | `*` | kubelet | **LAN-exposed candidate.** |
| 80, 443 | host IP via ServiceLB (iptables, not in `ss`) | K3s Traefik LoadBalancer (EXTERNAL-IP 10.174.114.82) | **LAN-exposed candidate.** Returns 404 on 10.174.114.82. Not needed by the project. |
| 22 | 0.0.0.0, `::` | sshd | Unrelated to the project. LAN-exposed candidate. |
| 1883 | 127.0.0.1, ::1 | **WSL mosquitto (enabled at boot, default config)** | **Conflict risk with native Mosquitto A** on Windows A: mirrored mode shares loopback ports, so a Windows A client dialling `localhost:1883` may reach the WSL broker. |
| 27017, 7474, 7687 | loopback | MongoDB / Neo4j | Unrelated. Loopback is still reachable from Windows A under mirrored mode. |
| 6444, 10248–10259, 10010 | loopback | K3s internals | Internal |
| **8080** | — | **not listening** | The temporary listener from the earlier reachability test is gone. `traefik` only *mentions* `:8080`, inside its pod network namespace. |
| **8443** | — | free on host | Traefik's internal `websecure` 8443 is inside the pod namespace, so there's no host conflict. |
| **30443** | — | free (existing NodePorts: 31071, 32460) | |
| 1884 | — | free in WSL | The Windows A native listener test is not done. |

## Kubernetes

- Node `ellen`: Ready, control-plane, INTERNAL-IP 10.174.114.82. If the DHCP address changes, K3s node networking may need attention.
- Pods: coredns, local-path-provisioner, metrics-server, traefik, svclb-traefik are Running. The helm-install jobs are Completed.
- kubeconfig: `~/.kube/config` is `-rw------- ellen:ellen`, server `https://127.0.0.1:6443`. `/etc/rancher/k3s/k3s.yaml` is `-rw------- root:root`. Contents weren't printed.
- K3s runs with default server flags. There's no `/etc/rancher/k3s/config.yaml`, so the API and kubelet bind to all interfaces.
- CRDs: Traefik, Gateway API and k3s/helm only. **No Crossplane, no Stack4Things/IoTronic, no IOFlow CRD.**

## Consequences

1. **Provider gate (R09/R10): blocked.** No provider is installed, so there's nothing to verify. Nothing in this slice can be R09/R10 evidence.
2. **Crossbar validation: blocked.** Crossbar isn't installed. Only static validation against `contracts.py` was done.
3. **Addresses must be re-confirmed** by the Windows A and B owners before any LAN test. The certificate plan avoids IP SANs for this reason.
4. **Before any LAN listener is opened**, K3s 6443/10250, Traefik 80/443 and sshd are LAN-exposure candidates. Windows A needs to report the Hyper-V firewall state (see the exposure plan).
5. The WSL mosquitto on 1883 should be disabled before Windows A's native Mosquitto tests (needs approval).
6. Missing inputs: `AGENTS.md` and `docs/implementation-*.md`, `docs/detailed-software-design.md` and `docs/skills-guide.md` aren't in this repository or its parent. This slice follows the repo skills (`skills/sdio-*`), which restate the key spec rules. It hasn't been checked against the specification text.
