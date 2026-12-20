#!/usr/bin/env bash
# Read-only cold-boot check for the SDIO management plane (boot-race fix, 2026-12-20).
# Run in Ubuntu right after `wsl --shutdown` (Windows PowerShell) and reopening the Ubuntu terminal.
# Do NOT start or restart any unit before running it: the point is to see what came up by itself.
#
#   docs/report/evidence/recovery/coldboot_check.sh            # waits up to 240 s for the stack
#
# Writes docs/report/evidence/recovery/<UTC time>-coldboot/{summary.txt,journal.log,coordinator.log,reconciler.log}
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
OUT="$ROOT/docs/report/evidence/recovery/$(date -u +%Y%m%dT%H%MZ)-coldboot"
mkdir -p "$OUT"
UNITS="sdio-crossbar sdio-coordinator sdio-reconciler"
# Lines of a log since boot. Timestamped lines (either "YYYY-MM-DD HH:MM:SS" or "...THH:MM:SS")
# open or close the window; untimestamped lines (tracebacks) follow the last timestamped one.
since_boot() {
  awk -v b="$BOOT" '/^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}/ {
      t = substr($0, 1, 19); sub("T", " ", t); on = (t >= b) } on' "$1"
}
BOOT="$(uptime -s)"
{
  echo "cold-boot check, evidence level: integrated, single host (Ubuntu WSL2 + K3s); no agents"
  echo "boot (uptime -s): $BOOT   check started: $(date '+%F %T')"
  echo "manual unit starts before this check: none (operator statement required)"
} > "$OUT/summary.txt"

ok=""
for _ in $(seq 1 240); do
  s="$(systemctl --user is-active $UNITS | tr '\n' ' ')"
  if [[ "$s" == "active active active " ]] && grep -q "coordinator ready" <(since_boot ~/.local/state/sdio/logs/coordinator.log); then
    ok=yes; break
  fi
  sleep 1
done

journalctl --user -b --no-pager -u sdio-crossbar -u sdio-coordinator -u sdio-reconciler | grep -v -i ticket > "$OUT/journal.log"
since_boot ~/.local/state/sdio/logs/coordinator.log | grep -E 'sdio\.|FailClosed' | grep -v -i ticket > "$OUT/coordinator.log"
since_boot ~/.local/state/sdio/logs/reconciler.log | grep -E 'sdio\.reconciler' | head -40 > "$OUT/reconciler.log"
{
  echo "stack up by itself: ${ok:-NO (timeout 240 s)}   at: $(date '+%F %T')"
  echo "units: $(systemctl --user is-active $UNITS | tr '\n' ' ')"
  for u in $UNITS; do echo "$u NRestarts=$(systemctl --user show $u -p NRestarts --value)"; done
  echo "Dependency failed lines: $(grep -c 'Dependency failed' "$OUT/journal.log")"
  echo "crossbar failed starts: $(grep -c 'Failed to start SDIO Crossbar' "$OUT/journal.log")"
  echo "coordinator fail-closed starts: $(grep -c '^federation.errors.FailClosedError' "$OUT/coordinator.log")"
  echo "first 'coordinator ready': $(grep -m1 'coordinator ready' "$OUT/coordinator.log" | cut -c1-23)"
  echo "first 'reconciler joined': $(grep -m1 'reconciler joined' "$OUT/reconciler.log" | cut -c1-23)"
  echo "IOFlow: $(kubectl -n sdio get ioflow b-sensor-to-a-remote-1 -o jsonpath='{.status.phase} r{.status.routeRevision} {.status.reason}' 2>&1)"
  echo "board: $(cd "$ROOT" && env -u PYTHONPATH .venv/bin/python scripts/sdio_operator.py status intersection-b sensor-b 2>&1 | grep -E '"(eligible|operational_state|provisioning_state)"' | tr -d ' \n')"
} >> "$OUT/summary.txt"
(cd "$OUT" && sha256sum * > SHA256SUMS && chmod a-w *)
cat "$OUT/summary.txt"
echo "written: $OUT"
