# `src/monitoring`

What was measured. `queries.py` is the list of questions that may be asked of Prometheus or Mimir, `reader.py` asks them, and
`incident_evidence.py` collects what was measured around an incident. `telemetry.py` sends ForgeOps' own traces.

Without `FORGEOPS_PROMETHEUS_URL` the pages say that nothing is measured. They never invent a value.
