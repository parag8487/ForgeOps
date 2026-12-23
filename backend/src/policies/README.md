# `src/policies`

What may be changed, by whom and when.

- **An organisation's own rules** are Rego, usually written by the engineer from a sentence (`src/engineer/ruling.py`).
  `rules.py` checks them, tries them on examples and loads them into OPA. They count from the moment they are saved, and can
  only make a decision stricter.
- **ForgeOps' own rules** are the files in `policies/agent` at the root. OPA reads them on the server. `bundle.py` packs the
  same files for the agents, which check every command a second time.
- `opa.py` asks one question for each change and gets one answer, with both kinds of rules in it.
- `routes.py`: only an administrator writes rules, and every change to one is recorded.
