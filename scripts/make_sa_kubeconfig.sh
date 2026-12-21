#!/usr/bin/env bash
# Write a kubeconfig for ONE ServiceAccount (least privilege) from its token Secret.
#   scripts/make_sa_kubeconfig.sh <namespace> <secret-name> <out-file>
# Uses the current admin kubeconfig only to READ the token Secret once.
set -euo pipefail
umask 077
ns="$1"; secret="$2"; out="$3"
server="$(kubectl config view --minify --raw -o jsonpath='{.clusters[0].cluster.server}')"
for _ in $(seq 1 20); do
  token="$(kubectl get secret "$secret" -n "$ns" -o jsonpath='{.data.token}' 2>/dev/null | base64 -d || true)"
  [[ -n "$token" ]] && break; sleep 0.5
done
[[ -n "${token:-}" ]] || { echo "token not populated in $ns/$secret" >&2; exit 1; }
ca="$(kubectl get secret "$secret" -n "$ns" -o jsonpath='{.data.ca\.crt}')"
mkdir -p "$(dirname "$out")"
cat > "$out" <<KCFG
apiVersion: v1
kind: Config
clusters:
- name: k3s
  cluster:
    server: $server
    certificate-authority-data: $ca
users:
- name: $secret
  user:
    token: $token
contexts:
- name: $secret
  context: {cluster: k3s, user: $secret}
current-context: $secret
KCFG
chmod 600 "$out"
echo "wrote $out"
