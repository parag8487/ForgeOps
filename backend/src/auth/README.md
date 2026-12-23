# `src/auth`

Who somebody is, and what they may do.

- **People** sign in at Authentik (OIDC with PKCE). `oidc.py` and `routes.py` turn that into a session, whose cookie no script
  can read, and a short-lived access token. `verifier.py` checks it on every request.
- **Roles.** Every request that changes something is put to Cerbos once. `permissions.py` is the table of what each one is
  about, and a route that is missing there is refused. A viewer looks, a developer works, an administrator also decides about
  rules, keys, agents and the end of a project. The policies are in `policies/cerbos`.
- **Agents** are paired with a one-time code and get a certificate from our own CA (`ca.py`, `devices.py`).
- **Public routes** are the ones in `public_routes.py` and no others. `scripts/check-route-auth.py` compares that list with the
  running app.
