# R10 on the two-PC LAN: every live route was admitted on the verified board identity

**Evidence level: N + I.** These are the routes the real Windows A and Windows B agents held during
the 2026-12-20 two-PC session (report.md: first flow r29, revocation, re-enable r30, outage runs
r31/r34, plus r32, r33 and r35 from control-path jitter). The coordinator ran the **integrated** profile the whole
time: its log shows `integrated profile: board evidence from IoTronic; allowlist=['sdio-r09-board-1']`
at every start (19:13:50, 20:12:36 and 20:24:34 CET).

Extracted read-only from the coordinator SQLite (`routes`, `route_acks`) on 2026-12-20 at 23:20 CET.
The files hold monotonic times only. Wall-clock times are in report.md (A's logs) and
`../outage/`, `../revocation/`, `../reenable/`.

| File | Content |
|---|---|
| `admitted-routes-r29-r35.jsonl` | one row per revision and role, with `admitted` = the identity tuple the grant was issued under |
| `route-acks-r29-r35.jsonl` | every install/removal ACK, ordered by coordinator monotonic time |

## What it shows

- All 14 route rows (r29–r35, destination and source) carry the same admitted tuple:
  `provider_scope s4t`, `managed_uid 178a76b8-f0e3-4b05-8dac-166e66655869` (the Crossplane Device
  `sdio-r09-board-1`), `external_board_id = authenticated_board_id = 6ea93a59-c19a-4084-bcf4-c2373d54a6c1`
  (the IoTronic board, `online` via Lightning-Rod).
- On every revision, A's destination install ACK precedes B's source install ACK (spec §9.3).
- So for the live flow the spec §12.3 R10a trace is: managed UID → board ID → resource key
  `intersection-b/sensor-b` → flow UID `7c6582ec…`/revision → A ACK → B ACK. The accepted
  sequence at A is in A's logs (report.md, first sample 18:37:22.506 UTC on r29).

## What it does not show

- The **negative and failure** halves of R10 (incorrect mapping first, board loss while B samples,
  restore, delete) were not run with the Windows agents. They were run with the Ubuntu reference
  agents: `../r10/20261220T2216Z-specv1/` and `../r10-mapping/20261220T2231Z-mapping/`.
- Lightning-Rod runs in K3s on Ubuntu WSL2 and *represents* intersection-b's device, as spec §12.1(2)
  allows. It does not prove where the Windows B observations physically came from.
