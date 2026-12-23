# `src/secrets`

Values that must not be seen.

- `store.py` keeps them sealed in ForgeOps' own database (AES-256-GCM), or in an Infisical project.
- `routes.py`: a value goes in and never comes out.
- `deployment_variables.py`: what a deployment in one environment runs with. It travels to the agent inside a signed command.
- `redaction.py` takes passwords and keys out of everything that is sent to a model. Log lines are cleaned by
  `core/logging.py`.
