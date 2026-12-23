# `src/incidents`

What failed, what caused it, and that it is over.

- `ingestion.py` and `recorders.py`: a deployment that fails, something in AWS that stops working, and a circuit breaker that
  opens after three failed deployments become incidents. The same failure again is counted, not listed twice. `ingestion.py`
  also knows failed builds, warnings of a cluster, containers that exit and patterns in a log, but nothing files those yet.
- `routes.py`: reads them and closes them. One closes by itself when the same delivery works in that environment.
- `healing.py`: the limits for a repair that nobody watches. It knows a remedy for a container that exits, and nothing files
  that kind of incident yet. The one for a pod names an operation that does not exist (`kubernetes.pod_action`), so it is
  always refused.
- `postmortem.py`: a summary for afterwards.

The cause is found by the engineer (`src/engineer/diagnosis.py`), and its conclusion is kept here.
