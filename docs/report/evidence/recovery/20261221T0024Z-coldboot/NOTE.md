# Cold boot with the lab address missing (2026-12-21, CET)

WSL booted at 01:23:59 while PC A was on another network (`10.136.122.82`). Crossbar is bound to
`10.174.114.82`, so its preflight refused to start and systemd kept retrying (439 restarts).

| Time | Event |
|---|---|
| 01:25:06 | first Crossbar start refused; the reconciler starts anyway |
| 01:27:31 | last coordinator start; it stays up and waits for the router |
| 01:48:58 | PC A gets `10.174.114.82` again (`address.log`) |
| 01:49:13 | Crossbar started by systemd |
| 01:49:16 | coordinator ready, 18 s after the address returned |

No `Dependency failed` line, no manual start. The IOFlow showed `ManagementUnreachable` meanwhile.
Written from the journal afterwards; `coldboot_check.sh` was not running. No edge agents were
connected, so this shows recovery of the management plane only, not of a flow.
