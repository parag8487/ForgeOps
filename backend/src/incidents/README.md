# `src/incidents`

What failed, what caused it, and that it is over.

- `ingestion.py` and `recorders.py`: a deployment that fails, a part of one that stops working later (`deployments/watchman.py`
  looks every five minutes), and a circuit breaker that opens after three failed deployments become incidents. The same
  failure again is counted, not listed twice. `ingestion.py` also knows failed builds and patterns in a log, and nothing files
  those: a build is corrected while it is written, and nobody has said yet which pattern matters.
- `routes.py`: reads them and closes them. One closes by itself when the same delivery works in that environment.
- `healing.py`: the limits for a repair that nobody watches. A container, or the pods of a workload, may be started again: three
  times for one incident, five minutes apart, and not again once it failed. Everything else is only proposed.
- `healer.py`: carries such a remedy out, for somebody on the page and for the watchman. Both go through governance, and what
  became of it is on the incident.
- `postmortem.py`: a summary for afterwards.

The cause is found by the engineer (`src/engineer/diagnosis.py`), and its conclusion is kept here.
