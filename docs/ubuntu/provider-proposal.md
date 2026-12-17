# Provider proposal: Crossplane + Stack4Things for R09/R10

Status: **PROPOSAL ONLY (2026-12-17).** Nothing has been installed. The user approved research only. R09/R10 stay **blocked**.

## 1. What exists upstream (as read on 2026-12-17)

| Source | What it is | Pinnable? | Usable for R09? |
|---|---|---|---|
| [lucadagati/stack4things-crossplane-deployment](https://github.com/lucadagati/stack4things-crossplane-deployment) | Full lab deployment on single-node k3s: IoTronic (conductor, wagent, wstun), Keystone, Keycloak, MariaDB, RabbitMQ, Crossbar, Lightning Rod, Istio, MetalLB, plus a Go provider `provider-s4t` (group `iot.s4t.crossplane.io/v1alpha1`; kinds include `Device`, `Fleet`, `Plugin`, `Service`, `Site`, `BoardPluginInjection`, ...) | **No.** No releases, tags or published xpkg/image. Many images are untagged (`lucadagati/iotronic-*`, `lrod:compose`). Crossplane and Istio versions are not pinned. No license shown. | The only documented IoTronic integration. Its own README says the cluster steps were "not verified" and the provider unit tests were not run. |
| [MDSLab/crossplane-s4t-provider](https://github.com/MDSLab/crossplane-s4t-provider) (fork of [MIKE9708/crossplane-s4t-provider](https://github.com/MIKE9708/crossplane-s4t-provider)) | Crossplane provider template with an `apis/iot/v1alpha1` package (`device`, `plugin`, `service`, board injection types) | **No.** No releases, tags or packages. Build from source (`make submodules reviewable build`). | Unknown. The README is still template text. The Go source must be reviewed. |

Sources: the three repositories above. Search context: MDSLab is the group behind Stack4Things. IoTronic is an OpenStack-style service.

## 2. Problems to resolve before any install (each one blocks R09)

1. **No pinned source.** The spec (§12, missing from this repo) is supposed to name the pinned provider source and digest. Nothing upstream offers one. **Decision needed:** which repo and commit SHA is the reference, plus who builds the image and records its digest.
2. **Upstream deployment conflicts with our safety rules.** It installs k3s with `--bind-address=0.0.0.0` and runs its own Crossbar on 8181, and the README says lab credentials were committed to git history (a Keycloak key and client secret). We must **not** copy any of that. Keystone and Keycloak secrets would be generated fresh and kept outside git.
3. **Footprint.** MariaDB, RabbitMQ, Keystone, Keycloak + Postgres, IoTronic, Istio and MetalLB together are a large load on a WSL2 VM that already runs K3s. Measure free memory first (see `docs/ubuntu/gate0-inventory.md`).
4. **Identity chain for BoardVerifier.** `provider-s4t`'s `Device` identifies a board by `spec.forProvider.code`. A board UUID or external-name field is not documented. Our `BoardMapping` needs `provider_scope + managed_uid (K8s metadata.uid of the Device) + external_board_id (IoTronic board UUID)`, plus live status from IoTronic. Read the provider's Go types and status to see whether the external board UUID is written to `status.atProvider` or to the `crossplane.io/external-name` annotation.
5. **Exposure.** IoTronic's WAMP (Crossbar 8181) and wstun must not be reachable from the LAN unless approved. Lightning Rod for a *virtual* board can run inside WSL against loopback.

## 3. Proposed path (each step needs approval at the time)

| Step | Action | Writes? |
|---|---|---|
| P0 | Pick the reference repo + commit SHA. Read `crossplane-provider/apis/**` and `API_DOCUMENTATION.md` for the Device status fields (read-only review). | none |
| P1 | Check resources: `free -m`, `nproc`, disk. Decide whether WSL has room, or whether IoTronic should run on a separate host. | none |
| P2 | Build `provider-s4t` at the pinned SHA in a throwaway dir. Record the image digest. Run the provider unit tests. | local image only |
| P3 | Deploy IoTronic + Keystone with **pinned image tags**, fresh secrets in `~/.config/sdio/s4t/` (0600), and services bound to ClusterIP/loopback only. Skip Istio, MetalLB and Keycloak unless they're required. | cluster writes |
| P4 | Install Crossplane at a pinned chart version, then the provider package from the P2 digest, with a `ProviderConfig` referencing a K8s Secret (never in git). | cluster writes |
| P5 | R09: create one virtual `Device`, connect Lightning Rod, and record the sanitized managed UID, external ID and IoTronic board status. Restart the provider and check for duplicates. Clean up in a controlled way. | cluster writes |
| P6 | Wire a read-only `BoardEvidenceSource` (`src/integrations/stack4things/adapter.py`) to the provider status + IoTronic API, then run the integrated profile for R10. | code + config |

Until P0–P5 pass, the coordinator runs `run_profile = "isolated"`. Integrated startup fails closed by design.
