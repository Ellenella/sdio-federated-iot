#!/usr/bin/env bash
# Read-only IoTronic GET from inside the cluster (no port exposure): s4t_api.sh [path] [user]
#   path  default "boards"  (e.g. boards/<uuid>)
#   user  admin (default) | sdio-reader
# The password is read from ~/.config/sdio/s4t/secrets.env and passed on stdin (never argv/env).
# Prints JSON (or "HTTP <code>" on error). Registration codes are redacted: a code lets anyone
# register as that board.
set -euo pipefail
path="${1:-boards}"; user="${2:-admin}"
case "$user" in
  admin)       project=admin;       pwvar=S4T_ADMIN_PASSWORD ;;
  sdio-reader) project=sdio-reader; pwvar=SDIO_READER_PASSWORD ;;
  *) echo "user must be admin or sdio-reader" >&2; exit 2 ;;
esac
pw="$(sed -n "s/^$pwvar=//p" "$HOME/.config/sdio/s4t/secrets.env")"
[[ -n "$pw" ]] || { echo "no $pwvar in secrets.env" >&2; exit 1; }
printf '%s\n' "$pw" | kubectl exec -i -n default deploy/keystone -- python3 -c '
import json, sys, urllib.request as u, urllib.error
user, project, path = sys.argv[1:4]
pw = sys.stdin.readline().rstrip("\n")
ks = "http://keystone.default.svc.cluster.local:5000/v3/auth/tokens"
body = {"auth": {"identity": {"methods": ["password"], "password": {"user": {
          "name": user, "domain": {"id": "default"}, "password": pw}}},
        "scope": {"project": {"name": project, "domain": {"id": "default"}}}}}
r = u.urlopen(u.Request(ks, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=10)
tok = r.headers["X-Subject-Token"]
try:
    resp = u.urlopen(u.Request("http://iotronic-conductor.default.svc.cluster.local/v1/" + path,
                               headers={"X-Auth-Token": tok}), timeout=10)
    print(json.dumps(json.load(resp), indent=1, sort_keys=True))
except urllib.error.HTTPError as e:
    print("HTTP %d" % e.code); sys.exit(3)
' "$user" "$project" "$path" | sed -E 's/"code": "[^"]*"/"code": "<redacted>"/g'
