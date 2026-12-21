# Provider review: Stack4Things Crossplane provider at 5653cbc

Status: **read-only source review (Phase 2a), 2026-12-17; deployment findings added 2026-12-20.** Gate result: **PASS. Proceed with a hardened local deployment.**

## Source pin

| Item | Value |
|---|---|
| Repo | `https://github.com/MDSLab/S4T_auto_deploy_4Kubernetes` (official MDSLab org) |
| Commit | `5653cbc3db5e7075814831a1fff14ffbf090d940` (2026-06-07, "Update README for clarity"; HEAD at review time) |
| Provider dir | `crossplane-provider/` (module `github.com/crossplane/provider-s4t`, `go 1.21.13`, crossplane-runtime v1.16.0, client-go v0.29.2, `github.com/MIKE9708/s4t-sdk-go v0.0.0-20250225205506-fa3079e8e56d`) |
| Not used | `MDSLab/crossplane-s4t-provider` and `MIKE9708/crossplane-s4t-provider`: these are template forks, and 5653cbc isn't in them. `lucadagati/stack4things-crossplane-deployment`: unpinned, and its README says secrets were leaked in git history. |
| Upstream image `docker.io/mdslab/provider-s4t:latest` | **Not used.** Nothing ties it to 5653cbc. We build the binary from the pinned source instead. |

## API (group `iot.s4t.crossplane.io/v1alpha1`, cluster-scoped managed resources)

- **`Device`** = an IoTronic board.
  - `spec.forProvider`: `code` (required, unique; the Lightning Rod registration code), `name`, `type` (`virtual`/…), `location[]`.
  - The provider writes back `uuid`, `status`, `agent`, `session`, `wstun_ip`, `lr_version`.
  - `status.atProvider.{code,uuid}`, `status.status`, `status.uuid`, plus the standard `Ready`/`Synced` conditions.
- **`ProviderConfig`** (`s4t.crossplane.io/v1alpha1`): `credentials` (a Secret holding JSON `{username,password,domain}`) and an optional `keystoneEndpoint`.
- Other kinds (`Plugin`, `Service`, `Fleet`, …) aren't needed for R09/R10.

## Behaviour that matters for SDIO (`internal/controller/device/device.go`)

| Finding | Consequence for SDIO |
|---|---|
| `Connect` always reads the ProviderConfig **named `s4t-provider-domain`**, ignoring `providerConfigRef` | We create exactly that name. |
| Keystone defaults to `http://keystone.default.svc.cluster.local:5000/v3` (overridable). IoTronic is **hardcoded** to `http://iotronic-conductor.default.svc.cluster.local` (port 80, plain HTTP) | IoTronic must be a Service named `iotronic-conductor` in namespace **`default`**, and the provider must run **in-cluster** so cluster DNS resolves. HTTP stays inside the cluster (ClusterIP only). |
| `Create`: `POST /v1/boards` with name/code/type/location, then **writes the UUID into `spec.forProvider.uuid`** | The external ID persists in the spec. The duplicate-on-restart risk is tested in R09 (restart, then count boards with the code). |
| `Observe`: `GET /v1/boards/{uuid}`. It sets `Available` whenever the board **exists** and the code matches | **Ready ≠ online.** A registered-but-offline board still shows Ready. SDIO must read live status from IoTronic directly, which matches the design: "Ready alone is not proof". |
| `Update`: PATCHes only `code`, then copies `status` into `status.status` | `status.status` is only refreshed on Update, so it is stale. Don't use it as liveness. |
| `Delete`: `DELETE /v1/boards/{uuid}` | Deleting the Device deletes the board. SDIO never deletes Devices (IOFlow deletion must leave boards intact; the reconciler has no RBAC on Devices). |
| Uses `fmt.Printf("%+v", cr)` | Logs the full object (no secrets in Device). Keep the provider logs local. |

## Upstream deployment issues we do NOT copy

- K3s installed with `--bind-address=0.0.0.0`, plus MetalLB/Istio LoadBalancers. We use **ClusterIP only**.
- Literal `${...}` passwords substituted into manifests. We generate fresh secrets into `~/.config/sdio/s4t/` (0600) and K8s Secrets, never written to git.
- IoTronic's internal Crossbar (realm `s4t`) uses an **anonymous `*` role**. It stays ClusterIP-only and is never exposed; documented as an accepted lab risk.
- Lightning Rod runs `privileged: true` upstream. We try unprivileged first.
- The conductor and CA pods `apt-get install` at boot, so they need internet at start and the installed packages aren't pinned. Accepted lab risk, documented.
- Keycloak, Istio, MetalLB, RBAC operator and UI aren't needed for Device lifecycle, so they're skipped.

## Image pins (resolved 2026-12-17, `scripts/resolve_image_digest.py`)

| Tag | Digest |
|---|---|
| mdslab/iotronic-conductor:latest | `sha256:dd0bc870061e3852b1f52cfba813631d23418741486e54c0cb49a6ed9ba1f0f0` |
| mdslab/iotronic-wagent:latest | `sha256:c8c4eb410183d132509a74e9ac95d920003f0fddb048af40fbc26daa7e868fce` |
| mdslab/iotronic-wstun:latest | `sha256:acf360677992a1ffaa4001f8424c38f0864e08665268a2ad7a4c461421984cb5` |
| mdslab/iotronic-keystone:latest | `sha256:8b45ec1ae042b681f390b66b938e1398fb81836d28e6b4581d2a0d80a3f38dc3` |
| mdslab/lrod:compose | `sha256:ced3d53c277b0f71d7d26eb980b84f4cf40c8c4b9360aa4a7b2c41bbf1fc66e7` |
| mariadb:10.6 | `sha256:75079c0fb96894284d00d035bc4bef94234814f6f6c28b79877bc69d3285d760` |
| mariadb:focal | `sha256:07e06f2e7ae9dfc63707a83130a62e00167c827f08fcac7a9aa33f4b6dc34e0e` |
| rabbitmq:3.7-management | `sha256:b6dd45cc35b36f9fbdb67abca650213998f52e24173f58ceb25c0c29c92105f6` |
| crossbario/crossbar:latest | `sha256:bc193d9d4f20cd878113d66d538a085588533897ef99a0508ab558f5a2fe9a2e` |
| debian:buster | `sha256:58ce6f1271ae1c8a2006ff7d3e54e9874d839f573d8009c20154ad0f2fb0a225` |
| gcr.io/distroless/static-debian12:nonroot | `sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab` |

## How the provider runs here

There is no Docker on this host, so we can't build an image. `scripts/s4t_deploy.sh build` builds the binary with Go from a `git archive` of pristine 5653cbc **plus one reviewed local patch** (below). The build is reproducible (`-trimpath`, `CGO_ENABLED=0`; two builds gave the same sha256), and the sha256 is recorded in `docs/report/evidence/r09/`. It runs **in-cluster** in a pinned `distroless/static` pod (non-root, read-only root FS, all capabilities dropped), with the binary mounted read-only from a hostPath on this single node. The pin is **source-pinned + patched and binary-hashed, not an xpkg**. Crossplane core is installed via Helm (pinned chart) to provide the package and runtime machinery, and the provider's CRDs are applied from `package/crds` at the pinned commit.

## Deployment findings (2026-12-20)

### Local patch to the provider (approved 2026-12-20)

`kubernetes/s4t/provider/sdio-secret-cache-scope.patch` (cmd/provider/main.go, +7 lines).
Upstream builds its controller-runtime manager with a default cache, which **lists and watches all Secrets cluster-wide** the first time it reads the credentials Secret. Under our namespaced Role the Device never reconciled: `connect failed: cannot get credentials: ... Timeout: failed waiting for *v1.Secret Informer to sync`. Granting cluster-wide Secret read would have let third-party code read every Secret, including the reconciler's SA token and the S4T DB passwords. The patch limits the Secret cache to the pod's namespace (`--namespace`, default `$POD_NAMESPACE`).

The provider therefore runs in its **own namespace, `sdio-s4t-provider`**, which holds only `s4t-provider-creds`. `list`/`watch` can't be narrowed by `resourceNames`, and `crossplane-system` holds Crossplane's root CA key, so the dedicated namespace is what bounds the Role.

### Upstream defects fixed in our manifests

| Component | Defect | Fix |
|---|---|---|
| iotronic-conductor | `iotronic-dbsync` runs as root and creates `iotronic-conductor.log` root-owned. The API (mod_wsgi, user `iotronic`) logs to the same file, fails with EACCES and returns **HTTP 500** on every request | create the file and `chown` the log directory after dbsync |
| conductor + wagent | Both register in the DB **by hostname**. Every new pod adds another `online=1` row (and wagent `ragent=1`), and the conductor's `.one()` lookup then crashes (`MultipleResultsFound`) | stable pod `hostname:` for both. Rows left by the earlier per-pod names were set `online=0, ragent=0` once (kept, not deleted) |
| wagent | starts before the conductor creates the schema, then crash-loops | wait for table `wampagents` |
| wagent | if a replacement pod starts while the old one is still terminating (e.g. `kubectl delete pod`), its WAMP procedure registrations fail with `procedure_already_exists` and are **never retried**, so boards can't register | operate with `kubectl rollout restart` (the `Recreate` strategy stops the old pod first). Known limitation, documented in the runbook |
| Lightning Rod | `skip_cert_verify = True` with `CERT_NONE` by default. The verifying branch is **broken**: it passes a bare URL to autobahn, which falls back to the `cbor` serializer, absent from the image | keep the json-transport branch, but `sed` its TLS context to `check_hostname=True` + `CERT_REQUIRED`. `SSL_CERT_FILE` holds only the internal S4T CA; the container refuses to start if the patch didn't apply. Also not privileged (upstream: `privileged: true`) |

### Authorization observation

The `sdio-reader` user (roles `reader` + `user_iot` on project `sdio-reader`) sees an **empty** board list, but `GET /v1/boards/{uuid}` returns the admin project's board, including `status`. Board reads by UUID therefore aren't project-scoped in this IoTronic build. SDIO only needs read-by-UUID, so this works for the adapter. It's recorded as an upstream authorization weakness and not relied on as a security boundary.
