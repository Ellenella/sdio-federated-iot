#!/usr/bin/env bash
# Deploy / inspect the Stack4Things backend + pinned provider for SDIO R09/R10.
#
#   scripts/s4t_deploy.sh secrets     generate secrets once into ~/.config/sdio/s4t (0600) + K8s Secrets
#   scripts/s4t_deploy.sh backend     DB, RabbitMQ, Keystone (+catalog job), IoTronic crossbar/conductor/wagent
#   scripts/s4t_deploy.sh build       provider binary from pristine 5653cbc + kubernetes/s4t/provider/*.patch
#   scripts/s4t_deploy.sh provider    CRDs @5653cbc, RBAC, in-cluster provider (binary hostPath), ProviderConfig
#   scripts/s4t_deploy.sh r09         one virtual board: Device sdio-r09-board-1 + Lightning Rod pod
#   scripts/s4t_deploy.sh status      pods, services (must all be ClusterIP), devices
#   scripts/s4t_deploy.sh down        delete backend + provider objects (keeps CRDs, PVC and secrets)
#
# Everything is ClusterIP in namespace default (the provider hardcodes *.default.svc).
# Rendered config with passwords only ever goes into Kubernetes Secrets, never to disk in the repo.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
K="$ROOT/kubernetes/s4t"
S4T="$HOME/.config/sdio/s4t"
SRC="$HOME/src/s4t/MDSLab_S4T_auto_deploy_4Kubernetes"
PIN="5653cbc3db5e7075814831a1fff14ffbf090d940"
BIN="$HOME/.local/lib/sdio-s4t/provider-s4t"
PNS="sdio-s4t-provider"
KEYS="S4T_DB_ROOT_PASSWORD KEYSTONE_DB_PASSWORD IOTRONIC_DB_PASSWORD S4T_ADMIN_PASSWORD IOTRONIC_SERVICE_PASSWORD RABBIT_PASSWORD SDIO_READER_PASSWORD"

load() {
  [[ -f "$S4T/secrets.env" ]] || { echo "run: $0 secrets" >&2; exit 1; }
  set -a; . "$S4T/secrets.env"; set +a
}

cmd_secrets() {
  mkdir -p "$S4T/tls"
  if [[ ! -f "$S4T/secrets.env" ]]; then
    for k in $KEYS; do echo "$k=$(python3 -c 'import secrets;print(secrets.token_hex(24))')"; done > "$S4T/secrets.env"
    chmod 600 "$S4T/secrets.env"; echo "generated $S4T/secrets.env"
  fi
  if [[ ! -f "$S4T/tls/crossbar.pem" ]]; then
    (cd "$S4T/tls"
     openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 -subj "/O=sdio-s4t/CN=S4T internal CA" \
       -keyout ca.key -out ca.pem -addext "basicConstraints=critical,CA:TRUE,pathlen:0" 2>/dev/null
     openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/O=sdio-s4t/CN=crossbar" \
       -keyout crossbar.key -out crossbar.csr 2>/dev/null
     openssl x509 -req -in crossbar.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 365 -out crossbar.pem \
       -extfile <(printf "subjectAltName=DNS:crossbar,DNS:crossbar.default.svc,DNS:crossbar.default.svc.cluster.local\nextendedKeyUsage=serverAuth") 2>/dev/null
     rm -f crossbar.csr)
    echo "generated internal S4T crossbar TLS in $S4T/tls"
  fi
  load
  local args=(); for k in $KEYS; do args+=(--from-literal="$k=${!k}"); done
  kubectl create secret generic s4t-secrets -n default "${args[@]}" --dry-run=client -o yaml \
    | kubectl label --local -f - app.kubernetes.io/part-of=sdio-s4t -o yaml | kubectl apply -f - >/dev/null
  # Render templates with python string.Template; refuse leftovers.
  local tmp; tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' RETURN
  python3 - "$K/conf" "$tmp" <<'PY'
import os, string, sys, pathlib
src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
for f in src.iterdir():
    name = f.name[:-5] if f.name.endswith(".tmpl") else f.name
    text = string.Template(f.read_text()).substitute(os.environ) if f.name.endswith(".tmpl") else f.read_text()
    (out / name).write_text(text)
PY
  kubectl create secret generic s4t-config -n default \
    --from-file="$tmp/keystone.conf" --from-file="$tmp/wsgi-keystone.conf" --from-file="$tmp/db-init.sql" \
    --from-file="$tmp/iotronic-conductor.conf" --from-file="$tmp/iotronic-wagent.conf" --dry-run=client -o yaml \
    | kubectl label --local -f - app.kubernetes.io/part-of=sdio-s4t -o yaml | kubectl apply -f - >/dev/null
  kubectl create configmap s4t-crossbar-config -n default --from-file=config.json="$K/conf/crossbar-config.json" \
    --dry-run=client -o yaml | kubectl label --local -f - app.kubernetes.io/part-of=sdio-s4t -o yaml | kubectl apply -f - >/dev/null
  kubectl create secret generic s4t-crossbar-tls -n default --from-file=ca.pem="$S4T/tls/ca.pem" \
    --from-file=crossbar.pem="$S4T/tls/crossbar.pem" --from-file=crossbar.key="$S4T/tls/crossbar.key" \
    --dry-run=client -o yaml | kubectl label --local -f - app.kubernetes.io/part-of=sdio-s4t -o yaml | kubectl apply -f - >/dev/null
  # Provider credentials (admin scoped to project admin, as the pinned provider requires).
  # Own namespace: the provider may list/watch Secrets there, and it holds nothing else.
  kubectl create namespace "$PNS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl create secret generic s4t-provider-creds -n "$PNS" \
    --from-literal=credentials="{\"username\":\"admin\",\"password\":\"$S4T_ADMIN_PASSWORD\",\"domain\":\"default\"}" \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  echo "secrets applied (s4t-secrets, s4t-config, s4t-crossbar-tls, $PNS/s4t-provider-creds)"
}

check_src() {
  [[ "$(git -C "$SRC" rev-parse HEAD)" == "$PIN" ]] || { echo "provider source is not at $PIN" >&2; exit 1; }
  [[ -z "$(git -C "$SRC" status --porcelain)" ]] || { echo "provider source tree modified" >&2; exit 1; }
}

cmd_build() {
  # Pristine pinned source + the reviewed sdio patch(es), built in a throwaway copy.
  check_src
  local work; work="$(mktemp -d)"; trap 'rm -rf "$work"' RETURN
  git -C "$SRC" archive "$PIN" crossplane-provider | tar -x -C "$work"
  for p in "$K"/provider/*.patch; do (cd "$work" && patch -p1 --forward --quiet < "$p"); echo "applied $(basename "$p")"; done
  mkdir -p "$(dirname "$BIN")"
  (cd "$work/crossplane-provider" && env -u PYTHONPATH CGO_ENABLED=0 PATH="$HOME/.local/go/bin:$PATH" \
     go build -trimpath -o "$BIN.new" ./cmd/provider)
  chmod 0755 "$BIN.new"   # umask 077 above; the pod runs as uid 65532
  mv "$BIN.new" "$BIN"
  echo "built $BIN sha256=$(sha256sum "$BIN" | cut -d' ' -f1)"
}

wait_rollout() { kubectl rollout status deploy/"$1" -n default --timeout="${2:-300s}"; }

cmd_backend() {
  load
  kubectl apply -f "$K/10-db-rabbitmq.yaml"
  wait_rollout iotronic-db; wait_rollout rabbitmq
  kubectl apply -f "$K/20-keystone.yaml"
  wait_rollout keystone 600s
  kubectl wait --for=condition=complete job/keystone-catalog -n default --timeout=300s
  kubectl apply -f "$K/30-iotronic.yaml"
  wait_rollout crossbar; wait_rollout iotronic-conductor 600s; wait_rollout iotronic-wagent
  cmd_status
}

cmd_provider() {
  check_src
  [[ -x "$BIN" ]] || { echo "build first: $0 build" >&2; exit 1; }
  kubectl apply -f "$SRC/crossplane-provider/package/crds/" >/dev/null
  kubectl wait --for=condition=Established crd/devices.iot.s4t.crossplane.io --timeout=60s
  sed "s|@@BIN_DIR@@|$(dirname "$BIN")|; s|@@BIN_SHA256@@|$(sha256sum "$BIN" | cut -d' ' -f1)|" \
    "$K/provider/provider.yaml" | kubectl apply -f -
  kubectl apply -f "$K/provider/providerconfig.yaml"
  kubectl rollout status deploy/provider-s4t -n "$PNS" --timeout=120s
}

R09_DEVICE="sdio-r09-board-1"

cmd_r09() {
  # The registration code lets anyone reaching the wagent register as this board: keep it out of git.
  if [[ ! -f "$S4T/r09-code" ]]; then
    python3 -c 'import secrets;print("SDIO-R09-"+secrets.token_hex(8).upper())' > "$S4T/r09-code"
    chmod 600 "$S4T/r09-code"
  fi
  local code; code="$(cat "$S4T/r09-code")"
  kubectl apply -f - <<EOF
apiVersion: iot.s4t.crossplane.io/v1alpha1
kind: Device
metadata:
  name: $R09_DEVICE
  labels: {app.kubernetes.io/part-of: sdio-s4t, sdio.local/purpose: r09-evidence}
spec:
  deletionPolicy: Delete
  forProvider:
    name: $R09_DEVICE
    code: "$code"
    type: virtual
    location: [{latitude: "0", longitude: "0", altitude: "0"}]
EOF
  python3 -c '
import json, sys
print(json.dumps({"iotronic": {"board": {"code": sys.argv[1]}, "wamp": {"registration-agent": {
    "url": "wss://crossbar.default.svc.cluster.local:8181/", "realm": "s4t"}}}}, indent=2))' "$code" \
    | kubectl create secret generic s4t-lr-r09 -n default --from-file=settings.json=/dev/stdin --dry-run=client -o yaml \
    | kubectl label --local -f - app.kubernetes.io/part-of=sdio-s4t -o yaml | kubectl apply -f - >/dev/null
  kubectl apply -f "$K/r09/lightning-rod.yaml"
  kubectl rollout status deploy/lightning-rod-r09 -n default --timeout=600s
}

cmd_status() {
  kubectl get pods -n default -l app.kubernetes.io/part-of=sdio-s4t -o wide 2>/dev/null | awk '{print $1,$2,$3,$4,$5}' | column -t
  kubectl get pods -n crossplane-system 2>/dev/null | column -t
  kubectl get pods -n "$PNS" 2>/dev/null | column -t
  echo "services (must be ClusterIP):"
  kubectl get svc -n default -l app.kubernetes.io/part-of=sdio-s4t -o custom-columns=NAME:.metadata.name,TYPE:.spec.type,IP:.spec.clusterIP,PORTS:.spec.ports[*].port
  kubectl get devices.iot.s4t.crossplane.io 2>/dev/null || true
}

cmd_down() {
  kubectl delete -f "$K/provider/providerconfig.yaml" --ignore-not-found 2>/dev/null || true
  sed "s|@@BIN_DIR@@|/nonexistent|; s|@@BIN_SHA256@@|x|" "$K/provider/provider.yaml" | kubectl delete -f - --ignore-not-found || true
  kubectl delete -f "$K/r09/lightning-rod.yaml" --ignore-not-found
  kubectl delete -f "$K/30-iotronic.yaml" -f "$K/20-keystone.yaml" --ignore-not-found
  kubectl delete deploy/iotronic-db deploy/rabbitmq svc/iotronic-db svc/rabbitmq -n default --ignore-not-found
  echo "kept: CRDs, PVC iotronic-db-data, secrets, ~/.config/sdio/s4t"
}

case "${1:-}" in
  secrets) cmd_secrets;; backend) cmd_backend;; build) cmd_build;; provider) cmd_provider;; r09) cmd_r09;; status) cmd_status;; down) cmd_down;;
  *) sed -n '2,14p' "$0"; exit 2;;
esac
