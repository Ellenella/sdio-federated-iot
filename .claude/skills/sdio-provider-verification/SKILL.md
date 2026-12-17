---
name: sdio-provider-verification
description: Verify the existing Crossplane Stack4Things provider and virtual-board lifecycle, identity persistence and read-only admission evidence for SDIO R09 and R10 without inventing provider APIs.
---

# Crossplane / Stack4Things verification

## Read first

Read [shared rules](../../../AGENTS.md), [specification §12](../../../docs/implementation-specification.md#12-stack4things-and-crossplane-integration-gate), [Ubuntu plan](../../../docs/implementation-ubuntu-management.md), and [design ownership](../../../docs/detailed-software-design.md). This is an Ubuntu-owned task; Windows sessions may review or hand off, not assume access to provider credentials.

## Workflow

1. Identify selected isolated/integrated profile and exact requested operation. Inspect existing candidate provider, actual installed CRDs, image/package digest, source commit, Crossplane/K3s/runtime compatibility and supported endpoint/auth settings. The referenced 5653cbc controller is source evidence, not proof of the installed binary or a tested release. A stale template README is not the whole implementation.
2. Reuse the provider first. Verify operations against source and actual API schema; do not invent a kind, assume generic observe-only management policies work, or write a replacement provider without explicit approval. Inspect external-ID persistence, hardcoded namespace/ProviderConfig assumptions and deletion policy before use.
3. Propose a disposable scope, credential handling, resource limits, exact operations, expected persistence and rollback/cleanup. Get approval for external creates/updates/deletes, provider restart and deployments before executing them. Never run upstream cleanup-all, broad database repair, global installation scripts or broad port exposure blindly.
4. For R09 provision one virtual board through the pinned provider. Record sanitized managed-resource UID, scoped external ID, actual conditions and matching authenticated IoTronic identity. Connect Lightning Rod through the supported onboarding flow and independently verify live board status. A direct API call alone, ready pod, mock or observation-only run is not provisioning proof; describe supported limitations honestly.
5. Restart the provider in the approved test scope and re-observe: same external ID, exactly one board, no duplicate provisioning. Test one reversible supported property change if available and authorized. Inspect actual effects, not only Ready/Synced. Keep registration codes, secrets and tokens out of logs/evidence.
6. Join the board to `intersection-b/sensor-b` only through operator-owned mapping: providerScope, managedUid, externalBoardId. Reject duplicates/ambiguity and self-reported inventory proof. Compare real evidence via read-only adapter and BoardVerifier; live state and evidence age matter, not name or Ready alone. A WSL-hosted board is a lab association, not proof of Windows sensor origin.
7. Hand the admitted identity to R10 testing: wrong mapping first, then valid mapping, positive direct flow, removal/offline while B keeps sampling, ordered recovery and revoke. Preserve existing wire contracts; provider evidence belongs to management admission, not MQTT samples. No provider operation in the hot data path.
8. Teardown in order: revoke/delete IOFlow, prove both route roles removed/expired and board survival, remove operator mapping, then clean only approved disposable board/Lightning Rod resources under verified lifecycle policy. Check orphans without deleting unrelated work.

## Output

Return version/source/image correspondence; supported operations; observed identity chain; restart/duplicate result; profile and R09/R10 status; exact approved writes and cleanup/orphans; sanitized evidence and limitations. Evaluate existing IoTronic UI coverage before proposing any new presentation layer. Do not call a source-code review a completed deployment test.
