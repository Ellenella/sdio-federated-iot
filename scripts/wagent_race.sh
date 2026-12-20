#!/usr/bin/env bash
# Reproduce/measure the IoTronic wagent replacement race (local K3s only).
#   scripts/wagent_race.sh <label> [repetitions]
# Each repetition: `kubectl delete pod` on the wagent (the ReplicaSet starts the
# replacement immediately, i.e. concurrently with the terminating pod), then records:
#   - how long the old pod took to terminate and its exit code (137 = SIGKILL after grace)
#   - procedure_already_exists errors in the NEW pod's log
#   - whether a board can still (re)register: Lightning Rod restarted -> board online?
# Output: docs/report/evidence/r10/wagent-race/<label>.log
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="${1:?label}"; N="${2:-3}"
OUT="$ROOT/docs/report/evidence/r10/wagent-race"; mkdir -p "$OUT"; F="$OUT/$LABEL.log"
API="$ROOT/scripts/s4t_api.sh"
UUID=$(kubectl get devices.iot.s4t.crossplane.io sdio-r09-board-1 -o jsonpath='{.spec.forProvider.uuid}')
say() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" | tee -a "$F"; }
board_status() { "$API" "boards/$UUID" | python3 -c 'import json,sys;print(json.load(sys.stdin)["status"])' 2>/dev/null || echo ERR; }

say "label=$LABEL repetitions=$N grace=$(kubectl get deploy iotronic-wagent -n default -o jsonpath='{.spec.template.spec.terminationGracePeriodSeconds}')s"
for i in $(seq 1 "$N"); do
  kubectl rollout status deploy/iotronic-wagent -n default --timeout=300s >/dev/null
  OLD=$(kubectl get pod -n default -l app=iotronic-wagent -o jsonpath='{.items[0].metadata.name}')
  T0=$(date +%s.%N)
  kubectl delete pod -n default "$OLD" --wait=false >/dev/null
  # Old pod: time until gone (kubectl wait returns when deleted).
  kubectl wait --for=delete pod/"$OLD" -n default --timeout=120s >/dev/null 2>&1 || true
  T1=$(date +%s.%N)
  EXIT=$(kubectl get events -n default --field-selector involvedObject.name="$OLD" -o jsonpath='{range .items[*]}{.reason}{" "}{end}' 2>/dev/null)
  kubectl rollout status deploy/iotronic-wagent -n default --timeout=300s >/dev/null
  NEW=$(kubectl get pod -n default -l app=iotronic-wagent -o jsonpath='{.items[0].metadata.name}')
  sleep 15
  DUP=$(kubectl exec -n default "$NEW" -- grep -c "procedure_already_exists" /var/log/iotronic/iotronic-wagent.log 2>/dev/null || true)
  # Functional check: restart Lightning Rod; can the board register and come online?
  kubectl rollout restart deploy/lightning-rod-r09 -n default >/dev/null
  kubectl rollout status deploy/lightning-rod-r09 -n default --timeout=300s >/dev/null
  ONLINE=no; for _ in $(seq 1 30); do [[ "$(board_status)" == online ]] && { ONLINE=yes; break; }; sleep 3; done
  say "rep=$i old_pod_terminate_s=$(python3 -c "print(round($T1-$T0,1))") events=[${EXIT}] new_pod_already_exists=${DUP:-0} board_online_after_LR_restart=$ONLINE"
done
