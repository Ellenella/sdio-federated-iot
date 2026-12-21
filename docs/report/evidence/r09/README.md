# R09 evidence: Crossplane-managed Stack4Things board

**Evidence level: integrated, single-node local K3s on Ubuntu WSL2 (on Windows A).** This is not LAN or two-PC evidence: every S4T component, the provider and the virtual board run inside the same cluster, ClusterIP only.

Produced by `scripts/r09_evidence.sh` (re-runnable). Board registration codes are redacted in every file. Per-run directories hold the raw, sanitized outputs.

## Run 20261220T143316Z: all checks PASS

| # | Check | Result |
|---|---|---|
| 0 | Pins | provider source `5653cbc` (clean) + `sdio-secret-cache-scope.patch` (sha256 `f91c9d7c…`); binary sha256 `7a5ced4a…`, matching the deployed annotation; all images by digest (`0-pins.txt`) |
| 1 | Device managed → board exists and is **online** | Device `sdio-r09-board-1` Ready=True, Synced=True; external ID (IoTronic UUID) `6ea93a59-c19a-4084-bcf4-c2373d54a6c1` written to `spec.forProvider.uuid`; IoTronic `status: online` via a TLS-verified Lightning Rod |
| 2 | Provider restart: no duplicate, same external ID | 1 board with that name before and after (75 s ≈ 2.5 poll intervals after restart); UUID unchanged |
| 3 | **Ready ≠ online** | Lightning Rod stopped → IoTronic `offline` after 35.6 s; the Device **stayed Ready=True/Synced=True** at that point and 40 s later (> 1 poll). Restored → `online` again in 6.2 s |
| 4 | Reversible update (disposable Device) | `code` C1→C2 visible in IoTronic in 2.8 s; reverted C2→C1 in 5.9 s; UUID unchanged |
| 5 | Controlled deletion (`deletionPolicy: Delete`, disposable Device) | Device gone in 14.3 s; IoTronic board `404` within 2.1 s more; primary board untouched (online, count 1) |

## What this means for SDIO

- The provider's Ready condition only proves the board **exists**. Liveness must come from IoTronic (`GET /v1/boards/{uuid}` → `status`), which is how the integrated `BoardVerifier` evidence source is designed (R10, Phase 3).
- The offline signal took ~36 s to show up, which bounds how quickly the evidence source can see a board disappear. It's an input to the R10 cutoff measurements.
- Deleting a Device deletes the board. SDIO never deletes Devices: the reconciler has no RBAC on them.

## Deviations from upstream (details in `docs/ubuntu/provider-review.md`)

The provider is patched so its Secret cache is namespace-scoped, and it runs in its own namespace. Five upstream manifest or runtime defects were fixed (conductor log ownership, hostname-keyed registration duplicates, wagent schema race, wagent re-registration, and Lightning Rod's unverified/broken TLS).
