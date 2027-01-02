# ForgeOps API

Everything the pages do goes through this API, and there is nothing behind it that they alone can do. Automatic mode calls the
same routes. The table at the end is generated from the running application (`scripts/dump-openapi.py`), and CI fails when it
is out of date. A running installation shows the same at `/api/v1/docs`.

## Versioning

Public API routes are versioned in the URL under `/api/v1`. The OpenAPI document is served
at `/api/v1/openapi.json`. Probe endpoints are deliberately **unversioned**: they are an
infrastructure contract for container orchestrators, not part of the public API, so they do
not move when the API version bumps.

## Who may call what

Phase 0 had no general user authentication. Since Phase 1 every route needs somebody who is signed in, except the ones in
`backend/src/auth/public_routes.py`: the probes, the sign-in itself, the exchange of a pairing code, and two webhooks that
prove themselves in another way.

- **Signing in** is OpenID Connect: `/api/v1/auth/login`, `/callback`, `/refresh` and `/logout`. The access token is sent as a
  bearer token and is never accepted in an address.
- **Organisations.** Whatever belongs to another one answers exactly as something that does not exist.
- **Roles.** Every request that changes something is put to Cerbos (`backend/src/auth/permissions.py`). A viewer gets `403`
  for all of them. A developer may do everything but write rules, remove agents, and delete a project or a secret. Without
  Cerbos the answer is `503`, and nothing is changed.
- **Rules.** What changes files, starts something or publishes is also asked about by the organisation's own rules. A rule that
  is against it answers `403 policy-denied` with its name and reason. When one wants somebody to look, the answer is a change
  set with the status `pending_approval`, and `POST /api/v1/approvals/{id}/approve` lets it go on.
- **Agents** prove themselves with a certificate and a token. `POST /api/v1/ai/complete` and `/api/v1/mcp*` take a token for
  the MCP audience, whose `sub` counts for the rate limit.

## A deployment through the API

|     | Request                                                                                 | Answer                                                                       |
| :-- | :-------------------------------------------------------------------------------------- | :--------------------------------------------------------------------------- |
| 1   | `POST /projects/{id}/plans`                                                             | the plan, from the readiness score                                           |
| 2   | `POST /plans/{id}/consult`, then `PUT /plans/{id}/answers`                              | the engineer's questions; `{"decide_for_me": true}` takes what it recommends |
| 3   | `POST /plans/{id}/files`, then `PUT /plans/{id}/files`                                  | the files it proposes, kept or dropped                                       |
| 4   | `POST /plans/{id}/prompt`, `PUT /plans/{id}/prompt`                                     | the prompt, which can be edited                                              |
| 5   | `POST /generation/runs` with `plan_id`                                                  | the files, streamed, and one change set with all of them                     |
| 6   | `POST /approvals/{change_set}/approve`                                                  | the agent writes them, with a backup                                         |
| 7   | `POST /projects/{id}/deployments` with `environment_id`, `plan_id` and `step`           | the deployment                                                               |
| 8   | for infrastructure: `POST …/deployments/{d}/apply` with the `plan_digest` that was seen | exactly that plan is carried out. `…/turn-down` says no to it                |

Steps 2, 3, 4 and 5 are streams. `POST /projects/{id}/fix` diagnoses a deployment that failed, and
`POST /projects/{id}/improve` changes one that works. Afterwards `GET …/deployments/{d}/now`, `…/log`, `…/actions`,
`…/go-back` and `…/take-down` look after it.

## Error contract — RFC 9457

Every non-2xx response carries `Content-Type: application/problem+json` and this shape:

```jsonc
{
  "type": "https://errors.forgeops.dev/validation-failed",
  "title": "Request validation failed",
  "status": 422,
  "detail": "Field 'tier' is not a recognised model tier.",
  "instance": "/api/v1/ai/complete",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "errors": [{ "pointer": "#/tier", "detail": "unknown tier 'ultra'" }],
}
```

Rules:

- `type` is a stable project-owned URI and is never resolved at runtime.
- `status` in the body always equals the HTTP status code.
- `detail` never contains secrets, bearer tokens, connection strings, keys, PEM material,
  or stack traces.
- Unhandled exceptions map to a generic `internal` problem plus the `trace_id` for
  correlation.

Frontend clients normalise every non-2xx into `ApiProblemError` (or its transport
subclass), never a raw parsing exception, and preserve the real HTTP status when a body is
not RFC 9457 conforming.

## Health and readiness

| Route                | Purpose                 | Dependency I/O                                         | Success                                                                                | Failure                                                           |
| :------------------- | :---------------------- | :----------------------------------------------------- | :------------------------------------------------------------------------------------- | :---------------------------------------------------------------- |
| `GET /health`        | Liveness                | none                                                   | `200 {"status":"ok","version":"…","commit":"…"}`, including during a dependency outage | only when the process is dead or wedged                           |
| `GET /health/ready`  | Readiness               | PostgreSQL `SELECT 1` + Redis `PING`, 2 s timeout each | `200 {"status":"ready","checks":{"postgres":"ok","redis":"ok"}}`                       | RFC 9457 `503`, one `errors[]` item per failed or timed-out check |
| `GET /api/v1/health` | Versioned liveness echo | none                                                   | `200`                                                                                  | process-level failure only                                        |

`/health` is the container liveness check. `/health/ready` is the gate polled by
`scripts/dev-up.sh` after startup.

## MCP Gateway

| Route                     | Method | Notes                                                                                                                                                 |
| :------------------------ | :----- | :---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/api/v1/mcp`             | `POST` | Stateless gateway entry. Routing comes from the `Mcp-Method` and `Mcp-Name` headers only, never the body, and only after bearer verification succeeds |
| `/api/v1/mcp/servers`     | `GET`  | Registered MCP servers, OPA-filtered                                                                                                                  |
| `/api/v1/mcp/apps/{name}` | `GET`  | MCP Apps descriptor `{name, title, entry_url, capabilities, csp}`                                                                                     |

`tools/list` order: verify bearer/OIDC → route from headers → Redis TTL cache or upstream
list → OPA filter on every response (cache hit or miss) → return. Only the unfiltered
upstream list is cached. A Redis failure is treated as a cache miss; an OPA failure returns
an empty allowed set.

`tools/call` order: verify bearer/OIDC → route from headers → parse the called tool →
resolve tool metadata locally or from an already-valid cache entry with no upstream I/O →
OPA authorise → invoke upstream only on allow. Invalid bearer, malformed call, unresolved
metadata, unknown tool, policy denial, and policy error all return before any upstream
operation.

Status codes: `400` for missing routing headers, `401` for token failures, `403` for policy
denial, `404` for an unknown server or task, `504` for an upstream timeout — all as RFC 9457
problems.

### Tasks Extension

Task states are `submitted`, `working`, `input_required`, `completed`, `failed`,
`cancelled`. Terminal states absorb further transitions, and `tasks/cancel` on a terminal
task returns that state with `200` — cancellation is idempotent. Records live in Redis so
any replica can serve `tasks/get`; concurrent updates use compare-and-set so only one
writer wins.

### MCP Apps hosting

The host page sets
`Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'`
and the iframe carries `sandbox="allow-scripts allow-forms"` without `allow-same-origin`.
The parent↔app channel is `postMessage` with the envelope `{v: 1, type, requestId, payload}`
and the parent drops messages whose origin does not match the descriptor origin. Phase 0
ships one descriptor, for the agent's `agent.health` tool.

## Model routing

| Route                 | Method | Notes                                                                                                                    |
| :-------------------- | :----- | :----------------------------------------------------------------------------------------------------------------------- |
| `/api/v1/ai/tiers`    | `GET`  | The six tiers with protocol, availability reason, and circuit-breaker state                                              |
| `/api/v1/ai/complete` | `POST` | Fixed order: OIDC verify → require `claims.sub` → Redis token-bucket limiter → semantic cache → registry/router/provider |

Before admission completes, no semantic-cache or provider operation runs. Invalid bearer
returns `401`; a Redis or limiter script failure fails closed with `503`; an exhausted
bucket returns `429` with an integer `Retry-After` header. Cascade exhaustion after
admission is an ordinary `200` routing outcome reporting `EXHAUSTED`, not an error.

## Plan analysis

| Route                   | Method | Notes                                                                                                                                                                                                            |
| :---------------------- | :----- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/api/v1/analysis/plan` | `POST` | Deterministic analysis of an OpenTofu plan JSON document: findings, blast radius, verdict (`allow`/`warn`/`block`), and the approval decision (`AUTO_OK`/`REQUIRES_APPROVAL`/`BLOCKED`). No LLM call is involved |

Malformed plan documents return RFC 9457 `422` with JSON-pointer field detail.

## Streaming

What takes longer is sent as server-sent events: `status`, `token`, `progress`, `log`, `validation`, `complete` and `error`. A stream
ends with `complete` or `error`. Closing it stops nothing: the work goes on, and its result can be read afterwards.

An agent and the backend speak JSON-RPC 2.0 over a WebSocket that the agent opens.

<!-- BEGIN GENERATED ENDPOINTS -->

<!-- Generated by scripts/dump-openapi.py from the live app. Do not edit by hand:
     `python scripts/dump-openapi.py --check` fails the build when this drifts. -->

The application publishes **219 operations across 186 paths**.

### `agents`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/agents/connection-info` | What an agent needs in order to connect to this backend | principal |
| `GET` | `/api/v1/agents/devices` | List paired agent devices | principal |
| `GET` | `/api/v1/agents/devices/{device_id}` | Read one agent device | principal |
| `GET` | `/api/v1/agents/installations` | Discover registered and local agent installations | principal |
| `POST` | `/api/v1/agents/pair/exchange` | Exchange a pairing code for device credentials (public) | public |
| `POST` | `/api/v1/agents/pairing-codes` | Issue a single-use pairing code for a project | principal |
| `POST` | `/api/v1/agents/self/abandon` | Surrender the calling device (agent, authenticated by its own device token) | public |
| `POST` | `/api/v1/agents/uninstall` | Safely uninstall, disconnect, and revoke agent installations | principal |
| `DELETE` | `/api/v1/agents/{device_id}` | Revoke a device | principal |
| `GET` | `/api/v1/projects/{project_id}/computer` | Your computer that works for another project | principal |
| `POST` | `/api/v1/projects/{project_id}/computer` | Let your connected computer work for this project from now on | principal |

### `ai`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `POST` | `/api/v1/ai/complete` | Complete | principal |
| `GET` | `/api/v1/ai/credentials` | List Provider Credentials | principal |
| `PUT` | `/api/v1/ai/credentials/{key_ref}` | Set Provider Credential | principal |
| `DELETE` | `/api/v1/ai/credentials/{key_ref}` | Delete Provider Credential | principal |
| `GET` | `/api/v1/ai/endpoints/custom` | List Custom Endpoints | principal |
| `PUT` | `/api/v1/ai/endpoints/custom/{endpoint_id}` | Upsert Custom Endpoint | principal |
| `DELETE` | `/api/v1/ai/endpoints/custom/{endpoint_id}` | Delete Custom Endpoint | principal |
| `POST` | `/api/v1/ai/endpoints/probe` | Probe Arbitrary Endpoint | principal |
| `POST` | `/api/v1/ai/endpoints/{endpoint_id}/test` | Test Endpoint Connection | principal |
| `GET` | `/api/v1/ai/limits` | Which models have used up what their key allows | principal |
| `GET` | `/api/v1/ai/tiers` | List Tiers | principal |

### `analysis`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/analysis/codebase/{project_id}/chunks/{chunk_id}` | Get Chunk Details | principal |
| `POST` | `/api/v1/analysis/codebase/{project_id}/index` | Persist an agent scan report into the codebase index | principal |
| `GET` | `/api/v1/analysis/codebase/{project_id}/secrets` | Secret Scan Summary | principal |
| `GET` | `/api/v1/analysis/codebase/{project_id}/status` | Get Codebase Status | principal |
| `GET` | `/api/v1/analysis/codebase/{project_id}/symbols` | Query Symbols | principal |
| `POST` | `/api/v1/analysis/plan` | Analyse Plan | principal |

### `approvals`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/approvals` | List change sets awaiting or past decision | principal |
| `GET` | `/api/v1/approvals/{change_set_id}` | Read one change set and its diff | principal |
| `POST` | `/api/v1/approvals/{change_set_id}/approve` | Approve a pending change set | principal |
| `POST` | `/api/v1/approvals/{change_set_id}/deliver` | Deliver an approved change set to the agent | principal |
| `POST` | `/api/v1/approvals/{change_set_id}/reject` | Reject a pending change set | principal |
| `POST` | `/api/v1/approvals/{change_set_id}/revert` | Revert an applied change set | principal |

### `argocd`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `POST` | `/api/v1/argocd/webhook` | Record a repository change (does NOT sync) | public |
| `POST` | `/api/v1/projects/{project_id}/argocd/sync` | Sync one ArgoCD Application | principal |

### `audit`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/audit/events` | Query audit records | principal |
| `GET` | `/api/v1/audit/verify` | Verify the audit hash chain | principal |

### `auth`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/auth/callback` | Callback | public |
| `POST` | `/api/v1/auth/callback` | Callback | public |
| `GET` | `/api/v1/auth/login` | Login | public |
| `POST` | `/api/v1/auth/login` | Login | public |
| `GET` | `/api/v1/auth/logout` | Logout | public |
| `POST` | `/api/v1/auth/logout` | Logout | public |
| `POST` | `/api/v1/auth/refresh` | Refresh | public |

### `autonomous-deploy`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `POST` | `/api/v1/projects/{project_id}/autonomous-deploy` | Create or retrieve an autonomous deployment run (idempotent) | principal |
| `GET` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}` | Get authoritative run snapshot and stages | principal |
| `POST` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/cancel` | Request cooperative cancellation of an autonomous deployment run | principal |
| `GET` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/events` | What happens in a run, from the beginning or from `since_event_seq` on, as it happens | principal |
| `GET` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/logs` | Cursor-paginated log retrieval strictly ordered by monotonic log_seq ASC | principal |
| `POST` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/reconcile` | Reconcile an existing cloud deployment stage (e.g. Vercel) and verify without redeploying | principal |
| `POST` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/retry` | Create a new immutable attempt for a failed or rolled-back run | principal |
| `POST` | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/start` | Initiate execution of a pending autonomous deployment run | principal |

### `cloud`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/cloud/accounts` | The cloud accounts you may deploy to | principal |
| `GET` | `/api/v1/cloud/accounts/{account_id}` | One account with everything that is in it | principal |
| `PATCH` | `/api/v1/cloud/accounts/{account_id}` | Rename an account or change its usual region | principal |
| `DELETE` | `/api/v1/cloud/accounts/{account_id}` | Forget an account | principal |
| `POST` | `/api/v1/projects/{project_id}/cloud/accounts` | Connect a cloud account | principal |
| `POST` | `/api/v1/projects/{project_id}/cloud/accounts/{account_id}/look` | Look at an account again | principal |
| `POST` | `/api/v1/projects/{project_id}/cloud/accounts/{account_id}/prepare` | Make the bucket for the state | principal |
| `GET` | `/api/v1/projects/{project_id}/cloud/actions/{change_set_id}` | How an action on the agent's computer or in the account went | principal |
| `GET` | `/api/v1/projects/{project_id}/cloud/computer` | What the agent's computer has for deploying to a cloud | principal |
| `POST` | `/api/v1/projects/{project_id}/cloud/computer/opentofu` | Install OpenTofu for the agent's own use | principal |
| `GET` | `/api/v1/projects/{project_id}/cloud/places` | Which account and region each environment runs in | principal |
| `PUT` | `/api/v1/projects/{project_id}/cloud/places/{environment_id}` | Say in which account and region an environment runs | principal |
| `POST` | `/api/v1/projects/{project_id}/cloud/sign-in` | Open the AWS sign-in on the agent's computer | principal |

### `commands`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/commands/catalogue` | Read Catalogue | principal |
| `POST` | `/api/v1/commands/execute` | Execute | principal |
| `GET` | `/api/v1/commands/history` | History | principal |
| `POST` | `/api/v1/commands/interpret` | Interpret | principal |

### `deployments`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/deployments` | What runs in every environment of every project | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments` | List Deployments | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments` | Request Deployment | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/detected-manifests` | Get Detected Manifests | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/rollback-target` | Rollback Target | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/{deployment_id}` | Read Deployment | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/actions` | Restart, pause or resume a deployment | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/apply` | Say yes to a plan that was worked out | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/events` | Everything that was done with a deployment | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/forget` | Leave something that does not run out of the list | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/go-back` | Run the version of an earlier deployment again | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/log` | What a part has written lately | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/logs` | Live deployment output as SSE `log` events | principal |
| `GET` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/now` | How a deployment is doing now | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/take-down` | Remove everything a deployment has made | principal |
| `POST` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/turn-down` | Say no to a plan that was worked out | principal |
| `POST` | `/projects/{project_id}/pipelines/deployment` | Start the durable deployment pipeline | principal |
| `POST` | `/projects/{project_id}/pipelines/deployment/release` | Release a gated pipeline step (does not replace the environment's own approval) | principal |

### `engineer`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `POST` | `/api/v1/engineer/ask` | Ask the engineer about this project | principal |
| `GET` | `/api/v1/engineer/jobs` | What the engineer has done and is doing for you | principal |
| `POST` | `/api/v1/engineer/jobs/{job_id}/go` | Say what was done, and hear what comes next | principal |
| `POST` | `/api/v1/engineer/jobs/{job_id}/solve` | Find out why a step failed, and change the steps | principal |
| `POST` | `/api/v1/engineer/observe` | A remark on what the user just did, when it deserves one | principal |
| `POST` | `/api/v1/engineer/rule` | Write a rule for changes from what it should do, tried on examples | principal |
| `GET` | `/api/v1/plans/{plan_id}` | One plan | principal |
| `PUT` | `/api/v1/plans/{plan_id}/answers` | Decide, or let the engineer decide | principal |
| `GET` | `/api/v1/plans/{plan_id}/check` | What would stop this plan, before anything is started | principal |
| `POST` | `/api/v1/plans/{plan_id}/consult` | The engineer reads the project and asks what has to be decided | principal |
| `POST` | `/api/v1/plans/{plan_id}/files` | The engineer chooses the files the decisions need | principal |
| `PUT` | `/api/v1/plans/{plan_id}/files` | Keep, drop and adjust the files | principal |
| `PUT` | `/api/v1/plans/{plan_id}/ideas` | Choose which of the engineer's ideas are carried out | principal |
| `POST` | `/api/v1/plans/{plan_id}/prompt` | Write the prompt from the score, the project and the choices | principal |
| `PUT` | `/api/v1/plans/{plan_id}/prompt` | Edit the prompt; the files it names are the files that are written | principal |
| `PUT` | `/api/v1/plans/{plan_id}/values` | Say that it starts without some of the values the plan asks for | principal |
| `POST` | `/api/v1/projects/{project_id}/fix` | Diagnose a failed deployment from its exact error | principal |
| `POST` | `/api/v1/projects/{project_id}/improve` | Say what should be different about a deployment, or ask what the engineer would do about it | principal |
| `GET` | `/api/v1/projects/{project_id}/plans` | This project's plans, newest first | principal |
| `POST` | `/api/v1/projects/{project_id}/plans` | Start a deployment plan from the readiness score | principal |

### `environments`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/projects/{project_id}/environments` | List Environments | principal |
| `POST` | `/api/v1/projects/{project_id}/environments` | Create Environment | principal |
| `PATCH` | `/api/v1/projects/{project_id}/environments/{environment_id}` | Update Environment | principal |
| `DELETE` | `/api/v1/projects/{project_id}/environments/{environment_id}` | Delete Environment | principal |
| `GET` | `/api/v1/projects/{project_id}/environments/{environment_id}/promotion` | Promotion | principal |
| `GET` | `/api/v1/projects/{project_id}/environments/{environment_id}/variables` | List Variables | principal |
| `PUT` | `/api/v1/projects/{project_id}/environments/{environment_id}/variables` | Set Variable | principal |

### `generation`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/generation/models` | The models a plan may be made with | principal |
| `POST` | `/api/v1/generation/runs` | Write the files of an approved plan, streaming progress as SSE | principal |
| `GET` | `/api/v1/generation/runs/{run_id}` | Read one generation run and the prompt it was given | principal |

### `host-operations`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `POST` | `/api/v1/projects/{project_id}/devtools/run` | Run the project's own tests, linters, build, compose stack or migrations | principal |
| `POST` | `/api/v1/projects/{project_id}/docker/containers/actions` | Start, stop, restart or remove one container (through the chokepoint) | principal |
| `GET` | `/api/v1/projects/{project_id}/docker/containers/{container}/logs` | One container's recent output | principal |
| `POST` | `/api/v1/projects/{project_id}/docker/images/actions` | Build, push, pull or remove one image (through the chokepoint) | principal |
| `GET` | `/api/v1/projects/{project_id}/docker/inventory` | Containers, images, volumes and networks on the agent's host | principal |
| `GET` | `/api/v1/projects/{project_id}/kubernetes/inventory` | Namespaces, nodes, pods, workloads, services and config | principal |
| `GET` | `/api/v1/projects/{project_id}/kubernetes/namespaces/{namespace}/pods/{pod}` | One pod's logs AND its events | principal |
| `GET` | `/api/v1/projects/{project_id}/kubernetes/namespaces/{namespace}/rollouts/{rollout}` | One Argo Rollout's progress: weight, step, replicas and analysis verdicts | principal |
| `POST` | `/api/v1/projects/{project_id}/kubernetes/workloads/actions` | Scale, restart or roll back one workload (through the chokepoint) | principal |

### `incidents`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/incidents/{incident_id}` | Read Incident | principal |
| `POST` | `/api/v1/incidents/{incident_id}/resolve` | Say that an incident is over | principal |
| `GET` | `/api/v1/projects/{project_id}/incidents` | List Incidents | principal |

### `integrations`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/integrations/cloudflare` | Whether a Cloudflare account is connected | principal |
| `DELETE` | `/api/v1/integrations/cloudflare` | Forget the Cloudflare account | principal |
| `PUT` | `/api/v1/integrations/cloudflare/token` | Connect a Cloudflare account | principal |
| `GET` | `/api/v1/integrations/github` | Whether this user has linked GitHub | principal |
| `DELETE` | `/api/v1/integrations/github` | Disconnect and revoke | principal |
| `GET` | `/api/v1/integrations/github/callback` | Finish linking a GitHub account (browser redirect target) | public |
| `POST` | `/api/v1/integrations/github/connect` | Begin linking a GitHub account | principal |
| `GET` | `/api/v1/integrations/github/repositories` | The repositories this user's linked account can reach | principal |
| `POST` | `/api/v1/integrations/github/repositories` | Create a new GitHub repository for this user | principal |
| `GET` | `/api/v1/integrations/github/repositories/check-availability` | Check if a repository name is available under the linked account | principal |
| `GET` | `/api/v1/integrations/github/repositories/{owner}/{repo}/branches` | The branches and permissions for a specific GitHub repository | principal |
| `PUT` | `/api/v1/integrations/github/token` | Link a GitHub account with a token, without leaving ForgeOps | principal |
| `GET` | `/api/v1/integrations/vercel` | Get current user's Vercel integration status | principal |
| `DELETE` | `/api/v1/integrations/vercel` | Disconnect Vercel account | principal |
| `POST` | `/api/v1/integrations/vercel/test` | Test current Vercel connection | principal |
| `PUT` | `/api/v1/integrations/vercel/token` | Link a Vercel account with a personal access token | principal |

### `knowledge`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/knowledge/topics` | List Topics | principal |
| `POST` | `/api/v1/projects/{project_id}/knowledge/ask` | Ask | principal |

### `learning`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `PATCH` | `/api/v1/learning/preferences/{preference_id}` | Correct Preference | principal |
| `DELETE` | `/api/v1/learning/preferences/{preference_id}` | Forget Preference | principal |
| `POST` | `/api/v1/projects/{project_id}/learning/feedback` | Record Feedback | principal |
| `GET` | `/api/v1/projects/{project_id}/learning/history` | Read History | principal |
| `GET` | `/api/v1/projects/{project_id}/learning/preferences` | List Preferences | principal |
| `POST` | `/api/v1/projects/{project_id}/learning/preferences` | State Preference | principal |
| `POST` | `/api/v1/projects/{project_id}/learning/reflect` | Run Reflection | principal |
| `GET` | `/api/v1/projects/{project_id}/learning/skill-file` | Read Skill File | principal |
| `POST` | `/api/v1/projects/{project_id}/learning/turns` | Record Turn | principal |

### `lessons`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/lessons` | What was learned from repairs that worked, and whether it helps | principal |
| `PATCH` | `/api/v1/lessons/{lesson_id}` | Switch a lesson off or on | principal |
| `DELETE` | `/api/v1/lessons/{lesson_id}` | Forget a lesson | principal |
| `POST` | `/api/v1/lessons/{lesson_id}/rule` | Agree to hold new files against a lesson, or refuse | principal |

### `live`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/live` | What changes, as it happens | principal |

### `mcp`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `POST` | `/api/v1/mcp` | Mcp Ingress | principal |
| `GET` | `/api/v1/mcp/apps/{name}` | Get App Descriptor | principal |
| `GET` | `/api/v1/mcp/apps/{name}/host` | Get App Host Page | principal |
| `GET` | `/api/v1/mcp/servers` | List Servers | principal |

### `monitoring`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/monitoring/queries` | List Queries | principal |
| `POST` | `/api/v1/monitoring/query` | Run Query | principal |
| `GET` | `/api/v1/monitoring/readiness` | Monitoring Readiness | principal |

### `notifications`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/projects/{project_id}/notifications` | This project's notifications, newest first | principal |
| `GET` | `/api/v1/projects/{project_id}/notifications/preferences` | This user's channel preferences for this project | principal |
| `PUT` | `/api/v1/projects/{project_id}/notifications/preferences` | Set one channel-and-kind preference | principal |
| `POST` | `/api/v1/projects/{project_id}/notifications/{notification_id}/read` | Mark one notification read | principal |

### `policies`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/policies` | List the caller's stored policies | principal |
| `POST` | `/api/v1/policies` | Create Policy | principal |
| `GET` | `/api/v1/policies/active-bundle` | Which policy bundle is active for a project | principal |
| `GET` | `/api/v1/policies/changes` | What a rule can be asked about, in words | principal |
| `POST` | `/api/v1/policies/publish` | Publish ForgeOps' own rules to the agents | principal |
| `POST` | `/api/v1/policies/try` | Ask a rule about examples, without keeping it | principal |
| `GET` | `/api/v1/policies/{policy_id}` | Get Policy | principal |
| `PATCH` | `/api/v1/policies/{policy_id}` | Update Policy | principal |
| `DELETE` | `/api/v1/policies/{policy_id}` | Delete Policy | principal |

### `projects`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/projects` | List the caller's projects | principal |
| `POST` | `/api/v1/projects` | Create a project | principal |
| `POST` | `/api/v1/projects/from-github` | Create a project from a repository on the caller's linked GitHub account | principal |
| `POST` | `/api/v1/projects/import/github` | Import a GitHub repository as a project | principal |
| `GET` | `/api/v1/projects/tags` | Every tag in use in this tenant | principal |
| `GET` | `/api/v1/projects/{project_id}` | Read one project | principal |
| `DELETE` | `/api/v1/projects/{project_id}` | Delete a project and its dependent rows | principal |
| `GET` | `/api/v1/projects/{project_id}/activity` | Project activity | principal |
| `POST` | `/api/v1/projects/{project_id}/archive` | Archive a project (soft) | principal |
| `POST` | `/api/v1/projects/{project_id}/clone` | Clone the project's GitHub repository onto the paired agent's machine | principal |
| `PUT` | `/api/v1/projects/{project_id}/favourite` | Mark as this caller's favourite | principal |
| `DELETE` | `/api/v1/projects/{project_id}/favourite` | Unstar | principal |
| `GET` | `/api/v1/projects/{project_id}/readiness` | Readiness score | principal |
| `PUT` | `/api/v1/projects/{project_id}/repository` | Fill a project whose folder is empty with a repository from the caller's GitHub account | principal |
| `POST` | `/api/v1/projects/{project_id}/scan` | Trigger an agent codebase scan for this project | principal |
| `GET` | `/api/v1/projects/{project_id}/source` | Where the project's files are | principal |
| `POST` | `/api/v1/projects/{project_id}/source` | Get the project if need be, and read it | principal |
| `PUT` | `/api/v1/projects/{project_id}/tags` | Add a tag to a project | principal |
| `DELETE` | `/api/v1/projects/{project_id}/tags/{tag}` | Remove a tag | principal |
| `POST` | `/api/v1/projects/{project_id}/unarchive` | Restore an archived project | principal |

### `releases`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/projects/{project_id}/releases/diff` | Diff between two deployments | principal |
| `POST` | `/api/v1/projects/{project_id}/releases/promote` | Promote an environment's stable state to the next | principal |
| `POST` | `/api/v1/projects/{project_id}/releases/rollback` | Roll an environment back to a stable deployment | principal |
| `GET` | `/api/v1/projects/{project_id}/releases/timeline` | Deployment history with version metadata | principal |

### `secrets`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/secrets` | A project's secrets, without their values | principal |
| `POST` | `/api/v1/secrets` | Store a secret, or replace its value | principal |
| `PATCH` | `/api/v1/secrets/{secret_id}` | Replace a secret's value | principal |
| `DELETE` | `/api/v1/secrets/{secret_id}` | Delete a secret | principal |

### `self-healing`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/healing/remedies` | List Remedies | principal |
| `POST` | `/api/v1/incidents/{incident_id}/heal` | Heal | principal |
| `POST` | `/api/v1/incidents/{incident_id}/heal/propose` | Propose | principal |
| `GET` | `/api/v1/incidents/{incident_id}/healing` | Healing Log | principal |
| `GET` | `/api/v1/incidents/{incident_id}/postmortem` | Read Postmortems | principal |
| `POST` | `/api/v1/incidents/{incident_id}/postmortem` | Write Postmortem | principal |

### `untagged`

| Method | Path | Summary | Auth |
| --- | --- | --- | --- |
| `GET` | `/api/v1/health` | Api V1 Health | public |
| `GET` | `/health` | Health | public |
| `GET` | `/health/ready` | Health Ready | public |

<!-- END GENERATED ENDPOINTS -->
