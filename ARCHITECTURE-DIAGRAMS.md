# ForgeOps — Architecture Diagrams

> Written for ForgeOps as it was on 2026-12-24. Every box corresponds to code that
> exists, and the numbers were counted again in the tree on 2027-01-02.
>
> **Current state:** Phase 0 is complete, and Phases 1 and 2 are in progress. AWS is built and proven against a simulated
> account; in a real one, a Lambda function has run. See [`PROGRESS.md`](PROGRESS.md) for the evidence.

---

## Canonical System Architecture (Comprehensive Unified Flowchart)

The whole system on one page, with what each part does, is here:

👉 [**`docs/architecture/FORGEOPS_CANONICAL_ARCHITECTURE.md`**](docs/architecture/FORGEOPS_CANONICAL_ARCHITECTURE.md)

How a deployment is planned, written, delivered and repaired, step by step, is in
[How a deployment is made](docs/architecture.md#how-a-deployment-is-made).

---

## How to view and export these

The diagrams are [Mermaid](https://mermaid.js.org). Three ways to render them:

| Method                        | How                                                                            |
| :---------------------------- | :----------------------------------------------------------------------------- |
| **VS Code / Kiro**            | Install "Markdown Preview Mermaid Support", then open Preview (`Ctrl+Shift+V`) |
| **Browser (best for slides)** | Paste the code block into <https://mermaid.live> → Actions → PNG/SVG           |
| **GitHub**                    | Renders automatically if you commit the file                                   |

For presentation slides, use mermaid.live and export **SVG**. It stays sharp when projected.

---

## Diagram 1 — System Architecture

**What this shows:** the three components, the services behind them, what is outside, and the four layers that keep the AI
from doing anything by itself.

**What to say:** _"Three components. A Next.js frontend in the browser, a FastAPI backend that plans with an AI model and
decides with rules, and a Go agent on the owner's own computer. The agent matters because the AI never touches anything. It
proposes files; the agent carries out named operations, after the rules and, where they ask for it, a person said yes."_

```mermaid
graph TB
    subgraph BROWSER["Browser"]
        UI["<b>Next.js 16 Frontend</b><br/>25 pages · 27 feature modules<br/>access token in memory only"]
    end

    subgraph IDP["Identity"]
        AK["<b>Authentik</b><br/>OIDC with PKCE"]
    end

    subgraph BACKEND["FastAPI Backend — 30 domains · 216 operations"]
        API["<b>API surface</b><br/>projects · plans · approvals<br/>deployments · cloud · incidents<br/>policies · secrets · audit"]
        ENG["<b>Engineer</b><br/>questions · files · prompt<br/>diagnosis · rules · remarks"]
        WRITE["<b>Writer</b><br/>write · check · correct · review<br/>no templates"]
        CHOKE["<b>GovernanceChokepoint</b><br/>every change passes here"]
        ROUTE["<b>Models</b><br/>a list, and the next one<br/>when one is slow or used up"]
        AUDIT["<b>Audit Chain</b><br/>hash-linked, tamper-evident"]
        WATCH["<b>Watchman</b><br/>looks at AWS every 5 minutes"]
    end

    WORKER["<b>Worker</b> (ARQ)<br/>Automatic: the same plan<br/>without the clicks"]

    subgraph POLICY["Policy Engines"]
        OPA["<b>OPA</b> (Rego)<br/>may this be changed?<br/>ForgeOps' rules and your own"]
        CERB["<b>Cerbos</b> (YAML)<br/>may this role do this?"]
    end

    subgraph DATA["State"]
        PG[("<b>PostgreSQL 17</b><br/>55 tables · 47 migrations")]
        RD[("<b>Redis Stack 7.4</b><br/>queue · limits · caches<br/>commands to the agents")]
        VAULT["<b>Vault</b><br/>AES-256-GCM, or Infisical"]
    end

    subgraph MACHINE["The owner's computer"]
        subgraph AGENT["Go Agent — one signed static binary · 25 packages"]
            CONN["session · connection<br/>WebSocket over mTLS, opened<br/>by the agent"]
            ENVL["envelope<br/>HMAC-SHA256, number, nonce,<br/>five minutes"]
            APOL["policy<br/><b>OPA as a Go library</b><br/>ForgeOps' rules again"]
            EXEC["executor<br/><b>38 named operations</b>"]
            SCAN["scanner · secretscan<br/>reads the project,<br/>takes secrets out"]
            FOPS["fileops · mutate<br/>backup of every file,<br/>byte-exact undo"]
            CLOUD["cloud · iac<br/>AWS, OpenTofu 1.12.5"]
        end
        FS[("The project<br/>+ backups")]
        TOOLS["Docker · kubectl · Helm"]
    end

    LLM["<b>Google Gemini</b><br/>with the owner's key"]
    AWS["<b>AWS</b><br/>and others through OpenTofu"]
    GHV["<b>GitHub · Vercel</b>"]

    UI -->|"1. OIDC login"| AK
    UI -->|"httpOnly session cookie<br/>short-lived token"| API
    API -->|"checks the token"| AK
    API --> CERB
    API --> ENG
    ENG --> WRITE
    ENG --> ROUTE
    WRITE --> ROUTE
    ROUTE -->|"the project's text,<br/>secrets taken out"| LLM
    WRITE --> CHOKE
    WORKER --> API
    API --> CHOKE
    WATCH --> CHOKE
    CHOKE --> OPA
    CHOKE --> AUDIT
    CHOKE --> VAULT
    AUDIT --> PG
    API --> PG
    CHOKE --> RD
    WORKER --> GHV
    RD <-->|"<b>signed commands, results</b><br/>JSON-RPC 2.0 over mTLS"| CONN
    CONN --> ENVL
    ENVL --> APOL
    APOL --> EXEC
    EXEC --> FOPS
    EXEC --> TOOLS
    EXEC --> CLOUD
    EXEC --> SCAN
    CLOUD --> AWS
    SCAN --> FS
    FOPS --> FS

    classDef built fill:#d4edda,stroke:#28a745,stroke-width:2px,color:#000
    classDef security fill:#fff3cd,stroke:#e0a800,stroke-width:3px,color:#000
    classDef infra fill:#d1ecf1,stroke:#17a2b8,stroke-width:2px,color:#000
    classDef external fill:#f8d7da,stroke:#dc3545,stroke-width:2px,color:#000

    class UI,API,ENG,WRITE,ROUTE,WATCH,WORKER,SCAN,CONN,FOPS,CLOUD built
    class CHOKE,OPA,CERB,ENVL,APOL,EXEC,AUDIT security
    class PG,RD,VAULT,AK infra
    class LLM,AWS,GHV external
```

**Legend**

| Colour        | Meaning                                                                  |
| :------------ | :----------------------------------------------------------------------- |
| 🟩 Green      | Application code                                                         |
| 🟨 **Yellow** | **What decides and what records it.** These are the point of the project |
| 🟦 Blue       | Infrastructure, all containers pinned by digest                          |
| 🟥 Red        | Outside: what ForgeOps talks to and does not control                     |

### The four security layers, in one line each

1. **`GovernanceChokepoint`**: every change in the system goes through one function. `scripts/check-chokepoint.sh` reads the code
   of both runtimes and fails when there is a way around it.
2. **Rules asked twice.** Cerbos answers whether the role may, OPA whether the change may. The agent asks ForgeOps' own rules
   again. Property test Q-06 holds both evaluators against the same examples.
3. **Signed commands.** Every command to the agent carries an HMAC-SHA256 signature with a key of that one device, a number
   that only grows, a one-time nonce and an expiry of five minutes.
4. **Named operations only.** The agent knows 38 operations. None of them runs a command line somebody else wrote.

---

## Diagram 2 — The End-to-End Flow

**What this shows:** how one project travels from "no deployment files" to files written, approved, checked on disk and taken
back byte for byte. These are the 14 steps of `frontend/e2e/journey.spec.ts`, which CI runs with a browser, a real Authentik,
a real agent and a scripted AI.

**What to say:** _"This is one test that crosses every component. Each step asserts something real: an HTTP status, a database
row, or bytes on disk, never only text on a screen. It also writes a rule in the user's own words and shows that the rule
stops what it is about."_

```mermaid
flowchart TD
    START(["A project without deployment files"]) --> S1

    S1["<b>Step 1 — Log in</b><br/>a real browser against a real Authentik"]
    S2["<b>Step 2 — Create the project</b><br/>stored, and read back"]
    S3["<b>Step 3 — Pair the agent</b><br/>six-character code, one use"]
    S4["<b>Step 4 — The agent is live</b><br/>active, and its heartbeat is fresh"]
    S5["<b>Step 5 — The score</b><br/>six categories with their findings"]
    S6["<b>Step 6 — Plan, and write the files</b><br/>questions, files, prompt, writing"]
    S7["<b>Step 7 — The stream</b><br/>events in the documented order"]
    S8["<b>Step 8 — The difference</b><br/>change set, both view modes"]
    S9["<b>Step 9 — A person agrees</b><br/>with a comment"]
    S10["<b>Step 10 — Files on disk</b><br/>with the recorded hashes"]
    S11["<b>Step 11 — Backups</b><br/>for every overwritten file"]
    S12["<b>Step 12 — The audit chain</b><br/>who did what"]
    S13["<b>Step 13 — A rule of one's own</b><br/>stops what it is about, until it is switched off"]
    S14["<b>Step 14 — Taken back</b><br/>every file byte for byte"]

    S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> S8 --> S9 --> S10 --> S11 --> S12 --> S13 --> S14
    S14 --> DONE(["Nothing left behind"])

    GATE{{"<b>Nothing is applied<br/>without a yes</b>"}}
    S9 -.-> GATE
    GATE -.-> S10

    classDef step fill:#d4edda,stroke:#28a745,stroke-width:2px,color:#000
    classDef gate fill:#ffe0e0,stroke:#dc3545,stroke-width:3px,color:#000
    classDef term fill:#cfe2ff,stroke:#0d6efd,stroke-width:2px,color:#000

    class S1,S2,S3,S4,S5,S6,S7,S8,S9,S10,S11,S12,S13,S14 step
    class GATE gate
    class START,DONE term
```

### Reading the steps

The steps share one project, one agent and one change set, so a step that fails stops the ones after it. How the last run
went is not written here, because that belongs to a run and not to a document: see the workflow **End-to-End Journey CI** for
the commit you look at.

Other suites cover what this one leaves out:

| Suite                                               | What it goes through                                                                                                    |
| :-------------------------------------------------- | :---------------------------------------------------------------------------------------------------------------------- |
| `frontend/e2e/aws.spec.ts`                          | A shop goes to AWS and back by clicking: account, plan with its price, yes, new version, going back, pause, taking down |
| `agent/internal/executor/pretend_aws_test.go`       | The same through the agent alone, in CI (`agent-aws`)                                                                   |
| `frontend/e2e/onboarding.spec.ts`                   | The first seven steps of somebody new                                                                                   |
| `frontend/e2e/printed-instructions.spec.ts`         | The commands the pages print really work                                                                                |
| `frontend/e2e/sse-paint.spec.ts`                    | What is written appears on the page while it is written                                                                 |
| `frontend/e2e/shell.spec.ts`, `forge-light.spec.ts` | Every page can be reached, going from one to the next is seen as a movement, and the light of the dark stage            |
| `agent/internal/executor/deliver_docker_test.go`    | Docker, with a real daemon                                                                                              |

### Three real defects found by running it

Worth having ready, because "what did the test actually catch?" is the natural follow-up. All three were found by the first
runs of the journey in August:

1. **The app never requested the `forgeops` scope** that carries the role claim its own token verifier requires. So no token
   from a real identity provider could ever be accepted, and every panel showed an authentication error to a user who _was_
   correctly signed in. Finding 87.
2. **The address of the identity provider is two addresses.** The backend reaches Authentik as `authentik-server:9000` inside
   the Docker network, and the browser reaches it on `localhost`. One address cannot serve both. Finding 85.
3. **Pairing returned 503 until an internal CA existed.** `make init-ca` and the setup script provide it.

None of those three would have been found by unit tests. They only appear when the whole system runs together.

---

## Quick reference — what's actually in the repo

_Counted 2027-01-02 in the working tree, not taken from the design documents._

| Component | Technology                 | Scale                                      | Tests                                               |
| :-------- | :------------------------- | :----------------------------------------- | :-------------------------------------------------- |
| Agent     | Go 1.26                    | 26 internal packages, 38 operations        | 142 files; coverage below 70 % fails                |
| Backend   | Python 3.13 / FastAPI      | 30 domains, 217 operations on 185 paths    | 321 files; coverage below 70 % fails                |
| Database  | PostgreSQL 17 / Alembic    | 55 tables, 47 migrations                   | migrated up and down by the integration tests       |
| Frontend  | Next.js 16 / React 19      | 25 pages, 27 feature modules               | 82 files; coverage below 90 % (branches 80 %) fails |
| Policy    | Rego + Cerbos YAML         | 7 Rego modules, 6 Cerbos resource policies | 4 Rego test files and one Cerbos matrix             |
| Scripts   | Bash / Python / PowerShell | 42 `check-*` scripts                       | —                                                   |

**The launcher brings up: 10 services** that this project counts as its own: PostgreSQL 17 + pgvector · Redis Stack 7.4 ·
OPA 1.4.2 · Cerbos 0.54.0 · Authentik server + worker · backend · ARQ worker · frontend · agent. It also names
`backend-agent` and `inngest`. Ollama starts only where somebody asks for it, with `--profile local-models`.

`docker-compose.yml` **declares 22 services** and the e2e overlay adds `agent`, for **23** in
the union the launcher actually uses. Only **11** of them belong to the default profile and
start with a bare `docker compose up`:

| Profile           | Services                                                                                                                      |
| :---------------- | :---------------------------------------------------------------------------------------------------------------------------- |
| _(default)_       | postgres · redis · opa · cerbos · authentik-server · authentik-worker · frontend · backend · backend-agent · worker · inngest |
| `local-models`    | ollama · ollama-secondary                                                                                                     |
| `observability`   | prometheus · grafana · mimir · loki · tempo · otel-agent · otel-gateway                                                       |
| `vault`           | infisical                                                                                                                     |
| `tools`           | agent-dev                                                                                                                     |
| _(e2e overlay)_   | agent                                                                                                                         |
| _(browser tests)_ | scripted-gemini, the played AI, from `docker-compose.scripted-ai.yml`                                                         |

That distinction is worth stating because it is easy to get wrong in both directions: a bare
`docker compose up` starts eleven services, and a `--profile observability` run starts eighteen.
All images are pinned by digest, not tag.

**The models that think.** Plans, files, reviews and repairs go through one list, remarks and summaries through another:

| Setting                        | Models, in order                                                               |
| :----------------------------- | :----------------------------------------------------------------------------- |
| `GENERATION_DEFAULT_ENDPOINTS` | gemini-3.8-flash · gemini-3.6-flash · gemini-2.5-flash · gemini-3.5-flash-lite |
| `QUESTION_ENDPOINTS`           | gemini-3.8-flash · gemini-2.5-flash · gemini-3.5-flash-lite · gemini-3.6-flash |
| `EVERYDAY_ENDPOINTS`           | gemini-3.1-flash-lite · gemini-3.5-flash-lite                                  |

**Six model tiers** in `backend/config/model-tiers.yaml` serve `POST /api/v1/ai/complete`, each with up to four levels
(primary → secondary → cross-vendor → self-hosted):

| Tier            | Primary          | Purpose                    |
| :-------------- | :--------------- | :------------------------- |
| `high_coding`   | gpt-5.6-sol      | Code generation            |
| `high_analysis` | claude-fable-5   | Reasoning about a codebase |
| `medium`        | grok-4.5         | General work               |
| `medium_value`  | claude-sonnet-5  | Cost-sensitive work        |
| `low_logs`      | gemini-3.6-flash | Log summarisation          |
| `self_hosted`   | qwen3-coder-next | A model of one's own       |

**Verification:** 31 correctness properties carry a negative control: a deliberately broken version of the production code that
has to make its test fail.

---

## A note on these diagrams

They were made by reading the tree: the domains in `backend/src`, the routes in `docs/openapi.json`, the packages in
`agent/internal`, the services in the Compose files and the step titles in `journey.spec.ts`. If a box is here, the code is
there.

**Counts in prose go stale.** The version of 2026-10-08 said 135 routes, 37 migrations, embeddings by Ollama and an AI router
that nothing important uses any more, and every one of those was wrong ten weeks later. `scripts/check-architecture-diagrams.sh`
compares the numbers of services with the Compose files. It does not check the other counts or the sentences. Whoever
changes the system reads this page again.
