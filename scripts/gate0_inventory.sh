#!/usr/bin/env bash
# Gate 0 read-only inventory for Ubuntu WSL2 on Windows A.
# Reads only. Prints no secrets (kubeconfig: path/permissions/server URL only).
# Does not call Windows executables. Safe to re-run after network changes.
set -u
section() { printf '\n== %s\n' "$1"; }
section "time (UTC)"; date -u +%Y-%m-%dT%H:%M:%SZ
section "kernel / distro"; uname -r; grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release
section "WSL"; if command -v wslinfo >/dev/null; then echo "wsl $(wslinfo --version 2>/dev/null)"; echo "networking: $(wslinfo --networking-mode 2>/dev/null)"; else echo "wslinfo: not found"; fi
grep -A2 '^\[boot\]' /etc/wsl.conf 2>/dev/null || echo "no /etc/wsl.conf [boot]"
section "systemd"; echo "pid1=$(ps -p 1 -o comm=) state=$(systemctl is-system-running 2>/dev/null)"
section "clock"; timedatectl show -p NTPSynchronized -p NTP 2>/dev/null
section "addresses"; ip -br address; section "routes"; ip route
section "TCP listeners (all)"; ss -ltn
section "TCP listeners NOT on loopback (exposure candidates under mirrored mode)"
ss -ltnH | awk '{print $4}' | grep -vE '^(127\.|\[::1\]|\[::ffff:127\.|10\.255\.255\.254)' || echo "(none)"
section "project port candidates"; for p in 8443 30443 1883 8080; do printf '%-6s ' "$p"; ss -ltnH "sport = :$p" | grep -q . && echo "IN USE" || echo "free"; done
section "local services of note"; for s in mosquitto k3s ssh; do printf '%-10s active=%s enabled=%s\n' "$s" "$(systemctl is-active $s 2>/dev/null)" "$(systemctl is-enabled $s 2>/dev/null)"; done
section "tools"; for t in k3s kubectl crossbar python3 uv openssl; do printf '%-9s %s\n' "$t" "$(command -v $t || echo -)"; done
section "kubeconfig (no contents)"; for f in "${KUBECONFIG:-$HOME/.kube/config}" /etc/rancher/k3s/k3s.yaml; do [ -e "$f" ] && stat -c '%A %U:%G %n' "$f"; done
grep -E '^\s*server:' "${KUBECONFIG:-$HOME/.kube/config}" 2>/dev/null
if command -v kubectl >/dev/null; then
  section "K3s nodes"; kubectl get nodes -o wide --request-timeout=5s 2>&1
  section "K3s pods"; kubectl get pods -A --request-timeout=5s 2>&1
  section "K3s services with LAN exposure (LoadBalancer/NodePort)"; kubectl get svc -A --request-timeout=5s 2>&1 | awk 'NR==1||/LoadBalancer|NodePort/'
  section "Crossplane / Stack4Things / IOFlow CRDs"; kubectl get crds --no-headers --request-timeout=5s 2>&1 | awk '{print $1}' | grep -Ei 'crossplane|stack4things|iotronic|s4t|board|ioflow' || echo "(none)"
fi
