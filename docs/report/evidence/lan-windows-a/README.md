# Windows A logs of the two-PC session

**Evidence level: N + I.** Raw logs of Broker A, Agent A and intersection A's local loop during the
two-PC session of 2026-12-20, copied unmodified (gzip) from Windows A. They contain no passwords,
tickets or keys. `ts_utc` fields are UTC; `agent-a-live.log` uses local time (UTC+1).

| File | Content |
|---|---|
| `agent-a-live.log.gz`, `agent-a-live.out.gz` | registration, polls and ACKs; JSON event per accepted sample |
| `broker-a.log.gz` | connections, deliveries and refused writes at Broker A |
| `demo-a-001-{sensor,traffic_controller,light}.jsonl.gz` | intersection A's local loop |
| `probe-a-mgmt.json`, `smoke-local-a.json` | management-permission probe and Broker A local ACL check |

`python3 analyse.py 20261220-demo-a-001` recomputes the figures; its output is in
`20261220-demo-a-001.summary.txt`. Check the files with `sha256sum -c SHA256SUMS`.

Agent A started before the controller run, so it accepted more samples (4,026) than this controller
run used (3,953). Windows B's raw logs are not in the repository.
