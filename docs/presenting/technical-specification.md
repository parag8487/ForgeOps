# ForgeOps Deep Technical Architecture and Implementation Specification

> Describes ForgeOps as it is on 2026-12-24.

---

## 1. Authentication, Identity, and Tenant Isolation

```
Browser                          ForgeOps Backend                         Authentik
   |                                    |                                     |
   |-- 1. GET /api/v1/auth/login ------>|                                     |
   |                                    |-- 2. PKCE verifier and state -->    |
   |                                    |      Redis, 5 minutes, one use      |
   |<-- 3. redirect ------------------- |                                     |
   |-- 4. sign in ----------------------------------------------------------->|
   |<-- 5. redirect with a code ----------------------------------------------|
   |-- 6. GET /api/v1/auth/callback --->|                                     |
   |                                    |-- 7. code + verifier + secret ----->|
   |                                    |<-- 8. ID, access and refresh token -|
   |                                    |-- 9. check the ID token, find the role
   |<-- 10. httpOnly session cookie ----|      from the groups, keep only an HMAC
   |                                    |      of the refresh token
   |-- 11. POST /api/v1/auth/refresh -->|
   |<-- 12. short-lived access token ---|      (kept in the page's memory)
```

### 1.1 The Authentication Flow

ForgeOps uses **OpenID Connect with PKCE**. The identity provider is Authentik (`ghcr.io/goauthentik/server:2026.5.6`), which starts with the stack. The code is in [`backend/src/auth/`](../../backend/src/auth/README.md):

1. **Initiation**: The page sends the browser to `GET /api/v1/auth/login`, which makes a PKCE verifier and a `state`, keeps both in Redis for five minutes, and redirects to Authentik.
2. **Exchange**: Authentik sends the browser back with a code. The backend uses the `state` up, exchanges the code with its client secret and the verifier, and checks the ID token.
3. **Role**: The groups `forgeops-admins`, `forgeops-developers` and `forgeops-viewers` decide the role. Somebody in none of them is a viewer, who can change nothing.
4. **Every request**: `verifier.py` checks the access token: signature against Authentik's published keys, issuer from an exact list, expiry, and an audience of the product API's own. A token made for the MCP gateway is refused, and the other way round. Every failure gets the same answer, so that nobody learns which check failed.

### 1.2 In-Memory Session Management vs. Plaintext Storage

- **Vulnerability Mitigated**: A token in `localStorage` can be read by any script on the page.
- **Implementation**: The access token lives in a module variable of [`frontend/lib/session.ts`](../../frontend/lib/session.ts) and dies with the page. What survives a reload is a session cookie that no script can read (`httpOnly`, `SameSite=Lax`, `Secure` outside local use). The database keeps an HMAC of the refresh token and never the token. Each use replaces it, so a stolen one works once.

### 1.3 Tenant Isolation and RBAC via Cerbos and OPA

- **Roles (Cerbos)**: `admin`, `developer`, `viewer`. [`permissions.py`](../../backend/src/auth/permissions.py) has one line for every route that changes something: what it is about (`project`, `change_set`, `secret`, `policy`, `agent_device`) and which action. Cerbos (`ghcr.io/cerbos/cerbos:0.54.0`) answers before the handler runs. A route without a line is refused. An unreachable Cerbos means no.
- **Rules (OPA)**: What may be changed, when and with whose agreement. See section 7.
- **Organisations**: Tables carry a `tenant_id`, which is empty in an installation without organisations. Every query names the caller's; an empty one matches only rows without one. The database itself has no row-level security. A project of another organisation gets the same answer as one that does not exist, so that identifiers cannot be guessed.

---

## 2. Agent Architecture, Cryptographic Handshake, and Protocol

```
+---------------------------------------------------------------------------------------+
|                                    FORGEOPS BACKEND                                   |
|  +---------------------------+                      +-------------------------------+ |
|  | Pairing (ordinary port)   |                      | backend-agent: WebSocket hub  | |
|  | code: 6 characters,       |                      | /api/v1/ws/agent, TLS 1.3,    | |
|  | 5 minutes, one use        |                      | client certificate required   | |
|  +---------------------------+                      +-------------------------------+ |
+---------------------------------------------------------------------------------------+
                  |  ^                                               ^
   1. code + CSR  |  | 2. certificate, CA,                           | 3. outbound WebSocket,
                  v  |    device token, envelope key,                |    signed commands
                     |    rules, listener's address                  |
+---------------------------------------------------------------------------------------+
|                                  FORGEOPS-AGENT (GO)                                  |
|  +---------------------------+                      +-------------------------------+ |
|  | connect, pair, scan, run, |                      | session: heartbeats, renewing | |
|  | watch, doctor, uninstall  |                      | the certificate, reconnecting | |
|  +---------------------------+                      +-------------------------------+ |
|                |                                                   |                  |
|                v                                                   v                  |
|  +----------------------------------+      +----------------------------------------+ |
|  | Keychain: token, envelope key,   |      | envelope: 6 checks                     | |
|  | private key                      |      | policy: ForgeOps' own rules, in Go     | |
|  | 0600 file: certificate, CA,      |      | executor: 38 operations                | |
|  | rules, project, folder           |      | journal: results that wait             | |
|  +----------------------------------+      +----------------------------------------+ |
+---------------------------------------------------------------------------------------+
```

### 2.1 What Exactly Is the Go Agent?

`forgeops-agent` is one static binary, written in **Go 1.26**, for Windows, macOS and Linux on Intel/AMD and ARM. It runs on the computer where a project is: a workstation, a server, a CI runner. It reads the project, writes files into it, runs Docker, kubectl, Helm and OpenTofu, and talks to AWS.

#### Why Go?

- **No runtime**: Nothing has to be installed for it.
- **Processes and files**: Process groups, pipes, signals and file events behave the same from one code base on all three systems.
- **The same engines as the tools**: OPA, go-git and the AWS SDK are Go libraries, so the agent evaluates the same Rego as the server without a second interpreter.

### 2.2 Go Agent Codebase Structure

```
agent/
├── cmd/agent/main.go
└── internal/
    ├── app/
    │   ├── commands.go, connect.go     # pair, connect, scan, watch, run, doctor
    │   ├── codebase_indexer.go         # scan → report → backend
    │   ├── held_rules.go               # ForgeOps' own rules, held by the agent
    │   └── session_wiring.go           # puts the parts together
    ├── session/ connection/            # WebSocket, heartbeats, backoff, journal, trust
    ├── envelope/
    │   ├── envelope.go, domain.go      # members, canonical JSON
    │   ├── order.go, verify.go         # the six checks, in order
    │   └── replay.go                   # numbers and nonces
    ├── policy/                         # OPA as a Go library
    ├── executor/
    │   ├── operations.go, dispatcher.go # the closed list, and its handlers
    │   ├── deployment.go, deliver*.go  # Docker, Compose, Kubernetes, Helm
    │   ├── infrastructure.go, aws.go   # OpenTofu and AWS
    │   ├── docker.go, kubernetes.go    # what runs
    │   └── internal/mutate/            # the only writer of a project's files
    ├── cloud/                          # AWS: accounts, prices, images, values, logs, load
    ├── iac/                            # installs and runs OpenTofu
    ├── scanner/ secretscan/            # reads a project, takes secrets out
    ├── validator/ artifactcheck/       # Compose, kubectl, Helm, yamllint, trivy
    └── fileops/ git/ k8s/ docker/      # paths, Git, probes
```

### 2.3 The Pairing Handshake Protocol (Step-by-Step)

1. **Code**: A developer or an administrator makes a pairing code on the page. It has six characters of an alphabet without I, L, O and U, lives for five minutes, works once, and is stored as an HMAC. Tries are limited to 10 a minute for one address.
2. **Command**: The page prints it, filled in:
   ```powershell
   forgeops-agent.exe connect --code <code> --backend ws://localhost:18000/api/v1/ws/agent --project <project_id> --workspace <folder>
   ```
3. **Key**: The agent first checks that it can store a credential. Then it makes a **P-256 key pair** and a certificate request. The private key never leaves the computer.
4. **Exchange**: `POST /api/v1/agents/pair/exchange` with the code and the request. The backend uses the code up in one step in Redis.
5. **Credential**: The answer has a client certificate for a week, which the agent renews after a quarter of that, from ForgeOps' own CA, the CA itself, a device token, a 32-byte key for this device's envelopes, the rules with their digest, the project, and the address of the listener with mTLS.
6. **Storage**: Token, envelope key and private key go into Windows Credential Manager, the macOS Keychain or libsecret; the rest into a `0600` file beside it. `AGENT_CREDENTIAL_STORE=file` keeps everything in the file.

A device belongs to one project. `connect --replace` moves an agent to another one, and says which device an administrator should revoke.

### 2.4 The Persistent WebSocket Transport

- **Why a second listener**: A browser has no client certificate, and a certificate can only be required for a whole TLS listener. So `backend-agent` serves the same application on a port of its own that demands one.
- **Two secrets**: the certificate and the device token. The hub asks a Redis set before every message whether the device was revoked.
- **Outbound only**: The agent connects to the server. Nothing on its computer listens.
- **Nine message types**, and no other: connect, heartbeat, execute, result, progress, approval request and response, status, error (JSON-RPC over the WebSocket).
- **Lifecycle**: A heartbeat every 30 seconds; 90 seconds of silence end the session. Reconnecting waits $\min(60, 2^{n-1})$ seconds, times a random factor between 0.5 and 1.5. The certificate is renewed through a heartbeat, six hours before it ends.
- **During an outage** the agent finishes what it was told and keeps results in a journal on disk (64 MiB, 7 days). It sends them after it reconnects.

### 2.5 Cryptographic Envelopes and Replay Protection

A command is an envelope of ten members and a signature:

```json
{
  "v": "1",
  "command_id": "…",
  "device_id": "…",
  "operation": "deployment.apply_manifests",
  "args": {},
  "approval_id": "…",
  "policy_context": { "bundle_digest": "…", "decision": "allow" },
  "nonce": "…",
  "seq": 184,
  "not_after": 1798020000,
  "signature": "…"
}
```

The signature is $\text{HMAC-SHA256}(k_{\text{device}},\; \texttt{forgeops-envelope-v1} \parallel 0\text{x}00 \parallel \text{JCS}(e))$, where $\text{JCS}$ is RFC 8785's canonical JSON and $k_{\text{device}}$ belongs to this agent alone.

#### Processing on the agent, in this order (`agent/internal/envelope/order.go`)

1. **Schema**: every member is there, none is unknown, and there is no floating point number.
2. **Freshness**: not past `not_after`, and at most five minutes ahead, with 60 seconds tolerance for clocks.
3. **Signature**, compared in constant time.
4. **Rules**: the digest of the rules the server decided with is the one the agent holds.
5. **Order**: `seq` is larger than the last one of this device.
6. **Uniqueness**: the nonce was not seen in the last five minutes.

The two checks that change something come last, so that somebody without the key cannot use up a number or a nonce. Then the operation has to be on the list, an approval has to be named where one is required, and ForgeOps' own rules are asked again.

---

## 3. Host Operations: Docker and Kubernetes Engine

```
+-----------------------------------------------------------------------------------+
|                                 FORGEOPS-AGENT                                     |
|                                                                                   |
|  docker     docker build --progress=plain -t <image> -f <Dockerfile> <context>    |
|             set the old container aside -> docker run -> does it answer?          |
|             yes: remove the old one, keep five versions   no: put the old one back |
|                                                                                   |
|  compose    docker compose config -> build -> up -d --no-build -> ps -> logs      |
|                                                                                   |
|  kubernetes kubectl get --raw=/version (is it there?) -> build images, load or    |
|             push them -> apply (Kustomize too) -> Secret with the values ->       |
|             rollout status -> events and logs of what does not come up            |
|                                                                                   |
|  helm       helm upgrade --install <release> <chart> --atomic --wait              |
|                                                                                   |
|  opentofu   see section 13                                                        |
+-----------------------------------------------------------------------------------+
                                         |
                                         v
+-----------------------------------------------------------------------------------+
|              Docker on this computer · a cluster of the chosen context            |
+-----------------------------------------------------------------------------------+
```

### 3.1 How the Agent Runs Programs

One runner ([`agent/internal/validator/run.go`](../../agent/internal/validator/run.go)) starts every program: with a list of arguments and never through a shell, in a process group of its own that can be ended as a whole, with a time limit, and with a limit on output (8 MB captured, 64 KB in a report of a validator). A deployment may take 45 minutes, a scan 15.

### 3.2 Real-Time Process Streaming (`RunWithStreaming`)

- Standard output and errors are split into lines while they arrive.
- Each line becomes a progress message to the server, which passes it to every page that is watching.
- The end of the output is kept for the report, up to 24 KB for a step and 8 KB for a container's log, because that is where the reason of a failure is.

### 3.3 Container Metrics: CPU, Memory, and Network I/O

`docker.inventory` lists containers, images and volumes. When the page asks for load, it takes one sample with `docker stats --no-stream --format json` and matches it by name and by long and short identifier. A container without a sample is "not measured". The page asks again every five seconds while load is shown.

### 3.4 Docker Hub Timeouts

- **Problem**: Docker Hub limits anonymous downloads and times out.
- **Solution**: Base images named in the Dockerfile are fetched before the build. When Docker Hub does not deliver, the agent takes the official image from `mirror.gcr.io` or `public.ecr.aws` and gives it its own name locally. A build is tried again only when its error is one of the network.

### 3.5 The Approved Files Are Built as They Are

Nothing in the agent writes or changes a file a plan names. An earlier version corrected a Dockerfile before building it, so what ran was not what anybody had approved. Today a file that does not work is reported with the exact output, and the correction is a new version of the file, which somebody can see.

### 3.6 Which Port on the Computer

The port the application listens on stays what it is. For a single container, the agent publishes it on the same port of the computer, or the next free one when that is taken, and says which. For Compose, a taken port is a failure that names it.

### 3.7 Is It Working?

- **A container**: its own health check when it has one, otherwise an answer over HTTP on the published port, or a TCP connection for something that does not speak HTTP.
- **A cluster**: `kubectl rollout status` for every workload, and on a failure the events and the logs, also of a container that has restarted.
- **Waiting time**: two minutes by default and at most ten, plus what a build takes.

### 3.8 Images for a Cluster

An image for a cluster on this computer (kind, minikube, k3d, Docker Desktop) is loaded into it. Any other cluster gets it from a registry, and only when the image's name says which one. Nothing is sent to Docker Hub by default. A step can go back to an earlier version by the image it had, without building.

### 3.9 Values and Secrets

Values come from the environment in ForgeOps and the vault, or from the project's `.env` when ForgeOps has none. Docker gets them as environment variables, a cluster as a Secret, AWS as parameters. They are masked in everything that is logged. A value that is missing is named before anything is started.

### 3.10 What Has Been Measured

This section used to compare build times of a BuildKit client that lived in the server. That client is gone, and its numbers with it. Builds run with the Docker of the owner's computer and its cache. No measurement of them exists yet, so none is given.

---

## 4. Codebase Indexing

```
The project's folder
  |
  v
[ recursive_scanner.go ]
  ├── leaves out .git, node_modules, .pytest_cache, .ruff_cache, .forgeops-rollback
  ├── never opens .env (but .env.example), *.pem, ~/.ssh, ~/.aws
  └── leaves out binaries and files over 1 MB, and lists them
  |
  v
[ secretscan: gitleaks rules ] -> the secret is replaced by FORGEOPS_REDACTED:<kind>:<hash>
  |
  v
[ langdetect, frameworks, entrypoints, symbols, depgraph ]
  ├── languages, manifests, package managers, frameworks with where they were read
  ├── functions and classes by their declaration lines (Go, Python, JavaScript, TypeScript)
  └── imports, resolved to files where possible
  |
  v
[ artifactcheck ] -> what docker compose, kubectl, helm, yamllint and trivy say about files that exist
  |
  v
POST /api/v1/analysis/codebase/{project_id}/index  (with the device token, over mTLS)
  ├── file_tree, file_contents (redacted only), file_dependencies, scan_artifact_validations
  ├── analysis_reports: the inventory and the score
  └── embeddings, only when a model for them is configured
```

### 4.1 Local Static Scanning (`agent/internal/scanner/`)

- **Redaction before sending**: A report without a redactor cannot be built. The hash of a file is taken from its redacted text, so that nothing derived from a secret leaves the computer.
- **What belongs to the project**: What the project's `.gitignore` files leave out is left out here as well, nested ones included, so a build folder neither counts in the score nor reaches the model.
- **A full report** replaces the index of the project. A partial one, from `watch`, changes only the files it names.

### 4.2 Functions, Classes and Imports

- Declarations are found by line, with a pattern for each of four languages. The binary also carries tree-sitter grammars as WebAssembly, checked by checksum, but they do not give it a syntax tree yet.
- An import that points to a file of the project is resolved. One that points to a library is kept as unresolved, so that a later scan can resolve it.

### 4.3 Vectors

`EMBEDDING_BACKEND` is `none` by default, and then no vectors are made. With `voyage` or a local model, every chunk gets one, within ten seconds for a scan; a provider that does not answer in time costs the vectors and not the scan. Nothing searches them today: the engineer reads the whole project (section 11.3).

---

## 5. Multi-Tier Readiness Scoring Engine

```
+-------------------------------------------------------------------------------+
|                     INDEX EVIDENCE (core/index_evidence.py)                   |
|     paths, contents without secrets, frameworks, what external tools said     |
+-------------------------------------------------------------------------------+
                                      |
                                      v
+-------------------------------------------------------------------------------+
|                       READINESS ENGINE (core/readiness.py)                    |
|                                                                               |
|  1. Containerization         weight 25    7 checks                            |
|  2. CI configuration         weight 20    7 checks                            |
|  3. Orchestration            weight 15   10 checks                            |
|  4. Environment              weight 15    8 checks                            |
|  5. Security                 weight 15    6 checks                            |
|  6. Infrastructure as code   weight 10    3 checks                            |
+-------------------------------------------------------------------------------+
                                      |
                                      v
+-------------------------------------------------------------------------------+
|   per category: earned / possible points · overall: weighted sum, 0 to 100    |
|   from 80: production ready · from 50: needs improvement · below: blocked      |
+-------------------------------------------------------------------------------+
```

### 5.1 Why Readiness Is NOT an LLM Call

- **The same project gets the same score**, and every point can be explained.
- **It is there at once**, needs no key and no network, and sends nothing anywhere.
- **A text in the project cannot talk to it.** It reads files, it does not follow them.

The engineer explains a finding when somebody asks. It does not decide the score.

### 5.2 Deterministic Evaluation

Each category earns points out of those that apply:

```python
category = earned / possible              # partial points count
overall = sum(weight * category)          # 25, 20, 15, 15, 15, 10
```

A check the project or the chosen plan has no use for is taken out of `possible` instead of failing.

#### Detailed Check Catalog

1. **Containerization**: `dockerfile_present`, `multi_stage`, `non_root`, `base_pinned`, `healthcheck_present`, `matches_project_runtime`, `dockerignore_present`
2. **CI configuration**: `ci_pipeline_present`, `automated_tests_present`, `lint_configuration_present`, `pipeline_stages_declared`, `pipeline_runs_tests`, `pipeline_actions_pinned`, `ci_builds_an_existing_dockerfile`
3. **Orchestration**: `kubernetes_manifests_present`, `helm_chart_present`, `compose_file_present`, `kubernetes_resource_limits_declared`, `probes_declared`, `image_tags_pinned`, `containers_unprivileged`, `manifests_are_valid`, `images_are_built_here`, `artifacts_pass_their_validators`
4. **Environment**: `env_example_present`, `no_committed_env_file`, `centralised_configuration`, `dependency_manifest_present`, `every_imported_package_is_declared`, `no_unused_declared_packages`, `declared_versions_are_pinned`, `env_example_matches_the_deployment`
5. **Security**: `dockerfile_no_baked_secrets`, `security_policy_present`, `secret_scanning_configured`, `no_secrets_found_by_scan`, `dependency_lockfile_present`, `no_committed_key_material`
6. **Infrastructure as code**: `iac_sources_present`, `iac_provider_lock_present`, `iac_remote_state_configured`

---

## 6. Planning and Writing: the Engineer

```
POST /projects/{id}/plans            a plan exists only when there is a score
  |
  v
POST /plans/{id}/consult             questions with recommendations, settled topics with reasons
PUT  /plans/{id}/answers             the owner decides
  |
  v
POST /plans/{id}/files               files, details, steps; every decision accounts for itself
PUT  /plans/{id}/files               the owner keeps, drops, adjusts
  |
  v
POST /plans/{id}/prompt              written on request
PUT  /plans/{id}/prompt              the owner's edit; its sections decide what is written
  |
  v
POST /generation/runs                write -> check -> correct (at most twice) -> review -> change set
```

### 6.1 Contracts Instead of Hope

What the model answers is checked twice: against a contract ([`plan_contract.py`](../../backend/src/core/plan_contract.py)) and against the project. An answer that does not fit goes back with the exact complaint, up to three tries for one question, and a busy provider is waited for up to four times.

- **Questions**: four to ten, with two to seven options each. Target, packaging, scaling and recovery are always asked. Eight more topics are asked, or settled with a reason.
- **Evidence**: a quoted line is looked up in the file it is said to come from.
- **Files**: up to 32, up to eight steps. Paths are safe and unique. A step refers only to files of the plan or of the project.
- **Account**: every decision that asks for something names the files that carry it out, or says why none is needed.

### 6.2 What the Writer Is Told

The prompt has at most 120,000 characters. Under `## Files` it has a section for each file; when the owner edits it, those sections decide what is written. With it travel the project (240,000 characters, section 11.3), what was remembered about the owner's way of working, and for AWS what ForgeOps does around a module.

### 6.3 The Checks

[`gate.py`](../../backend/src/generation/gate.py) and [`artifact_checks.py`](../../backend/src/generation/artifact_checks.py) look at the files without a model:

- the syntax of YAML, JSON, Dockerfiles, OpenTofu, Kubernetes manifests, Kustomize and charts. Several settings of an OpenTofu block in one line are spread over lines by code ([`hcl.py`](../../backend/src/core/hcl.py)) and need no second answer;
- every path that is copied exists and is not left out by an ignore file;
- a non-root user can write where the application has to;
- services, volumes, networks and variables that are mentioned are declared; ports agree;
- a service does not start before its database accepts connections;
- no blank is left to fill in, and no credential is written down;
- image tags and action versions exist, looked up where they are published ([`references.py`](../../backend/src/generation/references.py));
- for AWS, what `module_problems` in [`aws_module.py`](../../backend/src/core/aws_module.py) knows about the module.

A finding blocks a file or is advice. A correction is compared with the file it replaces. One that makes an error go away by giving up a non-root user, a health check or a pinned version is reported.

### 6.4 The Stages of an Automatic Run

```
G1_blueprint     everything the plan needs is here (accounts, tokens, an agent)
G2_artifact      the files are written, checked and put into the project
G3_consistency   they fit together
deliver_1 ... n  one stage for each step that runs by itself
github_release   when a step publishes to GitHub
vercel_deploy    when a step deploys to Vercel
G7_verification  it really runs; a signed receipt says what was looked at
```

The names are kept from an earlier version, where the four stages between G3 and G7 were always the same. Now they are the plan's own steps. A failure goes to the engineer with its exact output; the files that caused it are written again; and the run goes on at the first stage that delivers one of them. Three times at most. When ForgeOps saw the cause itself, because the agent went away, or Docker, a tool, the account or the state bucket is missing, [`known_cause`](../../backend/src/engineer/diagnosis.py) says so and no model is asked.

---

## 7. Governance Chokepoint, Blast Radius, and Rollback System

```
A change (files, a delivery, a plan of OpenTofu, a restart, GitHub, Vercel)
  |
  v
[ governance/chokepoint.py ]
  |
  +--> 1. admit: the caller, the project, the organisation
  +--> 2. OPA: allow · deny · require_approval · require_second_person
  +--> 3. compile what will be done, and its blast radius: allow · warn · block
  +--> 4. an approval, where the rule, the environment or the radius asks for one
  +--> 5. one audit row, in the same transaction
  +--> 6. what is needed to undo it (30 days, once)
  +--> 7. a signed envelope for one agent
  |
  v
[ the agent ]  checks it, keeps a backup of every file it touches, does it, reports
```

### 7.1 The Mutation Chokepoint

- **There is no other path.** `scripts/check-chokepoint.sh` reads both code bases and fails when a module reaches the agent or a mutation without going through it. In the agent, the package that writes files is one that Go's compiler lets nobody else import.
- **One record for each transit**, committed with the change itself. A failed audit entry aborts the change.
- **Looking is not a change.** Reading an inventory or a log is a signed command too, and ForgeOps' own rules can refuse it. It needs no approval, leaves no audit row, and is not put to rules of one's own.

### 7.2 Blast Radius

$$B = \sum_r w(\text{action}_r) \cdot c(\text{class}_r)$$

with $w$ = 1 for creating, 2 for changing, 5 for replacing, 8 for deleting, and $c$ = 3 for something that stores data and for IAM, 2 for networks and unknown kinds, 1 for computing.

| What is counted                                 | How                                                                             | Verdict                                                                                      |
| :---------------------------------------------- | :------------------------------------------------------------------------------ | :------------------------------------------------------------------------------------------- |
| Files of a change set                           | every one is of an unknown kind: a new one 2, a changed one 4, a deleted one 16 | from 10 a person is asked; from 64 it is blocked, but only when something is deleted         |
| A delivery, a restart, an infrastructure plan   | 4 for each file a delivery applies; one action of 4 for the others              | the same                                                                                     |
| Any OpenTofu plan on the page **Plan analysis** | every resource by its kind                                                      | from 10 it warns, from 25 it blocks; replacing or deleting something that stores data blocks |

A plan ForgeOps makes itself is therefore not judged by this number. It is judged by a person, who sees every resource, its price and what would be deleted, and it goes on by itself only when it changes nothing or is no more than a new version (section 13.3).

### 7.3 The Rules

- **ForgeOps' own** are the files in [`policies/agent/`](../../policies/agent): approvals, times and paths a project may set, the exemption for documentation, and how everything is put together. They are built into a bundle and published when the backend starts. Each agent gets it and holds commands against it.
- **An organisation's own** are written on the Policies page from a sentence. The engineer writes Rego, explains it, and proposes examples; the answers to the examples come from the OPA that decides ([`rules.py`](../../backend/src/policies/rules.py)). A rule can answer `allow`, `deny`, `require_approval` or `require_second_person`, sees the kind of change (one of 16), the environment, the time, the files and the asker's role, and nothing else. It cannot reach a network, roll dice or read a clock of its own.
- **Together**: `added.rego` takes the strictest answer. A rule of one's own can never allow what ForgeOps' own rules deny.
- **Without a rule**, a change waits for a person when its radius warns, when the environment is production or not named, or when a file is deleted.

### 7.4 Backups (`.forgeops-rollback`)

Before the agent writes a set of files it checks every file against the hash it was read with, and writes nothing if one differs. Then it copies what it will overwrite to `.forgeops-rollback/backups/<UTC time>/` and writes each file through a temporary one. A failure half way puts everything back. Undoing an applied change works once, from the Approvals page, and is a change of its own with its own audit entry.

---

## 8. Zero-Leakage Vault and Ephemeral Secrets Management

```
+-----------------------------------------------------------------------------------+
| THE PAGE: a value for an environment, in the vault or in a plan                    |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
| BACKEND: POST /api/v1/secrets                                                     |
| 1. sealed with AES-256-GCM, under a key that exists only in the environment       |
|    (LOCAL_SECRET_SEAL_KEY), or put into your own Infisical project                |
| 2. the row keeps the sealed value, the name and the environment                   |
| 3. no route returns a value; lists show names                                     |
+-----------------------------------------------------------------------------------+
                                          |
                                          | a deployment into that environment
                                          v
+-----------------------------------------------------------------------------------+
| SIGNED COMMAND: opened for one command to one agent, valid five minutes           |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
| AGENT: environment variables of a container, a Secret in the cluster, or          |
|        Parameter Store in AWS. Masked in every output. No file with values.       |
+-----------------------------------------------------------------------------------+
```

### 8.1 Why `.env` Files Fail Security Audits

- **They get committed.** One missing line in `.gitignore` is enough.
- **They get copied into images** by `COPY . .` and stay in a layer.
- **They lie on disks and in backups** without protection.

ForgeOps does not make one. A `.env` a project has already is used on the owner's computer when ForgeOps holds no value of that name, is never read by the scan, and the score takes points off for one that is committed.

### 8.2 Model Keys, Tokens and Accounts

The keys of AI providers, GitHub's and Vercel's tokens and the secret half of an AWS key are sealed in the same way and used where they are needed: by the server for GitHub, Vercel and the model, by the agent for AWS. An AWS login of the owner's computer is not stored at all, only its name.

---

## 9. Models and Routing

```
A question of the engineer, a file, a diagnosis
  |
  v
[ GENERATION_DEFAULT_ENDPOINTS ]           gemini-3.8-flash → gemini-3.6-flash → gemini-2.5-flash
                                           → gemini-3.5-flash-lite
A remark, a summary
  |
  v
[ EVERYDAY_ENDPOINTS ]                     gemini-3.1-flash-lite → gemini-3.5-flash-lite
```

### 9.1 What Leaves the Computer

The text of the project goes to the provider of the model, with secrets taken out on the computer and again from every prompt. A value the application needs is shown to a model by its name only. With a free Google key, Google may use what it gets to improve its products; with a key whose project has billing turned on, it does not. Everything else stays in the installation. A document that says no code leaves the computer describes an older version.

### 9.2 When a Model Is Slow

A hosted model can be silent, pause, or think for minutes. When the first says nothing for 40 seconds, or thinks for 120 without writing, the next one is asked as well, and whoever begins first writes ([`generation_port.py`](../../backend/src/ai/generation_port.py)). One that had begun before and was the better choice gets a moment longer, because its work is paid for. One that is used up for the day is passed over. A model somebody picked on the page is never replaced by another one.

### 9.3 Tiers

`backend/config/model-tiers.yaml` describes six tiers for `POST /api/v1/ai/complete` and for providers somebody adds, each with a primary, a secondary, one of another vendor and one that can be hosted oneself, where there is one: `high_coding`, `high_analysis`, `medium`, `medium_value`, `low_logs` and `self_hosted`. A circuit breaker opens after five failures in 30 seconds and tries again after 60. Plans, files, reviews and repairs do not go through the tiers but through the lists above. Local models (Ollama) are off by default and too small for most projects.

---

## 10. Summary Matrix: Component Interactions and Technologies

| System Component      | Technology Stack                                | Network & Security Boundary                               | Core Responsibility                                                            |
| :-------------------- | :---------------------------------------------- | :-------------------------------------------------------- | :----------------------------------------------------------------------------- |
| **Web Frontend**      | Next.js 16.3, React 19.2, TanStack Query        | Browser to backend; token in memory only                  | Planning, approvals, what runs, rules, incidents, the engineer beside the page |
| **Control Plane API** | FastAPI 0.139, Python 3.13, SQLAlchemy 2.0      | Loopback; asks Cerbos and OPA before every change         | Score, plans, governance, deployments, incidents                               |
| **Agent listener**    | The same application under TLS 1.3              | Client certificate and device token required              | Connection of the agents                                                       |
| **Worker**            | ARQ 0.26 on Redis                               | Calls the API with the rights of who started the run      | Automatic runs                                                                 |
| **Identity Provider** | Authentik 2026.5.6                              | Own database in the same PostgreSQL server                | Signing in                                                                     |
| **Policy Engines**    | OPA 1.4.2 and Cerbos 0.54.0                     | Loopback; no answer means no                              | What may be changed; what a role may do                                        |
| **Persistence Store** | PostgreSQL 17 with pgvector                     | Two roles, the application's cannot rewrite the audit log | 55 tables                                                                      |
| **Queue and Cache**   | Redis Stack 7.4                                 | Loopback                                                  | Queue, delivery to agents, limits, caches                                      |
| **Agent**             | Go 1.26, static binary                          | Connects out; no listening port                           | Reads and writes the project, delivers, AWS                                    |
| **Infrastructure**    | OpenTofu 1.12.5, AWS SDK for Go                 | On the owner's computer, with the owner's login           | Plans, prices, applies and watches AWS                                         |
| **AI model**          | Google Gemini, other providers by configuration | HTTPS to the provider; secrets taken out first            | Proposals: questions, files, diagnoses, rules                                  |

---

## 11. Code-Level Algorithmic Blueprint & Formal Properties (Teacher Defense Guide)

---

### 11.1 Integrity of a Command

A command is an envelope $e$ with ten members (section 2.5). Its signature is

$$\sigma = \text{HMAC-SHA256}\big(k_d,\; P \parallel \text{0x00} \parallel \text{JCS}(e)\big)$$

where $k_d$ is a random 32-byte key of device $d$, $P$ is the fixed text `forgeops-envelope-v1`, and $\text{JCS}$ is the canonical JSON of RFC 8785.

- **Canonical bytes** make sure that two programs sign and check the same thing. Server (Python) and agent (Go) are tested against the same corpus of examples.
- **The prefix** separates this use of the key from the other one, an approval answered on the device.
- **A symmetric key** is enough here: one server signs, one device checks, and neither can speak for another device. The key is made at pairing, travels over TLS once, and lies sealed in the database and in the device's keychain.
- **Integers only**, up to $2^{53}-1$, because both sides have to write them the same way.

Forging a command without $k_d$ is as hard as forging HMAC-SHA256.

### 11.2 Replay Protection

```
[ envelope arrives ]
        |
        v
 schema ok? ── no ──> refuse
        |
 now <= not_after, and not_after - now <= 300 s (± 60 s)? ── no ──> refuse
        |
 signature equal (constant time)? ── no ──> refuse
        |
 digest of the rules = mine? ── no ──> refuse (and fetch the new ones)
        |
 seq > last seq of this device? ── no ──> refuse
        |
 nonce not seen? ── no ──> refuse
        |
        v
 keep seq and nonce, then check the operation, the approval and the rules
```

- **Lookup** of a nonce: $\mathcal{O}(1)$. The guard keeps up to 8,192 of them and has to cover the time an envelope lives.
- **After a restart** the agent learns the number from the first envelope it accepts. The server's own reservation of each nonce in Redis covers the time before.

### 11.3 What the Model Reads: the Dossier

The project's text is larger than what a model reads well, so [`project_dossier.py`](../../backend/src/core/project_dossier.py) chooses:

1. first an overview: the tree, the facts a deployment turns on (ports, variables by name, databases, background work, health addresses, migrations, machine learning, local files) with the line each was read from;
2. then the contents, in the order: what already deploys it, what builds it, what starts, configuration, the rest, tests, documentation; within a group, files nearer to the root come first;
3. until 240,000 characters are used. What did not fit is named, so that the model knows that it exists.

Files a failure mentions come before everything else. Lock files and generated files are left out. This is an ordering and not a search: no vectors are asked.

### 11.4 The Audit Chain

For each organisation, rows are chained:

$$h_n = \text{SHA-256}\big(\text{JCS}(\text{fields}_n) \parallel h_{n-1}\big)$$

Writing is serialised by a lock per organisation, so there is one previous row and no fork. Changing a row invalidates its hash and every later one, and deleting one leaves a gap in the numbers. The application's database role may neither change nor delete, and a trigger refuses both. `GET /api/v1/audit/verify`, for an administrator, computes the chain again and names the first row that does not fit.

### 11.5 Where the Agent Reaches Docker

| Dimension     | Windows                                    | Linux / macOS                                   |
| :------------ | :----------------------------------------- | :---------------------------------------------- |
| **How**       | the `docker` program, by its argument list | the same                                        |
| **Behind it** | Docker Desktop's pipe `docker_engine`      | the socket of the Docker daemon                 |
| **Rights**    | those of the person who started the agent  | those of the person, usually the group `docker` |
| **Ending it** | the process that was started               | its whole process group                         |

No component of ForgeOps' own stack has access to that Docker.

### 11.6 Streaming Process Execution (`RunWithStreaming`)

```
[ docker, kubectl, helm, tofu ]
        | bytes
        v
[ line splitter ] ── keeps the tail for the report
        | lines, secrets masked
        v
[ progress message over the agent's WebSocket ]
        |
        v
[ backend-agent ] ── Redis channel of this command ──> [ backend ]
        |
        v
[ server-sent events to every page that watches ]
```

- **Many lines at once**: only what changes on a page is drawn; the log of an automatic run stops at 5,000 lines.
- **A program that ends badly**: the exit code and the last lines are the result.
- **Cancelling**: the context of the command ends the program and what it has started.

---

## 12. GitHub: Commits Without a Clone

[`github_publish.py`](../../backend/src/deployments/github_publish.py) works with GitHub's Git Data API:

### 12.1 The Protocol

```
1. The branch and its tree        GET git/ref..., git/commits/{sha}, git/trees/{sha}?recursive=1
2. Compare                        Git's own checksum of each file with the tree
3. Send what differs              small texts inside the tree request, the rest as POST git/blobs
4. One tree, one commit           POST git/trees (base_tree), POST git/commits
5. Move the branch, or open       PATCH git/refs/heads/{branch} (force: false)
   a pull request                 or a new branch and POST pulls
6. Ask whether it is there        the commit is on the branch, or ends the open pull request
```

- A file the project does not have is left alone. The commit adds nothing of ForgeOps' own to the repository.
- When nothing differs, no commit is made. A run that stopped half way can be repeated.

### 12.2 Empty Repositories and Moved Branches

A repository without a commit gets its first file through another request, because Git has no tree to start from. A branch that somebody moved in the meantime is not overwritten: the commit is made again on the new head.

### 12.3 Making a Repository

A repository can be made while a step is set up, private unless somebody chooses otherwise, through `POST /api/v1/integrations/github/repositories`. The account is connected with GitHub's own page or a token, and the token is sealed.

---

## 13. AWS: From the Account to the Bill

Everything in AWS is done by the agent, with the AWS SDK and OpenTofu, on the owner's computer. The reasoning is in [the design](../superpowers/specs/2026-12-23-aws-design.md).

### 13.1 The Account

- **Three ways in**: AWS's own page in the browser (`aws login`, AWS CLI 2.32 or newer), a login the computer has, or an access key whose secret half is sealed. A role in another account can be taken on.
- **A look before anything**: who this is and whether it is the root user, which regions may be used, how far away they are, what is there, what the login may not do, and prices.
- **The region is the login's own**, or one the owner chooses. No region is written into the code or a file.
- The account is bound to the login it was tried with. A profile that later points to another account is refused.

### 13.2 The Module

The engineer writes an OpenTofu module for this project. ForgeOps gives it `name`, `environment`, `region`, `secrets_path` and one `image_<name>` for each image, and keeps its state in a private, versioned, encrypted bucket of the account. When somebody deleted that bucket, the next plan stops and the next look at the account says so. It can be made again on the Integrations page, once what is left of the project is deleted in the AWS console, because a new bucket knows nothing of it. Before anybody is asked, [`module_problems`](../../backend/src/core/aws_module.py) refuses a fixed region, credentials in a file, a backend that would forget what was made, a size Fargate does not have, and programs that would run on the owner's computer.

### 13.3 Plan, Price, Yes, Apply

```
iac.plan    tofu init -> tofu validate -> build the images -> tofu plan -> price every resource
              |
              v
           every resource, the monthly price, the price when it has scaled to its limit,
           and what is deleted; anything without a price is named
              |
              v
           a yes to the digest of exactly this plan
              |
              v
iac.apply   push the images -> values to Parameter Store -> tofu apply <plan>
            -> upload a website -> wait until everything is steady and answers
```

A plan that changes nothing is only used to look whether everything runs. A plan that is only a new version needs no new yes either, unless the environment asks for one: nothing changes but an ECS task definition and its service, a Lambda function and its alias, or files in a bucket, and the month costs no more than before ([`only_a_new_version`](../../backend/src/deployments/infrastructure.py)).

### 13.4 Afterwards

Status, load of two weeks, logs and the real bill come from AWS when somebody asks (Cost Explorer charges one cent for each question, and ForgeOps never asks it by itself). Restart, pause, deploying the current code, going back to an earlier image, changes in one's own words, and taking everything down are buttons. Every five minutes the watchman looks; what is wrong twice in a row becomes an incident. An environment that still has something in AWS cannot be deleted.

### 13.5 What Is Proven

`agent/internal/executor/pretend_aws_test.go` takes a small shop from an empty account to an empty account, with the real OpenTofu, AWS provider, Docker and registry, against `scripts/ci/pretend_aws.py`. It runs in CI. **No real account has been used yet.**

---

## 14. Vercel

[`autonomous_gates.py`](../../backend/src/deployments/autonomous_gates.py) deploys a step to Vercel through its API:

1. **Rules first**: publishing is a change like any other and may wait for a person.
2. **Variables**: the values of the environment are put into the Vercel project, encrypted there, for production and preview.
3. **Files**: each is sent with its SHA-1, and one Vercel has is not stored again.
4. **Deployment**: `POST /v13/deployments`, then followed until it is `READY` or failed.
5. **The address**: the assigned production address is asked, redirects are followed, and Vercel's login or a page that wants a sign-in counts as not reachable.

A token is given on the Integrations page, sealed, and never put into the browser's storage. What a project needs for Vercel, such as rewrites for a single page application, is a file the engineer proposes like any other.
