# `src/deployment` — structural placeholder

Required by the PRD §8 layout, and empty. Deploying is in [`src/deployments`](../deployments), with an `s`: plans that are
delivered, automatic runs, infrastructure, what is running and looking after it.

- **Rule (design §1.3):** structural artifact only. No `__init__.py`, no package docstring module, no importable Python
  module of any kind. `scripts/check-structure.sh` keeps it that way.
