#!/usr/bin/env bash
# R09 evidence run (integrated, local K3s; NOT LAN evidence). Writes sanitized files to
# docs/report/evidence/r09/<run-id>/ . Steps:
#   0 pins        source commit, patch sha256, binary sha256, image digests
#   1 baseline    Device conditions + external ID; IoTronic board status (online)
#   2 restart     provider pod restarted -> same external ID, exactly one board with that name
#   3 ready!=live Lightning Rod stopped -> IoTronic says offline while the Device stays Ready; restored
#   4 update      disposable Device: code changed and reverted, observed in IoTronic
#   5 delete      disposable Device deleted (deletionPolicy Delete) -> board gone (404), Device gone
# The primary board sdio-r09-board-1 is kept for R10.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="${1:-$(date -u +%Y%m%dT%H%M%SZ)}"
OUT="$ROOT/docs/report/evidence/r09/$RUN"; mkdir -p "$OUT"
API="$ROOT/scripts/s4t_api.sh"
DEV=sdio-r09-board-1; TMP_DEV=sdio-r09-disposable
D="devices.iot.s4t.crossplane.io"
PNS=sdio-s4t-provider
log() { printf '%s %s\n' "$(date -u +%H:%M:%S.%3N)" "$*" | tee -a "$OUT/timeline.log"; }
now() { date +%s.%N; }
redact() { sed -E 's/SDIO-R09-[0-9A-F]+/<redacted>/g; s/"code": "[^"]*"/"code": "<redacted>"/g'; }
dev_summary() {  # name -> JSON {uuid, ready, synced, generation}
  kubectl get "$D" "$1" -o json | python3 -c '
import json,sys; d=json.load(sys.stdin); c={x["type"]:x["status"] for x in d.get("status",{}).get("conditions",[])}
print(json.dumps({"name":d["metadata"]["name"],"uid":d["metadata"]["uid"],"generation":d["metadata"]["generation"],
 "uuid":d["spec"]["forProvider"].get("uuid"),"external_name":d["metadata"].get("annotations",{}).get("crossplane.io/external-name"),
 "Ready":c.get("Ready"),"Synced":c.get("Synced")}))'
}
board_field() { "$API" "boards/$1" | python3 -c "import json,sys; print(json.load(sys.stdin).get('$2'))" 2>/dev/null || echo "ERR"; }
count_boards_named() { "$API" boards | python3 -c "import json,sys; print(sum(1 for b in json.load(sys.stdin)['boards'] if b['name']=='$1'))"; }
wait_until() {  # timeout_s description command...  -> prints elapsed seconds
  local t="$1" desc="$2"; shift 2; local s; s=$(now)
  until "$@" >/dev/null 2>&1; do
    (( $(python3 -c "print(int($(now)-$s))") < t )) || { log "TIMEOUT: $desc"; return 1; }; sleep 2
  done
  python3 -c "print(round($(now)-$s,1))"
}
is_status() { [[ "$(board_field "$1" status)" == "$2" ]]; }
not_online() { ! is_status "$1" online; }
is_ready()  { [[ "$(kubectl get "$D" "$1" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')" == True ]]; }
not_found() { ! kubectl get "$D" "$1" >/dev/null 2>&1; }
board_gone() { [[ "$("$API" "boards/$1" 2>/dev/null || true)" == "HTTP 404" ]]; }

log "run $RUN start (profile: integrated, local K3s only)"

# 0 pins
SRC="$HOME/src/s4t/MDSLab_S4T_auto_deploy_4Kubernetes"; BIN="$HOME/.local/lib/sdio-s4t/provider-s4t"
{
  echo "source_commit: $(git -C "$SRC" rev-parse HEAD)"
  echo "source_clean: $([[ -z "$(git -C "$SRC" status --porcelain)" ]] && echo yes || echo NO)"
  for p in "$ROOT"/kubernetes/s4t/provider/*.patch; do echo "patch: $(basename "$p") sha256=$(sha256sum "$p" | cut -d' ' -f1)"; done
  echo "binary_sha256: $(sha256sum "$BIN" | cut -d' ' -f1)"
  echo "deployed_binary_annotation: $(kubectl get deploy provider-s4t -n $PNS -o jsonpath='{.metadata.annotations.sdio\.local/binary-sha256}')"
  echo "go: $("$HOME/.local/go/bin/go" version)"
  echo "images (running):"
  kubectl get pods -n default -l app.kubernetes.io/part-of=sdio-s4t -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}  {.name} {.imageID}{"\n"}{end}{end}' | sort -u
  kubectl get pods -n $PNS -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}  {.name} {.imageID}{"\n"}{end}{end}'
} > "$OUT/0-pins.txt"
log "0 pins recorded"

# 1 baseline
dev_summary "$DEV" > "$OUT/1-device.json"
UUID=$(python3 -c "import json;print(json.load(open('$OUT/1-device.json'))['uuid'])")
"$API" "boards/$UUID" > "$OUT/1-board-admin.json"
"$API" "boards/$UUID" sdio-reader > "$OUT/1-board-reader.json"
"$API" boards sdio-reader > "$OUT/1-boards-list-reader.json"
log "1 baseline: device=$(cat "$OUT/1-device.json") board_status=$(board_field "$UUID" status)"

# 2 provider restart -> no duplicate
BEFORE=$(count_boards_named "$DEV")
kubectl rollout restart deploy/provider-s4t -n $PNS >/dev/null
kubectl rollout status deploy/provider-s4t -n $PNS --timeout=180s >/dev/null
log "2 provider restarted; waiting 75 s (2.5 x poll interval 30 s)"; sleep 75
dev_summary "$DEV" > "$OUT/2-device-after-restart.json"
AFTER=$(count_boards_named "$DEV")
UUID2=$(python3 -c "import json;print(json.load(open('$OUT/2-device-after-restart.json'))['uuid'])")
log "2 restart: boards_named_before=$BEFORE after=$AFTER uuid_before=$UUID uuid_after=$UUID2 $([[ $AFTER == 1 && $UUID == "$UUID2" ]] && echo PASS || echo FAIL)"

# 3 Ready != online
kubectl scale deploy/lightning-rod-r09 -n default --replicas=0 >/dev/null; T0=$(now)
log "3 Lightning Rod scaled to 0"
E=$(wait_until 300 "board leaves online" not_online "$UUID") || E=timeout
ST=$(board_field "$UUID" status); dev_summary "$DEV" > "$OUT/3-device-while-offline.json"
log "3 board status=$ST after ${E}s; device=$(cat "$OUT/3-device-while-offline.json")"
sleep 40; dev_summary "$DEV" > "$OUT/3-device-offline-plus40s.json"
log "3 +40 s (> 1 poll): device=$(cat "$OUT/3-device-offline-plus40s.json") board=$(board_field "$UUID" status)"
kubectl scale deploy/lightning-rod-r09 -n default --replicas=1 >/dev/null
E=$(wait_until 300 "board back online" is_status "$UUID" online) || E=timeout
log "3 Lightning Rod restored; board online again after ${E}s"

# 4 update (disposable Device, no Lightning Rod)
C1="SDIO-R09-$(python3 -c 'import secrets;print(secrets.token_hex(8).upper())')"
C2="SDIO-R09-$(python3 -c 'import secrets;print(secrets.token_hex(8).upper())')"
kubectl apply -f - >/dev/null <<EOF
apiVersion: iot.s4t.crossplane.io/v1alpha1
kind: Device
metadata:
  name: $TMP_DEV
  labels: {app.kubernetes.io/part-of: sdio-s4t, sdio.local/purpose: r09-disposable}
spec:
  deletionPolicy: Delete
  forProvider: {name: $TMP_DEV, code: "$C1", type: virtual, location: [{latitude: "0", longitude: "0", altitude: "0"}]}
EOF
E=$(wait_until 180 "disposable Ready" is_ready "$TMP_DEV") || E=timeout
TUUID=$(kubectl get "$D" "$TMP_DEV" -o jsonpath='{.spec.forProvider.uuid}')
log "4 disposable Device Ready after ${E}s uuid=$TUUID board_status=$(board_field "$TUUID" status)"
code_is() { kubectl exec -i -n default deploy/iotronic-db -- sh -c 'mysql -N -uroot -p"$MARIADB_ROOT_PASSWORD" iotronic -e "select code from boards where uuid=\"'"$1"'\""' 2>/dev/null | grep -qx "$2"; }
kubectl patch "$D" "$TMP_DEV" --type=merge -p "{\"spec\":{\"forProvider\":{\"code\":\"$C2\"}}}" >/dev/null
E=$(wait_until 180 "code change visible in IoTronic" code_is "$TUUID" "$C2") || E=timeout
log "4 code changed (C1->C2) visible in IoTronic after ${E}s"
kubectl patch "$D" "$TMP_DEV" --type=merge -p "{\"spec\":{\"forProvider\":{\"code\":\"$C1\"}}}" >/dev/null
E=$(wait_until 180 "code revert visible in IoTronic" code_is "$TUUID" "$C1") || E=timeout
log "4 code reverted (C2->C1) visible in IoTronic after ${E}s; uuid unchanged=$([[ $(kubectl get "$D" "$TMP_DEV" -o jsonpath='{.spec.forProvider.uuid}') == "$TUUID" ]] && echo yes || echo NO)"

# 5 delete
kubectl delete "$D" "$TMP_DEV" --wait=false >/dev/null
E=$(wait_until 180 "Device gone" not_found "$TMP_DEV") || E=timeout
E2=$(wait_until 60 "board 404" board_gone "$TUUID") || E2=timeout
log "5 disposable Device deleted after ${E}s; IoTronic board 404 after +${E2}s; primary board still: $(board_field "$UUID" status), count=$(count_boards_named "$DEV")"

# Sanitize everything written (codes), then summarize.
for f in "$OUT"/*; do redact < "$f" > "$f.tmp" && mv "$f.tmp" "$f"; done
log "run $RUN done"
