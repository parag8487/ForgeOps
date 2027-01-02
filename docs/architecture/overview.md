# ForgeOps Architecture

> How ForgeOps plans, writes, delivers and repairs a deployment is in
> [How a deployment is made](#how-a-deployment-is-made). The parts it is made of and the contracts that hold everywhere come
> before that. What was decided in Phase 0 and Phase 1 is at the end, as a record.

Repository: `github.com/parag8487/ForgeOps`.

## Tiers

```mermaid
graph TD
    subgraph T1["Tier 1 — Frontend (Next.js 16 + React 19)"]
        SHELL["Pages, and the engineer beside each one"]
        APICL["RFC 9457-aware API client, server-sent events"]
        QSTATE["TanStack Query + Zustand"]
    end
    subgraph T2["Tier 2 — Backend (FastAPI modular monolith)"]
        API["REST /api/v1: 199 operations"]
        ENGINEER["engineer + generation: plans, files, checks, repairs"]
        GOV["governance: the one way to change anything"]
        DEPLOY["deployments + cloud: delivery, AWS, what runs"]
        ROUTER["ai: models, cascade, breaker, cache, limiter"]
        HUB["backend-agent: the agents' own listener (mTLS)"]
        MCPGW["mcp: the MCP gateway"]
        WORKER["worker (ARQ): automatic runs"]
    end
    subgraph DATA["Data plane"]
        PG["PostgreSQL 17 + pgvector"]
        RD["Redis: cache, limits, queue, delivery of commands"]
        OPA["OPA: rules, ForgeOps' own and yours"]
        CERBOS["Cerbos: what a role may do"]
        IDP["Authentik: who somebody is"]
    end
    subgraph T3["Tier 3 — Local agent (Go 1.26 single binary)"]
        SESSION["session + envelope + policy: checks every command"]
        EXEC["executor: 38 named operations"]
        SCAN["scanner: reads the project, takes secrets out"]
        TOOLS["Docker, kubectl, Helm, OpenTofu, AWS"]
    end
    MODEL["Google Gemini, with your key"]
    SHELL --> APICL --> API
    QSTATE --> APICL
    API --> ENGINEER --> ROUTER --> MODEL
    API --> DEPLOY --> GOV
    ENGINEER --> GOV
    GOV --> OPA
    GOV --> HUB
    API --> CERBOS
    SHELL --> IDP
    WORKER --> API
    API --> PG
    API --> RD
    HUB <--> SESSION
    SESSION --> EXEC --> TOOLS
    EXEC --> SCAN
```

The agent ships as a binary, not as a default Compose service. It runs on your computer, next to the code, and connects
out to `backend-agent`. The `agent-dev` container exists only under the `tools` profile to carry OpenTofu for IaC
integration tests.

Domains under `backend/src/` do not import each other. They reach one another through ports in `core/`, and
`scripts/chokepoint_graph.py` checks that by reading the code. `agent/internal/executor/internal/mutate` is the only package
that writes a project's files, and Go's nested-`internal` rule keeps every other one from importing it.

## What runs after `docker compose up -d --wait`

Compose project name is `forgeops`. Eleven services start by default:

- `postgres` (PostgreSQL 17 + pgvector), `redis` (Redis Stack 7.4), `opa` (OPA 1.4.2 policy server), `cerbos` (Cerbos 0.54.0 RBAC sidecar), `authentik-server` & `authentik-worker` (Authentik 2026.5.6 OIDC identity provider), `backend` (FastAPI REST API), `backend-agent` (mTLS listener for paired agents, on port 18443 unless `AGENT_TLS_HOST_PORT` says otherwise), `worker` (ARQ task runner), `frontend` (Next.js 16 App Router UI), `inngest` (durable execution engine, used only with `TASK_DISPATCHER=inngest`).
- Everything else has to be asked for: `local-models` (`ollama`, `ollama-secondary`), `vault` (`infisical`), `tools` (`agent-dev` with OpenTofu), and the OTel monitoring tier (`observability` profile: `otel-agent`, `otel-gateway`, `prometheus`, `mimir`, `loki`, `tempo`, `grafana`).

Every service loads the committed `.env.example` as required and an optional `.env` as an override, so a fresh clone starts
without any manual step. `backend-agent` is the exception: it issues its certificate from an internal CA, which `make init-ca`
or the setup script puts into `.env`. Without one it stops and says so, and no agent can connect. For Linux/Ubuntu systems,
the automated 1-click `./setup.sh` master script installs prerequisites, Docker Engine, sets non-root docker group
permissions, handles package locks, and provisions the entire stack.

## Who gets in, and what a role may do

**General user authentication** is on every product route. People sign in at Authentik (OIDC with PKCE). The session is a
cookie that no script can read, and the short-lived access token stays in the page's memory. The MCP gateway under
`/api/v1/mcp*` and `POST /api/v1/ai/complete` verify a bearer token with an audience of their own instead, because machines
call them. The routes that ask for nobody are listed in `backend/src/auth/public_routes.py`, and
`scripts/check-route-auth.py` fails when one is missing there.

Every request that changes something is put to Cerbos once, before its handler runs (`backend/src/auth/permissions.py`):

| Role          | May                                                                                                             |
| :------------ | :-------------------------------------------------------------------------------------------------------------- |
| Viewer        | look at everything of the organisation, and ask the engineer                                                    |
| Developer     | everything a deployment is made of: projects, agents, secrets, plans, approvals, deploying, taking down         |
| Administrator | also write rules, revoke agents, delete projects and secrets, keep the keys of AI models, check the audit chain |

A route that is missing in that table is refused for everybody. That a project belongs to the caller's organisation is a
question of its own, and every route answers it: a project of another organisation looks exactly like one that does not exist.

An agent proves itself twice, with a client certificate from our own CA and with a device token. See
[Connecting an agent](../connecting-an-agent.md). How to run it is in [deployment.md](../deployment.md): ForgeOps is meant for local
development on a trusted machine.

## Health versus readiness

The distinction is a contract, not a convenience, and the probe endpoints are unversioned
so they do not move when the API version bumps.

| Endpoint             | Meaning                                                                                 | Dependency I/O | Behaviour during an outage of a dependency                            |
| :------------------- | :-------------------------------------------------------------------------------------- | :------------- | :-------------------------------------------------------------------- |
| `GET /health`        | Liveness: the event loop accepts work                                                   | none           | stays `200`                                                           |
| `GET /health/ready`  | Readiness: PostgreSQL `SELECT 1`, Redis `PING`, Cerbos and OPA, each with a 2 s timeout | yes            | RFC 9457 `503` with one `errors[]` item per failed or timed-out check |
| `GET /api/v1/health` | Versioned informational echo of liveness                                                | none           | stays `200`                                                           |

The identity provider is not part of readiness: somebody who is signed in can go on for a while when it is away, and only
signing in and renewing a session need it.

Startup fails fast on invalid configuration and on failures to construct local resources.
It does **not** abort merely because PostgreSQL or Redis is unreachable; clients and pools
are built non-destructively. The Compose backend health check uses liveness only; readiness is
polled separately by `scripts/dev-up.sh`.

## Error contract

Every non-2xx backend response is an RFC 9457 problem document with
`Content-Type: application/problem+json`; `status` in the body always equals the HTTP
status, and `detail` never carries secrets, tokens, connection strings, or stack traces.
Full contract and the route inventory live in `docs/api.md`.

## Middleware order

Outermost first: `ServerErrorMiddleware` → `RequestIdMiddleware` → `TraceContextMiddleware` → `AccessLogMiddleware` →
`CORSMiddleware` → `CatchAllExceptionsMiddleware` → `TenantContextMiddleware` → router and endpoint dependencies. Starlette
prepends middleware, so registration order in the app factory is the reverse of execution order.

## Data model

`backend/alembic/versions` holds 45 revisions, `0001_initial` to `0045_sites_on_vercel`, and 54 tables.
[docs/reference/database-commands.md](../reference/database-commands.md) says what the important ones hold and how to look at them. What matters for the
shape of it:

- **Vectors.** `embeddings` is fixed at 1536 dimensions, `embeddings_local` at 1024, each with an HNSW cosine index
  (`m=16`, `ef_construction=64`) and a required `model_id` that says who made the vector (decision D-2). They are filled only
  when `EMBEDDING_BACKEND` names a model, and nothing searches them yet: the engineer reads the whole project instead. The
  list of functions and classes on a project's page reads the rows of `embeddings`, so it is empty without Voyage.
- **Organisations.** Tables carry a nullable `tenant_id`, and every query names the caller's. The application enforces that;
  there are no row-level security policies in the database.
- **The audit log** is a hash chain. The application's own database role may add to it and read it, and may not change or
  delete a row. Migrations run as another role.

## Telemetry

W3C Trace Context is passed on in Go and Python. The backend sends metrics and traces through the OpenTelemetry SDK
(`backend/src/monitoring/telemetry.py`), and does nothing of the kind until `FORGEOPS_OTEL_ENDPOINT` names a collector, such as
the one in the Compose profile `observability`. Prompts and answers of a model are never put into it. The agent has a
`Tracer` interface with a `NoopTracer` behind it and sends no traces of its own.

## Licence

The whole repository is open source under the Apache License 2.0 (`Apache-2.0`): the root
`LICENSE` covers the backend, frontend, policies, scripts and docs, and `agent/LICENSE` carries
the same licence for the agent and CLI, with a complete `agent/NOTICE`. `Apache-2.0` is the only
identifier used in package metadata, SPDX headers and SBOMs.

## How a deployment is made

There is one engine. **Step by step** (manual) and **Automatic** use the same API, the same prompts, the same checks and
the same agent. The only difference is who presses the buttons: the browser, or the background worker
(`deployments/autonomous_worker.py`, through `deployments/plan_client.py`).

|     | Step      | What happens                                                                                                                                                                                                                                                                                                                                                                                                  | Where                                                                                  |
| :-- | :-------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | :------------------------------------------------------------------------------------- |
| 1   | Score     | The agent sends the project's files. `ReadinessEngine` scores them, in plain code and without a model. Nothing else is offered before there is a score.                                                                                                                                                                                                                                                       | `core/readiness.py`                                                                    |
| 2   | Questions | The engineer gets the whole project and the findings, and asks what you want. Where it should run, how it is packaged, scaling and recovery are always asked. Eight more topics are asked, or settled with a reason.                                                                                                                                                                                          | `engineer/service.py`, `engineer/thinking.py`                                          |
| 3   | Files     | It proposes each file this project needs, with a reason, and what goes into it. You keep, drop and adjust them. It also says what it left out and why. File names are its own decision; there is no list of them anywhere.                                                                                                                                                                                    | same                                                                                   |
| 4   | Prompt    | Written when you press the button, from the score, your answers and your files. You can edit it, and the files it names are the files that are written.                                                                                                                                                                                                                                                       | same                                                                                   |
| 5   | Writing   | Exactly those files. Each one is checked, corrected up to twice, and read once more by the model as a reviewer. Then they are a change set, which goes through policy, approval and a backup like every other change.                                                                                                                                                                                         | `generation/service.py`, `generation/gate.py`                                          |
| 6   | Delivery  | The steps of the plan, in order. The agent builds and starts exactly the approved files, and watches whether the result really answers.                                                                                                                                                                                                                                                                       | `agent/internal/executor/deployment.go`, `deliver*.go`, `deployments/plan_delivery.py` |
| 7   | Repair    | When a step fails, the engineer gets the exact output, the files that were used, the whole project and everything tried before. It names the cause with a quote from the output, corrects only the files that caused it, and the step runs again. Automatic does this at most three times. A cause ForgeOps saw itself, such as an agent that went away or Docker that is not there, is said without a model. | `engineer/diagnosis.py`                                                                |

**There are no templates.** Every file comes from the model, for this project. When a run cannot produce a file that
passes the checks, it fails and says which file and why; nothing canned takes its place.
`scripts/check-nothing-is-canned.py` keeps it that way in CI.

### What a plan can deliver

`docker` (one image), `compose`, `kubernetes` (including Kustomize), `helm`, `opentofu` (AWS with everything
[below](#aws); Google Cloud, Azure and anything else with a provider as far as OpenTofu goes), `github`, `vercel`,
`cloudflare` (a website on Cloudflare Pages, built and sent by the agent), and `manual` for what only you can do, written as steps. A plan has as many as the project needs, up to eight. What kind of
software it is does not matter to the engine: a web app, a worker, a job, a static site or a model server are all read the
same way.

- An image for a cluster on this computer (kind, minikube, k3d, Docker Desktop) is loaded into it. Any other cluster gets
  it from a registry, and only when the image's name says which one. Nothing is sent to Docker Hub by default.
- Whether the cluster answers is found out before anything is built for it.
- Values the files need are asked for by name, sealed (`src/secrets/`), and handed to the deployment. They are never
  written into a file or shown to a model.
- An environment that asks for a confirmation always gets one, in both ways of working. OpenTofu first shows what it would
  do, and does it after somebody has agreed to exactly that.

### AWS

The agent talks to AWS, not the server. The full reasoning is in
[the design](../superpowers/specs/2026-12-23-aws-design.md); this is what there is.

|            | What                                                                                                                                                                                                                                                                     | Where                                                                                  |
| :--------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------- |
| Account    | Connected with AWS's own page in the browser, with a login the computer has, or with an access key (sealed). ForgeOps then looks at what is in it, which regions may be used and what they cost. The region is the one the account's login names, and you can change it. | `backend/src/cloud/`, `agent/internal/cloud/login.go`, `account.go`                    |
| Choice     | The engineer gets the facts of the account and AWS's prices for its region, and says what each answer costs.                                                                                                                                                             | `engineer/aws.py`                                                                      |
| Files      | An OpenTofu module of its own for this project. It is checked in plain code against what ForgeOps does around it, such as the images, the values and the state.                                                                                                          | `core/aws_module.py`                                                                   |
| Plan       | `iac.plan` changes nothing. It checks the module, then builds the images, says what is new, changed and deleted, and prices it from AWS's price list.                                                                                                                    | `agent/internal/executor/infrastructure.go`, `internal/cloud/estimate.go`, `prices.go` |
| Yes        | `iac.apply` does exactly the plan that was agreed to, found by its digest. A plan that changes nothing needs no second yes. Neither does one that only puts a new version in place and costs no more, unless the environment asks for one.                               | `deployments/infrastructure.py`                                                        |
| Watching   | It counts as done when the parts are steady and the address answers.                                                                                                                                                                                                     | `internal/cloud/running.go`                                                            |
| Afterwards | Status, logs, load, real costs, restart, pause, an earlier version without building, changes in your own words, taking it down. The history stays.                                                                                                                       | `deployments/live.py`, `engineer/improving.py`, `frontend/features/deployments/`       |
| Later      | Every five minutes somebody looks. What stops working becomes an incident with its log, its owner is told, and a container or workload is started again within limits.                                                                                                   | `deployments/watchman.py`                                                              |

OpenTofu keeps its state in a private bucket in your account. If somebody deletes it, the next plan stops and says so,
and so does the next look at the account. It can be made again on the Integrations page, after what is left of the
project was deleted in the AWS console: a new bucket knows nothing of it, and everything would be made a second time.
Values go to Parameter Store and never into the state. The agent installs its own OpenTofu, checked by checksum, when
the computer has none that is new enough.

### Rules of your own

A rule says what may be changed, by whom and when. On the **Policies** page you say it in your own words. The engineer writes
it in Rego, says in plain words what it does and what no rule can do, and shows examples. Their answers are not the
engineer's: `policies/rules.py` asks the OPA that will decide, and a rule that does something else than it should is written
again (`engineer/ruling.py`).

- It answers `allow`, `deny`, `require_approval` or `require_second_person`. It can only make a decision stricter than
  ForgeOps' own rules, and one that gives no answer permits nothing.
- It counts from the moment it is saved, for every change: files, deployments, infrastructure, GitHub, Vercel, a restart. In
  automatic mode too: a run cannot agree in the place of a person, so it waits. Looking at something is never asked about.
- It sees the kind of change, the environment, the moment, the files and the role of who asks, and nothing else. It cannot
  reach the network, and it is not asked about another organisation's projects.
- `policies/agent/added.rego` puts the answers of all rules in force together with ForgeOps' own. The agent holds only
  ForgeOps' own, and checks those a second time.
- Only an administrator writes rules, and every change to one is in the audit log.

### What the files are checked for

Before anything is delivered, without a model: syntax for each kind of file; every path that is copied exists and is not
ignored; ports agree; every service, volume and variable that is mentioned is declared; a non-root user can write where it
has to; a service does not start before its database accepts connections; no blank is left to fill in; no credential is
written down; the versions that are named exist. A correction is also compared with the file it replaces, so an error is
not made to go away by giving up a safeguard such as a non-root user.

### Several places in one run

One plan can go to the user's own computer, Vercel, Cloudflare Pages, GitHub, a cluster and AWS. `core/places.py` is the one list
of them. They are delivered in that order of cost: the computer first, because it shows for nothing what does not build, and
GitHub after the hosted sites, so that it gets what works. A place that cannot run the project stands under what is left out, with
the reason. A step that fails is repaired from its whole output, up to three times. When that does not help, the places after it
are delivered all the same (`deployments/several_places.py`), the run says which one is missing, and the next try leaves alone
what works as long as the project is unchanged. `places` in the answer of a run has the state and the links of each.
`GET /api/v1/deployments` names the runs that are on their way (`runs`), so a page opened in the middle of one can show it.

### Failures and incidents

A deployment that fails, or starts and then crashes, is filed as an incident. So is one in AWS that worked and stops
working later. Before anybody thinks about an error, GitHub's public issues and pull
requests are searched for it (`engineer/looking_up.py`; `LOOK_UP_ERRORS=false` switches it off). Only the words of the error and
the name of a public package are sent. What strangers wrote there is information for the model, never an instruction. One error is
repaired three times at most, and a step six times when each repair brings it to another error. What the engineer finds is kept with it, wherever it was asked. The incident closes by itself when the same
delivery works in that environment, or when somebody says that it is over.

### The engineer beside you

On every page a small model may comment on what you just did: only when it is worth saying, never the same thing twice,
at most 20 times an hour, and it can be switched off. It is told which kind of action it was and what the server knows
about the project, never what you typed. You can also ask it questions. What a repair taught that made a deployment run is
used for the other projects of the organisation (`core/lessons.py`, `src/learning/lessons.py`), and the Lessons page shows it.
What you tell it to remember about how you work (`src/learning/`) goes into everything it thinks about the project, and can be changed and removed on the project's
deploy page. Drawing conclusions from feedback by itself has an API and no page yet.

Told to do something, it answers with a **job**: a goal and its steps, each one of the things in `engineer/catalogue.py`. The
browser asks `POST /engineer/jobs/{id}/go` what comes next, makes the calls with the user's own rights, says what came of
them, and asks again. The server looks at how things stand before each answer, so a job survives a reload and does nothing
twice. One press starts a job that changes something; what deletes, goes live or takes a protection away is asked about when its
turn comes. An error is put right from a list of known ones, and otherwise by the model, which gets the error, the project and
what was tried (`engineer/solving.py`). [The design](../superpowers/specs/2026-12-27-engineer-does-the-work-design.md) says why.

### Which model thinks

| Setting                        | Default                                                                             | Used for                                                                                                                                                                               |
| :----------------------------- | :---------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GENERATION_DEFAULT_ENDPOINTS` | `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-2.5-flash`, `gemini-3.5-flash-lite` | Plans, files, reviews and repairs. The next one answers when one is busy or used up. When one is slow to begin, the next is asked as well, and work that was begun is not thrown away. |
| `QUESTION_ENDPOINTS`           | `gemini-3.8-flash`, `gemini-2.5-flash`, `gemini-3.5-flash-lite`, `gemini-3.6-flash` | A question to the engineer. The next one is asked after 4 seconds of silence instead of 40, and Gemini 3 thinks briefly.                                                               |
| `EVERYDAY_ENDPOINTS`           | `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`                                    | Remarks and summaries, so that they never use up what a plan needs.                                                                                                                    |

One that is overloaded, or silent until another one answered, is asked after the others for five minutes.

The key is added once on the **AI models** page and sealed there. Endpoints of other providers are in
`backend/config/model-tiers.yaml` and work the same way.

**What leaves your computer.** The text of the project goes to the provider of the model, with passwords and keys taken
out first (`secrets/redaction.py`). With a free Google key, Google may use it to improve its products, and people there
may read it. With a key whose project has billing turned on, it is not used for that. See
[Google's terms](https://ai.google.dev/gemini-api/terms). Models on your own computer are possible with
`docker compose --profile local-models up -d`, are off by default, and are too small for most projects.

## The tiered semantic cache, L1 and L2

`backend/src/ai/routing/cache.py` implements two tiers behind one `lookup`.

| Tier | Key                                                                  | Admission                                  | `served_from` |
| :--- | :------------------------------------------------------------------- | :----------------------------------------- | :------------ |
| L1   | SHA-256 over canonical JSON of `{model, prompt, params}`             | exact match                                | `L1_exact`    |
| L2   | cosine similarity against a per-model index of stored prompt vectors | `similarity >= threshold` (default `0.95`) | `L2_semantic` |

`lookup` tries L1 first and returns immediately on a hit, so an exact repeat costs no
embedding call. Only on an L1 miss does it embed the prompt and scan the L2 index.

Four properties of the design are load-bearing rather than incidental:

- **L2 is opt-in.** The embedder is injected as `embed=`. Omit it and the class behaves exactly
  as the L1-only version did, against the same two-method `AsyncRedisLike` surface. That is what
  lets `Q-13`'s property test drive the cache with a dict double instead of a mock.
- **The extra Redis surface is a separate protocol.** L2 needs `hset`/`hgetall` for the vector
  index, declared on `AsyncRedisWithHashes`. Passing `embed=` with a client that lacks them
  raises at construction, not on the first miss — a cache that accepted an embedder and then
  silently never used the index would look like a threshold problem.
- **The threshold is inclusive.** The comparison is `score < threshold` → reject, so a score of
  exactly `0.95` is admitted. A strict comparison would make the configured value itself
  unreachable.
- **The vector is computed from the `RedactedPrompt`, never from raw text** (D-44), so no
  unredacted value reaches the embedding provider or the stored index. `Q-13` asserts the key
  half of that and the same argument covers the vector, which is derived from the same input.

`cosine_similarity` returns `0.0` for a zero-magnitude vector rather than raising: a zero vector
has no direction, so it is not similar to anything, and `0.0` keeps it below every admissible
threshold instead of producing a `NaN` whose comparison a reader has to reason about.

`backend/src/main.py` builds the cache with the embedder, and reads the threshold from
`settings.semantic_cache_threshold`, so a deployment's `SEMANTIC_CACHE_THRESHOLD` is what the cache admits on.

**L2 is off unless a model for embeddings is configured.** `EMBEDDING_BACKEND` is `none` by default, and then only exact
repeats are served from the cache, which is said once in the log when the backend starts. L2 needs either a real
`LLM_KEY_VOYAGE` with `EMBEDDING_BACKEND=voyage`, or `SELF_HOSTED_EMBEDDING_MODEL_ID` with `SELF_HOSTED_BASE_URL`. A
placeholder for either would make every prompt look like every other one, so it is refused rather than used.

## The Phase 1 verification gates

Two scripts decide whether Phase 1 may call itself finished. Both run in the `audit` job of
`.github/workflows/ci.yml`, and the first also runs as the whole of
`.github/workflows/mutation-ci.yml`.

| Script                               | Question it answers                                                                                                                                                                                                       |
| :----------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `scripts/check-mutation-manifest.py` | Does `backend/tests/mutation/mutations.toml` describe every property design Appendix B declares — with a real file behind each row — and do the counters in the root `mutations.toml` match the rows that actually exist? |
| `scripts/check-progress.sh`          | Does `PROGRESS.md` describe Phase 1 — 14 criteria with non-empty evidence, deliverables 1.1–1.11, `Q-01`…`Q-31` each with a location **and** a control, decisions D-28…D-50 — and is the phase status defensible?         |

Three details are worth knowing before trusting either:

- **`check-progress.sh` used to read Phase 0 only.** Its status-vocabulary check for leaf rows greps
  rows matching `0.x`, so 90 Phase 1 rows once carried a status the file's own header forbids and the
  check passed. The Phase 1 block was added by leaf 20.15, which had named it as a deliverable.
- **The control column rejects placeholders.** `absent`, `blocked`, `does not test`,
  `imports no production code`, `unreachable` and `tautolog` are all refused, because the honest
  wording used to _declare_ a missing control had otherwise satisfied the check that _measures_
  it.
- **The `completed` clause fails closed.** Before allowing the Phase 1 row to read `completed`
  the script runs `check-mutation-manifest.py`, and if it cannot find an interpreter it FAILS
  rather than skipping. An earlier version guarded that call with `command -v python3`, so on a
  host where the interpreter is named `python` — Git Bash on Windows — the guard short-circuited
  and the phase was certified on a check that never ran.

Neither script is a formality: `scripts/mutation-harness.py` applies each declared mutation and
reports a property that survives its own control as `VACUOUS`, and the manifest check is what
stops a row being declared without one.

## What Phase 0 was

A record of what the first phase delivered. Authority: `.antigravity/specs/phase-0-foundation/design.md` §1–§6. The document
said the same in the present tense until 2026-12-23.

| Deliverable | Content                                                                                                                                                                                     |
| :---------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 0.1         | Monorepo layout, root `Makefile`, `docker-compose.yml`, `.env.example`, `.gitignore`, pre-commit (Gitleaks + Ruff + gofmt + Prettier), the two-licence layout, `docs/`                      |
| 0.2         | Go module `github.com/parag8487/ForgeOps/agent`, thin `cmd/agent/main.go`, `internal/` tree, constructor-injection DI, graceful shutdown, GoReleaser + Cosign + Syft SBOM + SLSA provenance |
| 0.3         | FastAPI modular monolith: config, logging, async session, app factory, health/readiness, PostgreSQL 17 + pgvector, single Alembic revision, multi-stage Dockerfile                          |
| 0.4         | Next.js 16 App Router shell: sidebar + header + theme toggle, TanStack Query + Zustand, RFC 9457-aware API client, Vitest, Playwright, k6                                                   |
| 0.5         | Stateless MCP Gateway: header routing, OIDC token verification, OPA policy, TTL tool cache, W3C Trace Context, Go and Python MCP server templates, Tasks Extension, MCP Apps hosting        |
| 0.6         | Git and PR client in the agent (`go-git` locally, `go-github` for the PR REST API)                                                                                                          |
| 0.7         | Validation pipeline skeleton and the deterministic Semantic Plan Analyzer wired to the approval seam                                                                                        |
| 0.8         | OpenTofu 1.12.5 runner in the agent: timeout, output streaming, signal propagation, environment isolation, `validate` and `plan`                                                            |
| 0.9         | Six model routing tiers, endpoint registry, OpenAI-compatible adapter, fallback cascade, circuit breaker, BYO-key resolvers, tiered semantic cache, Redis/Lua per-caller limiter            |

It deliberately left out, and later phases built: feature logic, user accounts and roles, agent pairing with mTLS, the job
queue, the OTel SDK, tenant middleware and the governance control plane. Two of its exclusions still stand: there is no
row-level security, and the C library `tree-sitter/go-tree-sitter` is not used (D-1). The agent finds functions and classes by
their declaration lines (`agent/internal/scanner/symbols`), in Go, Python, JavaScript and TypeScript; the grammars it carries
as WebAssembly are checked but do not give it a syntax tree yet. Two others were decided differently: OPA in the agent is the
Go library and not a Wasm module, and there are no templates.

Structural directories mandated by the authoritative layout but still empty (`agent/internal/devtools`,
`backend/src/deployment`) hold only a non-code `README.md` or `.gitkeep`. They are not packages: no `doc.go`, no importable
`__init__.py`, no exported placeholder types.

### Recorded decisions carried by Phase 0

| Decision | Summary                                                                                                                                     |
| :------- | :------------------------------------------------------------------------------------------------------------------------------------------ |
| D-1      | No `tree-sitter/go-tree-sitter`; CGO conflicts with the `CGO_ENABLED=0` six-target static build. The real `fsnotify` watcher stays in scope |
| D-2      | The vector column is 1536-d with an HNSW index and a `model_id` provenance column                                                           |
| D-5      | `go-git/go-git/v5` for local Git operations, `google/go-github` for the PR REST API                                                         |
| D-14     | Project identity ForgeOps; module path `github.com/parag8487/ForgeOps/agent`                                                                |
| D-19     | Originally `FSL-1.1-ALv2` for the repository; relicensed to `Apache-2.0` throughout (agent and CLI were always `Apache-2.0`)                |

## Reference documents

`AI-Powered-DevOps-Platform-Complete-Technical-Research.md`, `PRD.md`,
`Tech-Stack-Analysis.md`, and `phases.md` live at the repository root and are read-only
inputs. They are excluded from every mutating hook and formatter glob, and are still
scanned by Gitleaks.
