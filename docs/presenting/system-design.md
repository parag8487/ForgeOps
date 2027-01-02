# ForgeOps System Design and Architecture Specification

> Describes ForgeOps as it is on 2026-12-24.

---

## 1. Executive Architecture Summary & Topological Diagram

ForgeOps is a DevOps engineer that somebody runs themselves. The architecture separates the **control plane** (planning, rules, approvals, audit, the connection to the AI model) from the **execution plane** (the computer where the project is, and what can be reached from there).

It addresses the fundamental weakness of automation that is allowed to act: **a central server or an AI with a shell on somebody's machine can do anything.** ForgeOps gives neither of them one. The AI proposes files and never runs anything. The server signs commands from a fixed list. A small agent, which connects out and opens no port, checks each command and carries it out.

### 1.1 Master Architectural Topology Diagram

```
+=================================================================================================================+
| 1. BROWSER (host port 3000 with plain Compose, 13000 after the setup script)                                    |
|    Next.js 16, React 19, TanStack Query, Tailwind CSS                                                           |
|                                                                                                                 |
|   +--------------------------------+  +--------------------------------+  +--------------------------------+    |
|   | Plan and deliver               |  | What runs                      |  | Who decides                    |    |
|   | - score, questions, files      |  | - every deployment and its     |  | - approvals, policies          |    |
|   | - prompt, writing, delivery    |  |   costs, logs, history         |  | - vault, audit, agents         |    |
|   | - step by step or automatic    |  | - incidents, monitoring        |  | - the engineer beside you      |    |
|   +--------------------------------+  +--------------------------------+  +--------------------------------+    |
+=================================================================================================================+
        |  REST + server-sent events (loopback)           |  OIDC with PKCE
        v                                                 v
+=================================================================================================================+
| 2. CONTROL PLANE (Docker Compose, every port on 127.0.0.1)                                                      |
|                                                                                                                 |
|   +------------------------------------------------------+  +----------------------------------------------+    |
|   | A. IDENTITY AND ROLES                                |  | B. RULES                                     |    |
|   | Authentik 2026.5.6: who somebody is                  |  | OPA 1.4.2 (Rego)                             |    |
|   | Cerbos 0.54.0: what a role may do                    |  | - ForgeOps' own rules                        |    |
|   | - administrator, developer, viewer                   |  | - rules of the organisation                  |    |
|   | - asked for every request that changes something     |  | - rules of the MCP gateway                   |    |
|   +------------------------------------------------------+  +----------------------------------------------+    |
|                                                                                                                 |
|   +--------------------------------------------------------------------------------------------------------+    |
|   | C. BACKEND (FastAPI, Python 3.13): 217 operations on 185 paths                                         |    |
|   | engineer/      questions, files, prompt, diagnosis, improving, rules, remarks                          |    |
|   | generation/    writes and checks the files of a plan                                                   |    |
|   | governance/    the chokepoint: policy, blast radius, approval, audit, signed command                   |    |
|   | deployments/   deliveries, what runs, automatic runs, the watchman                                     |    |
|   | cloud/         AWS accounts and where an environment lives                                             |    |
|   | incidents/ monitoring/ audit/ secrets/ policies/ learning/ mcp/ ...                                    |    |
|   +--------------------------------------------------------------------------------------------------------+    |
|                                                                                                                 |
|   +-----------------------+  +--------------------------+  +-------------------------+  +--------------------+  |
|   | D. backend-agent      |  | E. worker (ARQ)          |  | F. PostgreSQL 17        |  | G. Redis 7.4       |  |
|   | The agents' listener  |  | Automatic runs, with a   |  | 55 tables, audit chain  |  | queue, commands,   |  |
|   | mTLS + device token   |  | lease and a fence token  |  | pgvector (optional)     |  | limits, caches     |  |
|   +-----------------------+  +--------------------------+  +-------------------------+  +--------------------+  |
+=================================================================================================================+
        |                              ^                             |                     |
        | the project's text,          | WebSocket over mTLS,        | GitHub API          | Vercel API
        | secrets taken out            | opened by the agent         v                     v
        v                              |
  Google Gemini (your key)             |  signed commands (HMAC-SHA256), results, logs

+=================================================================================================================+
| 3. YOUR COMPUTER                                                                                                |
|    forgeops-agent (Go 1.26, one static binary)                                                                  |
|                                                                                                                 |
|   +--------------------------------+  +--------------------------------+  +--------------------------------+    |
|   | Checks every command           |  | Reads and writes               |  | Carries out 38 operations      |    |
|   | - signature, number, nonce     |  | - scan, secrets redacted       |  | - docker, kubectl, helm        |    |
|   | - fresh for 5 minutes          |  | - files with a backup in       |  | - OpenTofu 1.12.5              |    |
|   | - ForgeOps' own rules again    |  |   .forgeops-rollback           |  | - AWS SDK, git                 |    |
|   +--------------------------------+  +--------------------------------+  +--------------------------------+    |
+=================================================================================================================+
                |                          |                              |
                v                          v                              v
        Docker on this computer     Kubernetes cluster             AWS account
```

---

### 1.2 Hop-by-Hop Request Walkthrough (Defense Presentation Guide)

When explaining this architecture to an evaluator, walk through the journey of one deployment across the hops:

1. **Hop 1: The page to the backend**
   - The owner presses a button on `/projects/{id}/deploy`. Both ways of working use the same routes: `/api/v1/projects/{project_id}/plans`, `/api/v1/plans/{plan_id}/…`, `/api/v1/generation/runs`, `/api/v1/projects/{project_id}/deployments`.
   - The request carries a short-lived access token, which the backend checks against Authentik's public keys. What takes longer is answered as a stream of server-sent events.

2. **Hop 2: May this person do it, and may this be done?**
   - Before the handler runs, `backend/src/auth/permissions.py` says what the request is about and Cerbos says whether the role may do it. A route that nobody listed there is refused.
   - A change then enters [`backend/src/governance/chokepoint.py`](../../backend/src/governance/chokepoint.py). OPA answers with one decision over ForgeOps' own rules and the organisation's: allow, deny, a person has to agree, or a second person has to.
   - The blast radius is computed from what is changed and how (section 1.3). Together with the environment's own setting it can only add caution.

3. **Hop 3: The model**
   - For questions, files, the prompt, the writing and a diagnosis, the backend builds a prompt from the project, takes secrets out once more, and asks Google Gemini with the owner's key.
   - Structured answers are checked against a contract and against the project. What does not fit goes back with the exact complaint.
   - When a better model is slow to begin, the next one is asked as well, and work that was begun is not thrown away.

4. **Hop 4: The signed command**
   - After the yes, the chokepoint writes the audit entry, keeps what is needed to undo the change, and signs an envelope: canonical JSON (RFC 8785), HMAC-SHA256 with a key of this one device, a number that only grows, a nonce and an expiry.
   - Values the deployment needs are opened from the sealed store for this command and nowhere else.

5. **Hop 5: The agent**
   - The command travels over the connection the agent opened to `backend-agent`, through a Redis stream per agent.
   - The agent checks in this order: the schema, freshness, the signature, the digest of the rules, the number, the nonce, that the operation is on its list, that an approval is named where one is needed, and what its own copy of ForgeOps' rules says.
   - Files are written with a backup. Docker, kubectl, Helm and OpenTofu are started as programs with a time limit. AWS is called directly.

6. **Hop 6: Does it answer?**
   - The agent sends progress and output while it works. It waits for the health check, the rollout or an answer from the address.
   - The report settles the deployment as `applied`, `degraded` or `failed`. A failure becomes an incident with its exact output, and the engineer can work on it.

---

### 1.3 Mathematical Formalism of Core Engine Algorithms

#### 1. The Readiness Score

The score says how ready a project is to be deployed. It is computed by [`backend/src/core/readiness.py`](../../backend/src/core/readiness.py) from the indexed files, without a model:

$$R = \sum_{i=1}^{6} W_i \times \frac{\text{earned points}_i}{\text{possible points}_i}$$

| Category ($i$)             | Weight ($W_i$) | What is looked at                                                                                                                           |
| :------------------------- | :------------- | :------------------------------------------------------------------------------------------------------------------------------------------ |
| **Containerization**       | 25             | A Dockerfile, several stages, a non-root user, a pinned base image, a health check, a runtime that fits the project, what the build ignores |
| **CI configuration**       | 20             | A pipeline, automated tests, linting, declared stages that run the tests, pinned actions                                                    |
| **Orchestration**          | 15             | Manifests, a chart or Compose, resource limits, probes, pinned tags, unprivileged containers, valid manifests                               |
| **Environment**            | 15             | An example of the variables, no committed `.env`, one place for configuration, declared and pinned dependencies                             |
| **Security**               | 15             | No secrets in files or images, no keys in the repository, a lock file, a security policy, secret scanning                                   |
| **Infrastructure as code** | 10             | Sources, a provider lock, remote state                                                                                                      |

There are 41 checks. A check that this project, or the chosen plan, has no use for is taken out of the possible points instead of failing. Partial points exist.

_Verdict bands_: $R \ge 80$ is production ready, $50 \le R < 80$ needs improvement, $R < 50$ is blocked.

#### 2. The Blast Radius

The blast radius estimates how much a change could break. It is a sum over everything a change touches ([`semantic.py`](../../backend/src/analysis/plan_analyzer/semantic.py)):

$$B = \sum_{r} w(\text{action}_r) \times c(\text{class}_r)$$

| Action  | $w$ | Class of resource | $c$ |
| :------ | --: | :---------------- | --: |
| create  |   1 | compute           |   1 |
| update  |   2 | network, unknown  |   2 |
| replace |   5 | stateful (data)   |   3 |
| delete  |   8 | IAM               |   3 |

- **In governance**, files and actions are of an unknown kind. A new file counts 2, a changed one 4, a deleted one 16. Every file a delivery applies counts 4, and so does a single action, such as a restart. From 10 a person is asked. From 64 the change is blocked, but only when it deletes something.
- **On the page Plan analysis**, any OpenTofu plan is counted by the kinds of its resources. There it warns from 10 and blocks from 25, and replacing or deleting something that stores data blocks always.
- **An infrastructure plan ForgeOps made itself** counts as one action. What protects there is not this number but the plan: every resource, its price and everything that would be deleted is shown, and a person agrees to exactly that (below).

The number is one input of the decision and not the decision itself: the rules, the environment and the organisation's own rules are asked as well.

#### 3. The Yes to an Infrastructure Plan

An OpenTofu plan is worked out, priced and saved. Its digest $d = \text{SHA-256}(\text{plan})$ is what a person agrees to, and `iac.apply` refuses any other plan than the one with $d$. A plan that changes nothing needs no new yes. Neither does one that is only a new version: with $T$ the few things a version consists of (an ECS task definition and its service, a Lambda function and its alias, files in a bucket), it is one when

$$\{r \mid r \text{ changes}\} \subseteq T \;\land\; \text{cost}_{\text{after}} \le \text{cost}_{\text{before}}$$

and the environment does not ask for a confirmation. The cost is AWS's list price for a month. When it is not known, a person is asked.

---

## 2. Structural Layer Decomposition

---

### Layer 1: Client & Presentation Tier

#### Technology Stack

- **Framework**: Next.js 16.3.4 (App Router), React 19.2.8, TypeScript 5.9.
- **State & Data Fetching**: TanStack Query 5, with keys for each kind of data in `frontend/lib/api`; Zustand for little things that stay in the browser.
- **Styling**: Tailwind CSS 4 and Lucide icons.
- **Component Architecture**: Pages in `frontend/app/(shell)`, and what they are made of in 27 folders in [`frontend/features`](../../frontend/features/README.md).

#### Design Principles & Trade-offs

1. **Zero Data Fabrication ("Not Measured" vs "Zero")**: What is not known is said to be unknown. A container whose load could not be read shows "not measured" and not 0 %. The Monitoring page says that nothing is measured when no Prometheus is configured.
2. **Streams instead of waiting**: Asking the engineer, writing files, a deployment and an automatic run arrive as server-sent events. Lists that change are asked for again, for example container load every 5 seconds while it is shown.
3. **No invented progress**: A deployment is one line that splits to its places. Where a step reports how far it is, the line says so; where nobody knows, heat moves along it and no figure is shown.
4. **The access token lives in memory only**: It never touches `localStorage`. The session is a cookie that no script can read, and `POST /api/v1/auth/refresh` turns it into a new access token after a reload.
5. **A role decides what is offered**: What somebody may not do is not shown as a button that refuses. The server decides either way.

---

### Layer 2: Control Plane (Backend Services)

#### Technology Stack

- **Runtime**: Python 3.13 with FastAPI 0.139 under Uvicorn.
- **Concurrency**: `asyncio`, and an ARQ worker on Redis for automatic runs.
- **Database access**: SQLAlchemy 2.0 with `asyncpg`; Alembic for the schema.
- **Sign-in, roles, rules**: Authentik (OIDC with PKCE), Cerbos, Open Policy Agent.

#### Core Subsystems

```
Backend domains (backend/src/):
├── engineer/          One engine for both ways of working
│   ├── questions, files, prompt        service.py, thinking.py, aws.py
│   ├── diagnosis and repairs           diagnosis.py
│   ├── changes to what runs            improving.py
│   ├── rules from a sentence           ruling.py
│   └── remarks beside the page         watching.py
├── generation/        Writes, checks, corrects and reviews the files of a plan
├── governance/        The one way to change anything
│   ├── policy, blast radius, approval, audit, rollback information
│   └── signed envelopes                envelope.py, sequencing.py
├── deployments/       Deliveries, what runs, automatic runs, the watchman
├── cloud/             AWS accounts, regions, where an environment lives
├── policies/ auth/ audit/
├── incidents/ monitoring/ notifications/
├── environments/ secrets/ releases/ learning/
├── ai/ analysis/ mcp/ knowledge/ commands/
└── core/              What passes between them: readiness, plan contract, dossier, ports
```

Domains do not import each other. `core` declares the ports, and `scripts/check-chokepoint.sh` reads the code to prove it.

##### 1. Governance Chokepoint (`backend/src/governance/chokepoint.py`)

Every change goes through it: files, a delivery, an infrastructure plan, a container that is restarted, a commit to GitHub, a deployment to Vercel. It:

- admits the caller and the project (and says nothing about a project of another organisation),
- asks OPA for the decision,
- computes the blast radius,
- holds the change until a person agreed where one is needed,
- writes one row into the audit chain for every transit,
- keeps what is needed to undo it for 30 days, usable once,
- signs the envelope for the agent.

##### 2. The Engineer and the Writer (`backend/src/engineer/`, `backend/src/generation/`)

There is nothing to fall back to: no template library, no list of file names, no renderer. A run that cannot do its work says so and why. What keeps the model honest is everything around it:

- it gets the whole project, with secrets taken out, and what ForgeOps can really deliver from this computer;
- structured answers are checked against a contract, the project's files and each other, and go back with the exact complaint;
- quoted evidence has to exist;
- written files are checked by plain code before a person sees them, and a second reading by the model finds what the checks cannot;
- the names of image tags and action versions are looked up in the registries.

##### 3. Deployments (`backend/src/deployments/`)

A process that ended is not success. A deployment is settled from the agent's report: `applied` when its parts were seen working, `degraded` when it was applied and something does not work, `failed` when it could not be applied. Only a healthy one becomes a version to go back to. `watchman.py` asks every five minutes about everything that runs in AWS.

---

### Layer 3: Persistence & Caching Tier

#### 1. PostgreSQL 17 (Primary Data Store)

- **Separation of Database Privileges**:
  - `forgeops_migrator`: owns the schema and runs Alembic's migrations.
  - `forgeops_app`: the running application. It may read and write data, and may not change or delete a row of the audit log.
- **55 tables, 47 migrations**. The important ones are in section 5.
- **pgvector** holds vectors of the code only when a model for them is configured (`EMBEDDING_BACKEND`, `none` by default).

#### 2. Redis Stack 7.4 (Queue & Ephemeral State)

- The worker's queue, and one stream of commands for each agent, so that the backend process that signs need not be the one that holds the agent's connection.
- Numbers and nonces of envelopes, pairing codes (five minutes, one use), limits, sign-ins on their way.
- A cache of model answers for exactly the same request.

---

### Layer 4: Execution Plane (The ForgeOps Agent)

#### Technology Stack

- **Language**: Go 1.26, one static binary without cgo, for Windows, macOS and Linux on Intel/AMD and ARM.
- **Watching files**: `fsnotify`, when somebody runs `watch`.
- **Processes**: Docker, Compose, kubectl, Helm, OpenTofu and the project's own tools are started through one runner with a time limit and a limit on output. OpenTofu sees only an allow-list of the environment.

#### Core Internal Components

```
agent/internal/:
├── app/                Commands: connect, pair, scan, run, watch, doctor, uninstall
├── session/ connection/ identity/ envelope/
│   ├── WebSocket over mTLS, heartbeats every 30 s, reconnecting after 1 s to 60 s
│   ├── checks of every envelope
│   └── a journal for results that could not be sent
├── policy/             OPA inside the agent: ForgeOps' own rules, again
├── executor/
│   ├── operations.go, dispatcher.go    38 operations, 17 of which change something
│   ├── deliver_docker.go, deliver_compose.go, deliver_cluster.go
│   ├── infrastructure.go, aws.go
│   └── internal/mutate                 the only code that writes a project's files
├── cloud/ iac/         AWS and OpenTofu 1.12.5
└── scanner/ secretscan/                Reading a project, taking secrets out
```

##### 1. The Outbound Connection

The agent opens a WebSocket (`/api/v1/ws/agent`) to `backend-agent`, a listener that demands a client certificate, and proves itself with a device token as well. Nothing on the owner's computer listens for connections.

##### 2. Envelopes & Replay Protection

A command is valid for five minutes, counts up per device, and has a nonce that works once. The key is one of this agent alone, given out at pairing and sealed in the database.

##### 3. Output While It Happens

`RunWithStreaming` in [`agent/internal/validator/run.go`](../../agent/internal/validator/run.go) splits the output of a program into lines and sends them as progress. The end of the output is kept for the report, because that is where the reason of a failure is.

---

## 3. End-to-End Data Flow & Sequence Diagrams

---

### Flow 1: Agent Pairing

```
Owner                     Agent                           Backend                      Redis
  |                         |                                |                            |
  |-- 1. "Mint a code" (page, developer or administrator) -->|                            |
  |                         |                                |-- 2. code, 5 min, 1 use -->|
  |<-- 3. one command with code, address, project, folder ---|                            |
  |                         |                                |                            |
  |-- 4. forgeops-agent connect --code ... ----------------->|                            |
  |                         |-- 5. new P-256 key, CSR ------>|                            |
  |                         |    (ordinary API port)         |-- 6. use the code up ----->|
  |                         |<-- 7. certificate (24 h), CA, -|                            |
  |                         |    device token, envelope key, |                            |
  |                         |    rules, address of the mTLS  |                            |
  |                         |    listener                    |                            |
  |                         |                                |                            |
  |                         |-- 8. scan: files, redacted --->|                            |
  |                         |== 9. WebSocket over mTLS to backend-agent, heartbeats ======|
```

The certificate is renewed six hours before it runs out. The private key never leaves the computer.

---

### Flow 2: Codebase Scanning

```
Project folder                            Agent                                 Backend
      |                                     |                                      |
      |<-- 1. walk the folder --------------|                                      |
      |    (not .git, node_modules,         |                                      |
      |     .forgeops-rollback; not .env,   |                                      |
      |     .pem; nothing over 1 MB)        |                                      |
      |                                     |-- 2. languages, manifests,           |
      |                                     |      frameworks, entry points        |
      |                                     |-- 3. take secrets out (gitleaks)     |
      |                                     |-- 4. functions, classes, imports     |
      |                                     |-- 5. what Compose, kubectl, Helm and |
      |                                     |      others say about files there    |
      |                                     |-- 6. report ------------------------>|
      |                                     |                                      |-- 7. store, score
      |                                     |<-- 8. what was stored ---------------|
```

---

### Flow 3: From the Yes to Something That Runs

```
Owner                 Backend                         OPA / Cerbos            Agent                  Target
  |                      |                                 |                     |                      |
  |-- 1. deliver ------->|                                 |                     |                      |
  |                      |-- 2. role? ------------------->|                     |                      |
  |                      |-- 3. rules, blast radius ----->|                     |                      |
  |                      |<-- 4. allow / a person / deny --|                     |                      |
  |<-- 5. waits (if so) -|                                 |                     |                      |
  |-- 6. yes ----------->|                                 |                     |                      |
  |                      |-- 7. audit row, undo information, signed envelope -->|                      |
  |                      |                                 |                     |-- 8. check it        |
  |                      |                                 |                     |-- 9. build, start -->|
  |<======= 10. output, line by line (server-sent events) =======================|                      |
  |                      |                                 |                     |<- 11. does it answer |
  |                      |<-- 12. report --------------------------------------- |                      |
  |<-- 13. applied, degraded or failed (then: incident, diagnosis, correction) --|                      |
```

---

## 4. Security Architecture & Threat Model

---

### 1. Perimeter Isolation & Network Attack Vectors

| Attack Vector                    | Traditional Approach Vulnerability                     | ForgeOps Countermeasure                                                                                                                                                    |
| :------------------------------- | :----------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Reaching the owner's machine** | A server connects to it by SSH or Docker's port.       | The agent opens no port. It connects out.                                                                                                                                  |
| **A compromised server**         | It can run any command on every runner.                | It can only name one of 38 operations, and the agent refuses what ForgeOps' own rules deny. It could still ask for allowed operations; that is what the audit chain shows. |
| **Man in the middle**            | Unverified internal traffic.                           | mTLS with ForgeOps' own CA in both directions, and a signature on every command.                                                                                           |
| **Replay**                       | A recorded command is sent again.                      | Five minutes, a growing number and a one-time nonce, checked on both sides.                                                                                                |
| **Path traversal**               | A file name leads out of the project.                  | Every path is resolved against the project's folder, links included. `.env`, `.pem` and other secret files are never read or written.                                      |
| **Prompt injection**             | A text in the project tells the model to do something. | The model has no tools. Its output is files and structured answers, which are checked, shown and governed like anybody's.                                                  |
| **Another organisation's data**  | A guessed identifier opens it.                         | Every query names the organisation, and an unknown and a forbidden project get the same answer.                                                                            |

---

### 2. Zero-Leakage Secrets Architecture

```
+-----------------------------------------------------------------------------------+
| PAGE: a value is entered, in the vault or when a plan asks for it                 |
+-----------------------------------------------------------------------------------+
                                         |
                                         | POST /api/v1/secrets, PUT .../plans/{id}/values
                                         v
+-----------------------------------------------------------------------------------+
| BACKEND: sealed with AES-256-GCM (LOCAL_SECRET_SEAL_KEY), or put into Infisical   |
|          No route returns a value. Lists show names only.                         |
+-----------------------------------------------------------------------------------+
                                         |
                                         | opened while a command is signed
                                         v
+-----------------------------------------------------------------------------------+
| SIGNED COMMAND: over mTLS, to one agent, valid for five minutes                   |
+-----------------------------------------------------------------------------------+
                                         |
                                         v
+-----------------------------------------------------------------------------------+
| AGENT: hands it over as an environment variable of the container, as a Secret of  |
|        the cluster, or to AWS Parameter Store. Masks it in every output.          |
|        No .env file is written, and nothing goes into OpenTofu's state.           |
+-----------------------------------------------------------------------------------+
```

A model never sees a value, only its name. Vercel is the one exception to the agent: the server puts the values into the Vercel project, where they are encrypted, because Vercel runs the application itself.

---

## 5. Storage Schemas & Database Models

---

### Key Relational Entities (PostgreSQL 17)

#### 1. `projects`

- `id` (`UUID`), `tenant_id` (`UUID`, empty for an installation without organisations), `name`, `path` on the owner's computer, `repo_url`
- `settings` (`JSONB`): for example `auto_approve_readme_only`, which lets changes to documentation through without a person
- `archived_at`

#### 2. `deployment_plans`

- `mode` (`manual`, `automatic`), `stage` (`created`, `consulted`, `answered`, `proposed`, `chosen`, `briefed`, `generated`)
- `readiness`, `understanding`, `questions`, `settled`, `answers`, `files`, `delivery`, `left_out` (`JSONB`): what was asked and decided
- `brief`, `brief_edited`, `drafts`: the prompt, and files that were right already
- `history`: every diagnosis; `usage`: what the model used; `working`, `problem`

#### 3. `change_sets`

- `origin`, `operation` (one of 15, checked by the database), `status` (from `pending_approval` to `applied`, `rolled_back`, `reverted` and others)
- `blast_radius_score`, `blast_radius_verdict` (`allow`, `warn`, `block`)
- `command_id`, `operation_args`, `result`; the files are rows of `change_items`

#### 4. `deployments`

- `environment_id`, `plan_id`, `delivery` (the step), `change_set_id`
- `status` (`planning`, `planned`, `pending_approval`, `applying`, `applied`, `degraded`, `failed`, `rolled_back`, `discarded`), `healthy`, `stable`, `report`

#### 5. `audit_events`

- `seq` (`BIGSERIAL`), `actor_kind`, `action`, `resource_kind`, `reason`, `before_state`, `after_state`, `outcome`
- `prev_hash`, `hash`: each row commits to the one before it. The application's role cannot change or delete one, and a trigger refuses it besides.

[docs/reference/database-commands.md](../reference/database-commands.md) has the commands to look at all of them.

---

## 6. Resilience, Scalability, and Edge Case Handling

---

### 1. A Registry That Does Not Answer

- **Problem**: Base images come from Docker Hub, which limits and times out.
- **Pattern**: A build that failed for the network is tried again. A base image that does not arrive is fetched from `mirror.gcr.io` or `public.ecr.aws` and given its own name locally. A build that failed for another reason is not repeated: its output is the result.

### 2. Any Layout of a Project

- **Problem**: Monorepos, several languages, a start command in an unusual place.
- **Pattern**: The engineer reads the whole project and says what it understood before it proposes anything. Files go where the project already keeps such files. A plan can build several images and has as many steps as needed.

### 3. The Connection Breaks During a Deployment

- **Problem**: The network goes away while something is being built.
- **Pattern**: The agent goes on with what it was told, keeps the result in a journal on its disk, and sends it when it is connected again, after one second at first and at most a minute between tries. A command whose agent does not come back is ended as failed after its time, so that nothing stays "in progress" for ever.

### 4. A Slow or Busy AI Provider

- **Problem**: A hosted model answers late, stops half way or is used up for the day.
- **Pattern**: A busy provider is asked again a few times. When a model says nothing for a while, or thinks for two minutes without writing, the next one is asked as well; whoever begins first writes, and the better one that had begun gets a little longer. A model somebody picked is never replaced. The page shows which one is working.

### 5. A Worker That Dies

- **Problem**: An automatic run is on its way when the worker stops.
- **Pattern**: The run has a lease of 300 seconds, renewed every 10. Every minute the backend looks for runs whose lease has run out; one that is taken over gets a higher fence token, so that an old worker that wakes up cannot write any more. Finished stages are not repeated.

### 6. A New Version That Does Not Start

- **Problem**: What ran is replaced by something that does not.
- **Pattern**: With Docker the old container is set aside and put back when the new one is not healthy. Helm puts the previous release back. Kubernetes keeps the old pods until new ones are ready. AWS falls back to the previous version, which ForgeOps recognises and reports as the failure it is.

### 7. What Has Been Measured

An earlier version of this document compared build times of a BuildKit client that ForgeOps had then. That client is gone: the agent builds with `docker build` on the owner's computer, with that computer's own cache. No measurement of today's builds exists, so none is given here.

---

## 7. Teacher and Academic Defense Q&A: Theoretical Justifications

This section prepares the developer to explain the architectural trade-offs in a viva or a project defense.

---

### 1. Theoretical Computer Science Paradigms Applied

#### A. Zero Trust Network Architecture (NIST SP 800-207)

- **The Core Problem**: Traditional runners trust whatever a registered controller sends. Whoever takes the controller over runs any script on every machine.
- **ForgeOps Implementation**: _"Never trust, always verify."_
  1. The backend cannot send a command line. It names an operation with typed arguments.
  2. The agent checks the signature, freshness, order and uniqueness of each command, and asks its own copy of the rules.
  3. The backend checks the agent's certificate and token, and asks before every message whether the device was revoked.
  4. Files are confined to the project's folder.

#### B. Separation of Mechanism and Policy (Saltzer & Schroeder, 1975)

- **Design Rule**: What is allowed is decided somewhere else than where it is done.
- **Implementation in ForgeOps**:
  - **Decision**: Cerbos decides what a role may do, OPA what may be changed. Both are data that can be changed without changing code.
  - **Enforcement**: [`chokepoint.py`](../../backend/src/governance/chokepoint.py) lets nothing through without a decision, and the agent holds a second one.
  - **Mechanism**: [`agent/internal/executor/`](../../agent/internal/executor/README.md) knows how to do things and nothing about whether they are wanted.

#### C. CAP Theorem & Distributed State

- **Consistency for decisions**: Approvals, deployments and plans are rows in PostgreSQL, changed in transactions and with version numbers. Nobody can approve the same change set a second time.
- **Availability for work**: The agent finishes what it was told while the connection is gone, and reports afterwards. What it may do never depends on a stale decision, because an envelope is valid for five minutes only.

---

### 2. Comprehensive Teacher Defense FAQ

#### Q1: "Why did you build a custom Go agent instead of using Ansible, Terraform, or an SSH tunnel?"

- **Answer**:
  1. **No inbound port**: The agent connects out, so it works behind a home router and a company firewall.
  2. **A list instead of a shell**: SSH and Ansible give whoever holds the key a shell. The agent accepts 38 operations with typed arguments, and 17 of them only with an approval.
  3. **It is where the project is**: It can read the files, use the Docker and the clusters of that computer, and an AWS login that is there already, so nothing of that has to be given to the server.
  4. **One file**: A static binary without a runtime. It fetches the OpenTofu it needs and checks its checksum.

#### Q2: "How does the agent talk to Docker without Docker-in-Docker?"

- **Answer**: It runs on the host and starts the `docker` program there, like a person would, with an argument list and never through a shell. No container of ForgeOps gets the Docker socket, and none runs privileged. The project's files come from the folder where they are.

#### Q3: "How does the output reach the browser while something is built?"

- **Answer**: The agent splits the output into lines and sends them as progress messages over its WebSocket. The backend passes them through Redis to whoever is watching, as server-sent events. The page appends them. Nothing is polled for a log, and secrets are masked on the way.

#### Q4: "Why a hosted model, and what about privacy?"

- **Answer**:
  1. **Quality decides**: Models that run on an ordinary computer were tried and are too small to read a whole project and plan for it. They can still be switched on with `docker compose --profile local-models up -d`.
  2. **What leaves the computer is said plainly**: the text of the project, with secrets taken out twice, goes to the provider of the model. With a free Google key, Google may use it to improve its products. With a key whose project has billing turned on, it does not. Everything else stays in the installation.
  3. **The key is the owner's**, sealed in their own database. Other providers can be configured in `backend/config/model-tiers.yaml`.
  4. **The model decides nothing**: It writes proposals. Code checks them, people and rules decide.

#### Q5: "Why a vault, if the project already has a `.env` file?"

- **Answer**: A `.env` file is the usual way secrets get into Git and into images. Here a value is sealed with AES-256-GCM, no route gives it back, it travels only inside a signed command to one agent, and it reaches the application as an environment variable, a cluster Secret or a parameter in AWS. For trying something locally, the project's own `.env` still works, and what ForgeOps holds takes precedence.

---

## 8. Summary of Architectural Verification Matrix

| Verification Attribute         | Design Standard                                     | Implementation Artifact                                                                                                               |
| :----------------------------- | :-------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------ |
| **Authentication Flow**        | OIDC Authorization Code + PKCE                      | Authentik + [`backend/src/auth/`](../../backend/src/auth/README.md)                                                                   |
| **Authorization Model**        | Roles and attributes, denied by default             | Cerbos, [`permissions.py`](../../backend/src/auth/permissions.py), [`policies/cerbos/`](../../policies/cerbos)                        |
| **Rules for changes**          | Rego, ForgeOps' own and the organisation's          | [`policies/agent/`](../../policies/agent), [`backend/src/policies/`](../../backend/src/policies/README.md)                            |
| **Mutation Integrity**         | HMAC-SHA256 over canonical JSON, one key per device | [`governance/envelope.py`](../../backend/src/governance/envelope.py), [`agent/internal/envelope/`](../../agent/internal/envelope)     |
| **Anti-Replay Defense**        | Growing number, one-time nonce, 300 seconds         | [`governance/sequencing.py`](../../backend/src/governance/sequencing.py), [`agent/internal/envelope/`](../../agent/internal/envelope) |
| **Execution Plane**            | Outbound WebSocket over mTLS                        | [`agent/internal/session/`](../../agent/internal/session), [`backend/src/websocket/`](../../backend/src/websocket/README.md)          |
| **No ready-made files**        | Every file is written for the project               | [`scripts/check-nothing-is-canned.py`](../../scripts/check-nothing-is-canned.py) in CI                                                |
| **One way to change anything** | No path around the chokepoint                       | [`scripts/check-chokepoint.sh`](../../scripts/check-chokepoint.sh) in CI                                                              |
| **Infrastructure**             | OpenTofu 1.12.5, a plan before the apply, priced    | [`infrastructure.go`](../../agent/internal/executor/infrastructure.go), [`agent/internal/cloud/`](../../agent/internal/cloud)         |
| **Audit Immutability**         | Append-only hash chain                              | [`backend/src/audit/`](../../backend/src/audit), `audit_events`                                                                       |
| **Secret Protection**          | AES-256-GCM, write-only                             | [`backend/src/secrets/`](../../backend/src/secrets/README.md)                                                                         |
| **VCS Sync**                   | Git Data API, only what differs                     | [`github_publish.py`](../../backend/src/deployments/github_publish.py)                                                                |
| **Edge Hosting**               | Vercel's API, the production address asked          | [`autonomous_gates.py`](../../backend/src/deployments/autonomous_gates.py)                                                            |

---

## 9. VCS Synchronization & Cloud Edge Deployment Architecture

GitHub and Vercel are steps of a plan like the others. They run on the server, because neither needs the project's computer, and go through the same rules.

### 9.1 Publishing to GitHub

```
+---------------------------------------------------------------------------------------------------+
| github_publish.py                                                                                 |
|                                                                                                   |
| 1. Compare                                                                                        |
|    - Git's own checksum of every file is compared with the branch                                 |
|    - what is there already is not sent; what the project does not have is left alone              |
|                                                                                                   |
| 2. Send what differs                                                                              |
|    - small texts inside the tree request, everything else as blobs                                |
|                                                                                                   |
| 3. One tree, one commit                                                                           |
|    - POST /repos/{owner}/{repo}/git/trees, POST /repos/{owner}/{repo}/git/commits                 |
|                                                                                                   |
| 4. A branch or a pull request                                                                     |
|    - the branch moves forward, or a new branch and a pull request                                 |
|                                                                                                   |
| 5. Verification                                                                                   |
|    - is the commit on the branch, or does the open pull request end with it?                      |
+---------------------------------------------------------------------------------------------------+
```

#### Key Capabilities:

- **A repository that exists or a new one**, private or public, chosen on the page.
- **An empty repository** gets its first commit.
- **Twice is once**: publishing the same files again makes no commit, which makes a run that stopped half way safe to repeat.

#### Sequence Diagram: GitHub Publishing

```mermaid
sequenceDiagram
    autonumber
    actor User as Owner
    participant UI as Page
    participant API as Backend or worker
    participant OPA as Rules
    participant GH as GitHub

    User->>UI: Deliver the step "github"
    UI->>API: POST /api/v1/projects/{id}/autonomous-deploy (one step of the plan)
    API->>OPA: May this be published?
    OPA-->>API: allow, or a person has to agree
    API->>GH: What is on the branch?
    GH-->>API: tree with checksums
    loop Files that differ
        API->>GH: POST /git/blobs
    end
    API->>GH: POST /git/trees, POST /git/commits
    alt Directly
        API->>GH: PATCH /git/refs/heads/{branch}
    else Pull request
        API->>GH: new branch, POST /pulls
    end
    API->>GH: Is the commit there?
    API-->>UI: repository, commit or pull request
```

---

### 9.2 Deploying to Vercel

1. **Framework**: read from the project's files, or from what the plan says.
2. **Files**: each is sent under its checksum, and one Vercel has already is not stored again.
3. **Variables**: the values of the environment are put into the Vercel project, encrypted there.
4. **Deployment**: `POST https://api.vercel.com/v13/deployments`, then followed until `READY` or an error.
5. **Address**: the assigned production address is asked. Redirects are followed, and Vercel's login page or a page that asks for a sign-in is not an answer.

Which files a project needs for Vercel, for example a `vercel.json` with rewrites for a single page application, is the engineer's decision like any other file.

#### Sequence Diagram: Vercel Deployment

```mermaid
sequenceDiagram
    autonumber
    participant API as Backend or worker
    participant OPA as Rules
    participant V as Vercel

    API->>OPA: May this be deployed?
    API->>V: variables of the environment
    loop Every file
        API->>V: POST /v2/files (checksum)
    end
    API->>V: POST /v13/deployments
    loop Until it is ready
        API->>V: GET /v13/deployments/{id}
        V-->>API: BUILDING, READY or ERROR
    end
    API->>V: GET the production address
    V-->>API: the application, a login or an error
```

---

## 10. Advanced Teacher Defense FAQ Expansion

#### Q6: "Why the Git Data API instead of running `git push`?"

- **Answer**:
  1. **No repository on the server**: `git push` needs a clone, a Git program and credentials on disk. The API needs a token for the time of the requests.
  2. **Only what differs**: Checksums are compared first, so nothing is sent twice.
  3. **All or nothing**: A tree, a commit and the move of the branch. Either the branch points to the whole commit or it did not move.

#### Q7: "How do you stop an AI from inventing things?"

- **Answer**: Not by asking it nicely.
  1. It gets the real project and what is possible on this computer.
  2. A line it quotes as evidence is looked up. What is not there is dropped, or the answer goes back.
  3. Paths, ports, services, variables and permissions in its files are compared with the project and with each other by plain code.
  4. Image tags and action versions are looked up where they are published.
  5. For AWS, `module_problems` in [`backend/src/core/aws_module.py`](../../backend/src/core/aws_module.py) checks the module against what ForgeOps does around it.
  6. What remains is found by running it, and corrected from the exact output.

#### Q8: "How can the score be fast and still mean something?"

- **Answer**: It is plain code over files that are indexed already, so it takes no model and no network. It says where every point comes from and goes. What a project or a plan has no use for is not held against it, so a static site is not blocked for having no Kubernetes manifests. External tools, where the agent has them, add what Compose, kubectl, Helm and others say about the files.

#### Q9: "How do you know that something works, and not only that a command succeeded?"

- **Answer**: The agent waits for what the target itself knows: a container's health check or an answer over HTTP or TCP, a Kubernetes rollout, Helm's `--wait`, AWS's service state and events, the first request to the address. When it does not come up, the report has the events, the exit code and the last lines of the log. `degraded` exists because "applied, but not working" is a state of its own.

#### Q10: "What does an automatic run do that a person would have done?"

- **Answer**: It presses the same buttons through the same API, with the rights of the person who started it. Starting it is the approval for the files of its plan. It cannot stand in for a person where a rule or an environment asks for one: it waits, up to an hour, and says for what. It repairs at most three times. At the end there is a receipt that says what was verified, signed with this installation's own key.

#### Q11: "What has not been proven?"

- **Answer**: More than a function in a real AWS account. A Lambda function was planned, built, repaired and taken down there. Containers, databases, load balancers and CloudFront were run against `scripts/ci/pretend_aws.py`, which keeps the resources and really starts the containers, with the real OpenTofu, provider, Docker and registry. Open are certificates, quotas and the figures of a bill as well. Google Cloud and Azure go through OpenTofu without prices or watching. And ForgeOps itself has not been run on a server for several people.
