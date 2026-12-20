Label correction (added after the run, run files unchanged): "lease 10 s" in timeline.log is
the route's configured MAXIMUM lease (routes.lease_seconds), not a served lease. Served leases
for revision 30 from the coordinator's offers table, first 15 serves per role: destination 7-8 s,
source 4-5 s (capped below the destination's estimated expiry). The script label was fixed after
this run ("route max lease").
