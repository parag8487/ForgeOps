# ForgeOps — Complete Platform Architecture (All Phases)

> Describes ForgeOps as it is on 2026-12-24, beside what `phases.md` still plans.

> **Scope:** the whole platform from Phase 0 to Phase 4. What is solid exists in the tree. What is grey and dashed is planned and
> not built.
>
> **Status colouring is load-bearing.** Read the legend before reading the diagrams.
>
> For how a deployment is planned, written, delivered and repaired today, see
> [How a deployment is made](overview.md#how-a-deployment-is-made). For the running system on one page, see
> [the canonical architecture](canonical-architecture.md). What existed in August 2026 is recorded in
> [`docs/history/architecture-phase-0-1.md`](../history/architecture-phase-0-1.md).

---

## Contents

| #   | Diagram                                                                   | Answers                                            |
| :-- | :------------------------------------------------------------------------ | :------------------------------------------------- |
| 1   | [Complete system architecture](#diagram-1--complete-system-architecture)  | What are all the pieces, and which exist?          |
| 2   | [Phase roadmap & dependencies](#diagram-2--phase-roadmap--dependencies)   | What order must this be built in?                  |
| 3   | [The governance chokepoint](#diagram-3--the-governance-chokepoint)        | How is the AI prevented from exceeding permission? |
| 4   | [Full request lifecycle](#diagram-4--full-request-lifecycle-scan--deploy) | What happens end to end?                           |
| 5   | [Data model](#diagram-5--data-model)                                      | What is persisted?                                 |

### How to render these

The diagrams below are [Mermaid](https://mermaid.js.org) source. Pictures made of them in August are not kept in the
repository and show an older system, so render them again when you need one.

| Method      | How                                                             |
| :---------- | :-------------------------------------------------------------- |
| **VS Code** | Install "Markdown Preview Mermaid Support", then `Ctrl+Shift+V` |
| **Browser** | Paste a block into <https://mermaid.live> → Actions → **SVG**   |
| **GitHub**  | Renders automatically on push                                   |

Export **SVG** for projection. It stays sharp at any size.

---

## Legend — applies to every diagram

| Style                       | Meaning                                                                         |
| :-------------------------- | :------------------------------------------------------------------------------ |
| 🟩 **Green, solid**         | **Built.** Code exists in the tree and is covered by tests                      |
| 🟨 **Yellow, thick border** | **Built, and security-critical.** What decides, and what records it             |
| 🟦 **Blue, solid**          | **Built infrastructure.** Containers in `docker-compose.yml`, pinned by digest  |
| ⬜ **Grey, dashed**         | **Not built**, or built without a page or without being switched on, as it says |
| 🟥 **Red**                  | **External.** Outside the trust boundary                                        |

---

## Diagram 1 — Complete system architecture

**What this shows:** every component of the platform across all phases, and the line between what exists and what is still
planned.

**What to say:** _"Three tiers. A browser frontend, a backend that plans with an AI model and decides with rules, and an agent
that runs on the owner's own computer. The architectural claim is in the third tier: the AI never touches infrastructure. It
proposes; the agent carries out only named operations that the rules allowed and, where they ask for it, a person agreed to.
Everything solid is built. Everything dashed is the roadmap."_

```mermaid
graph TB
    subgraph BROWSER["Browser — Next.js 16 App Router"]
        UI["<b>Pages</b><br/>home · projects · readiness · deploy<br/>deployments · approvals · policies · vault<br/>monitoring · incidents · audit · models<br/>integrations · pairing · plan analysis"]
        UI2["<b>No page yet</b><br/>command center · release pipeline<br/>rollouts · pipeline designer · analytics"]
    end

    subgraph IDP["Identity"]
        AK["<b>Authentik 2026.5.6</b><br/>OIDC with PKCE"]
    end

    subgraph BE["FastAPI Backend — Python 3.13 · modular monolith · 199 operations"]
        ENG["<b>Engineer</b><br/>questions · files · prompt<br/>diagnosis · improving · rules"]
        WRITE["<b>Writer</b><br/>write · check · correct · review"]
        CHOKE["<b>GovernanceChokepoint</b><br/>every change passes here"]
        DEPL["<b>Deployments and cloud</b><br/>deliver · price · watch · go back<br/>take down · promote"]
        ROUTE["<b>Models</b><br/>a list with a next one<br/>six tiers for other uses"]
        AUDIT["<b>Audit Chain</b><br/>hash-linked · append-only<br/>enforced in PostgreSQL"]
        INC["<b>Incidents</b><br/>evidence · cause · what was done<br/>learning"]
        MCPG["<b>MCP Gateway</b><br/>own audience · OPA · TTL cache"]
        CMD["<b>Command center</b><br/>API only"]
        ORCH["<b>Durable pipeline</b><br/>Inngest, only when switched on"]
    end

    WORKER["<b>Worker</b> (ARQ)<br/>automatic runs, repairs"]

    subgraph POL["Policy Engines"]
        OPA["<b>OPA 1.4.2</b> · Rego<br/>may this be CHANGED?<br/>ForgeOps' rules and your own"]
        CERB["<b>Cerbos 0.54</b> · YAML<br/>may this ROLE do this?"]
    end

    subgraph DATA["State"]
        PG[("<b>PostgreSQL 17</b><br/>55 tables · 47 migrations")]
        RD[("<b>Redis Stack 7.4</b><br/>queue · limits · caches")]
        INF["<b>Vault</b><br/>sealed, or Infisical"]
        METRICS[("<b>Prometheus · Mimir</b><br/><b>Loki · Tempo · Grafana</b><br/>Compose profile")]
    end

    subgraph MACHINE["The owner's computer — one signed static binary"]
        subgraph AGENT["Go Agent 1.26 — 25 internal packages"]
            CONN["session · connection<br/>mTLS · backoff · journal"]
            ENVL["envelope<br/>HMAC-SHA256 verify"]
            APOL["policy<br/><b>OPA embedded in-process</b>"]
            EXEC["executor<br/><b>38 named operations</b>"]
            SCAN["scanner · secretscan<br/>files, functions, imports<br/>secrets taken out"]
            FOPS["fileops · mutate<br/>backup · byte-exact revert"]
            CLOUD["cloud · iac<br/>AWS · OpenTofu 1.12.5"]
        end
        FS[("The project<br/>+ backups")]
        TOOLS["Docker · kubectl · Helm"]
    end

    subgraph EXT["External"]
        LLM["<b>Google Gemini</b><br/>with the owner's key"]
        AWS["<b>AWS</b>"]
        GIT["<b>GitHub · Vercel</b>"]
        OTHER["<b>Google Cloud · Azure</b><br/>through OpenTofu, without<br/>prices or watching"]
    end

    UI -->|"1. OIDC login"| AK
    UI -->|"httpOnly session cookie<br/>token in memory only"| ENG
    UI --> DEPL
    UI2 -.-> CMD
    UI2 -.-> ORCH
    ENG --> CERB
    DEPL --> CERB
    ENG --> WRITE
    ENG --> ROUTE
    WRITE --> ROUTE
    ROUTE -->|"the project's text,<br/>secrets taken out"| LLM
    WRITE --> CHOKE
    DEPL --> CHOKE
    WORKER --> ENG
    WORKER --> DEPL
    WORKER --> GIT
    ORCH -.-> CHOKE
    CMD -.-> CHOKE
    CHOKE --> OPA
    MCPG --> OPA
    CHOKE --> AUDIT
    CHOKE --> INF
    DEPL --> INC
    INC --> ENG
    AUDIT --> PG
    CHOKE --> RD
    INC --> METRICS
    RD <-->|"<b>signed commands, results</b><br/>JSON-RPC 2.0 over mTLS"| CONN
    CONN --> ENVL
    ENVL --> APOL
    APOL --> EXEC
    EXEC --> FOPS
    EXEC --> TOOLS
    EXEC --> CLOUD
    EXEC --> SCAN
    SCAN --> FS
    FOPS --> FS
    CLOUD --> AWS
    CLOUD --> OTHER

    classDef built fill:#d4edda,stroke:#28a745,stroke-width:2px,color:#000
    classDef security fill:#fff3cd,stroke:#e0a800,stroke-width:3px,color:#000
    classDef infra fill:#d1ecf1,stroke:#17a2b8,stroke-width:2px,color:#000
    classDef planned fill:#f1f3f5,stroke:#adb5bd,stroke-width:1px,stroke-dasharray:5 4,color:#495057
    classDef external fill:#f8d7da,stroke:#dc3545,stroke-width:2px,color:#000

    class UI,ENG,WRITE,DEPL,ROUTE,INC,MCPG,WORKER,CONN,SCAN,FOPS,CLOUD built
    class CHOKE,OPA,CERB,ENVL,APOL,EXEC,AUDIT security
    class PG,RD,INF,AK,METRICS infra
    class UI2,CMD,ORCH planned
    class LLM,AWS,GIT,OTHER external
```

### Reading Diagram 1

The solid boxes are Phases 0 to 2: **read, score, plan, write, agree, deliver, look after, repair**. The loop starts with a
project that has no deployment files and ends with something that runs and has a page of its own.

The dashed boxes have code and no page, or are switched off by default. Healing without a person has its rules and its limits
(`backend/src/incidents/healing.py`), but the kinds of incident it can act on are not filed by anything yet. What is not in the picture at all, such as a pipeline
designer or deployment analytics, is planned for Phases 3 and 4. All of it goes through the same chokepoint, which is why it can be
added without looking at the security model again.

---

## Diagram 2 — Phase roadmap & dependencies

**What this shows:** build order, and what depends on what.

**What to say:** _"Phases are built in order. Phase 2 is one phase, deployment and looking after it together, because repairing
reads what was measured and acts through what was deployed. The engineer and AWS were built at its end. They replaced the
templates that Phase 1 had started with."_

```mermaid
graph TB
    P0["<b>Phase 0 — Foundation</b><br/>monorepo · Go, FastAPI, Next.js<br/>MCP gateway · model routing · GoReleaser<br/>OpenTofu runner · plan analyzer<br/><b>COMPLETED</b>"]

    P1["<b>Phase 1 — MVP Core</b><br/>pairing · codebase analysis · readiness<br/>writing files · approvals · rules · secrets · audit<br/>governance · sign-in and roles<br/><b>IN PROGRESS</b>"]

    P2["<b>Phase 2 — Deploy, Manage, Observe and Self-Heal</b><br/>environments · deployments · releases · Docker and Kubernetes<br/>incidents · learning · monitoring<br/>the engineer for both ways of working · AWS to the bill<br/>rules in one's own words<br/><b>IN PROGRESS</b>"]

    P3["<b>Phase 3 — Scale, Collaborate and Polish</b><br/>pipeline designer · architecture diagrams<br/>dependency health · supply-chain view · cost analysis<br/>team collaboration · backup · API explorer · analytics<br/><b>NOT STARTED</b>"]

    P4["<b>Phase 4 — Advanced and Ecosystem</b><br/>multi-agent collaboration · air-gapped mode<br/>Backstage plugin · enterprise SSO · platform SDK<br/><b>NOT STARTED</b>"]

    GORE{{"<b>GoReleaser</b><br/>Cosign · Syft SBOM<br/>SLSA provenance"}}

    P0 --> P1
    P0 --> GORE
    P1 --> P2
    P2 --> P3
    P3 --> P4
    GORE -.->|"feeds the<br/>supply-chain view"| P3
    P2 -.->|"deployment history<br/>feeds the analytics"| P3

    classDef done fill:#d4edda,stroke:#28a745,stroke-width:3px,color:#000
    classDef current fill:#fff3cd,stroke:#e0a800,stroke-width:3px,color:#000
    classDef todo fill:#f1f3f5,stroke:#adb5bd,stroke-width:1px,stroke-dasharray:5 4,color:#495057
    classDef gate fill:#cfe2ff,stroke:#0d6efd,stroke-width:2px,color:#000

    class P0 done
    class P1,P2 current
    class P3,P4 todo
    class GORE gate
```

### Phase status — authoritative

Source: the phase-status table of [`PROGRESS.md`](../../PROGRESS.md), which also has the evidence for each criterion.

| Phase | Name                                      | Status           |
| :---- | :---------------------------------------- | :--------------- |
| **0** | Foundation & Project Scaffolding          | 🟩 `completed`   |
| **1** | MVP Core — Analysis, Generation, Approval | 🟨 `in-progress` |
| **2** | Deploy, Manage, Observe & Self-Heal       | 🟨 `in-progress` |
| **3** | Scale, Collaborate & Polish               | ⬜ `not-started` |
| **4** | Advanced & Ecosystem                      | ⬜ `not-started` |

One thing of Phase 4 will not come as it was planned: "one-click templates". ForgeOps has no templates any more, and
`scripts/check-nothing-is-canned.py` keeps them out.

---

## Diagram 3 — The governance chokepoint

**What this shows:** the enforcement layers, and why a way around them is a detected bug rather than a silent hole.

**What to say:** _"This is what makes it safe to let an AI work on real infrastructure. Four layers, and the important properties
have a negative control: a deliberately broken copy of the production code that has to make the test fail. If the test can't
fail, it isn't evidence."_

```mermaid
flowchart TB
    REQ(["Any change<br/>from a page, an automatic run,<br/>or a workflow"])

    REQ --> CERB

    subgraph L1G["Layer 1 — who, and one way through"]
        CERB["<b>Cerbos</b> — may this ROLE<br/>do this? asked once per request"]
        L1["<b>GovernanceChokepoint</b><br/>every change goes through<br/>one function<br/><i>checked by reading the code</i>"]
    end

    subgraph L2G["Layer 2 — rules, asked twice"]
        OPA1["<b>OPA</b> on the server<br/>ForgeOps' own rules<br/>and the organisation's"]
        OPA2["<b>OPA</b> in the agent<br/>ForgeOps' own rules again,<br/>in-process"]
    end

    subgraph L3G["Layer 3 — integrity in transit"]
        ENV["<b>Signed envelope</b><br/>HMAC-SHA256, one key per device<br/>number · nonce · five minutes"]
    end

    subgraph L4G["Layer 4 — no arbitrary execution"]
        WL["<b>38 named operations</b><br/>files · builds · deliveries · AWS<br/><i>no command line from outside</i>"]
    end

    CERB --> L1
    L1 --> OPA1
    OPA1 --> DENY{{"denied<br/>⇒ 403 and an audit row<br/>no envelope is made"}}
    OPA1 --> HUMAN{{"<b>a person, or a second one</b><br/>where a rule, the environment<br/>or the blast radius asks"}}
    OPA1 --> ENV
    HUMAN --> ENV
    ENV --> OPA2
    OPA2 --> WL
    WL --> APPLY["<b>Do it</b><br/>a backup of every file<br/>that is overwritten"]

    L1 --> AUD["<b>Audit</b> — hash-linked chain<br/>append-only, enforced by PostgreSQL"]
    APPLY --> AUD

    classDef security fill:#fff3cd,stroke:#e0a800,stroke-width:3px,color:#000
    classDef gate fill:#ffe0e0,stroke:#dc3545,stroke-width:3px,color:#000
    classDef built fill:#d4edda,stroke:#28a745,stroke-width:2px,color:#000
    classDef term fill:#cfe2ff,stroke:#0d6efd,stroke-width:2px,color:#000

    class L1,CERB,OPA1,OPA2,ENV,WL security
    class DENY,HUMAN gate
    class APPLY,AUD built
    class REQ term
```

### The four layers, one line each

1. **Who, and one way through.** Every request that changes something is put to Cerbos. After that every change goes through
   `GovernanceChokepoint`, and `scripts/check-chokepoint.sh` fails when the code has a way around it (property **Q-03**).
2. **Rules, asked twice.** OPA on the server decides with ForgeOps' own rules and the organisation's. The agent asks ForgeOps' own
   again. **Q-06** holds both evaluators against the same examples, and **Q-07** makes both refuse when their rules differ.
3. **Signed envelopes.** Every command to the agent carries an HMAC-SHA256 signature with a key of that one device.
4. **Named operations only.** The agent knows 38. There is no code path that runs a command line somebody sent.

> **One deviation from the plan, worth knowing.** `phases.md` asks for "OPA compiled to **Wasm** embedded in the Go agent
> binary". The agent links OPA's Go library instead and evaluates the bundle in its own process
> (`agent/internal/policy/evaluator.go`): the same second evaluation, without a network call, by another mechanism. The
> WebAssembly that is in the agent (`wazero`) carries grammars for source code.

---

## Diagram 4 — Full request lifecycle (scan → deploy)

**What this shows:** one project travelling the whole platform, step by step. An automatic run goes the same way, with the
worker in the place of the owner's clicks.

```mermaid
sequenceDiagram
    autonumber
    actor DEV as Owner
    participant UI as Pages
    participant API as Backend
    participant AI as Gemini
    participant CH as Chokepoint
    participant PE as OPA + Cerbos
    participant AG as Agent
    participant T as Docker, cluster, AWS

    DEV->>UI: log in (OIDC), create the project, connect the agent
    API->>AG: scan (signed command)
    AG-->>API: files without secrets, facts, what tools say
    API->>API: score, 41 checks, no model
    UI-->>DEV: score with every finding

    DEV->>UI: plan a deployment
    API->>AI: the project, the findings, what is possible here
    AI-->>API: questions with recommendations
    Note over API,AI: every answer is checked against the project<br/>and goes back with the exact complaint
    DEV->>UI: answers
    API->>AI: files, details, steps
    UI-->>DEV: files, each with its reason
    DEV->>UI: keep, drop, adjust, then write the prompt
    API->>AI: write exactly these files
    API->>API: check without a model, correct, review
    UI-->>DEV: the difference in every file

    DEV->>UI: put them into my project
    API->>CH: change set
    CH->>PE: role? rules? blast radius?
    PE-->>CH: allow, or a person has to agree
    CH->>AG: signed command
    AG->>AG: signature, order, own rules
    AG->>T: write with a backup

    DEV->>UI: deliver the first step
    CH->>AG: signed command
    alt Docker, Compose, Kubernetes, Helm
        AG->>T: build, start, wait until it answers
    else AWS
        AG->>T: check the module, build, plan, price (nothing is changed)
        UI-->>DEV: every resource and what it costs
        DEV->>UI: yes to exactly this plan
        CH->>AG: signed command with the plan's digest
        AG->>T: apply, wait until it is steady and answers
    end
    AG-->>UI: output, line by line (server-sent events)

    alt It answers
        UI-->>DEV: a page with status, logs, load, costs, history
    else It does not
        AG-->>API: exact output and logs
        API->>AI: output, files, project, earlier attempts
        AI-->>API: cause with a quote, files to correct
        UI-->>DEV: cause and correction, and the step runs again
    end
    CH->>CH: one hash-linked audit row for every change
```

---

## Diagram 5 — Data model

**What this shows:** the tables that matter for a deployment and how they hang together. There are 52, all of them with a
migration in the tree.

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : has
    USERS ||--o{ APPROVALS : grants
    USERS ||--o{ CLOUD_ACCOUNTS : connected
    PROJECTS ||--o{ AGENT_DEVICES : paired_with
    PROJECTS ||--o{ FILE_TREE : indexed_as
    FILE_TREE ||--o| FILE_CONTENTS : holds
    PROJECTS ||--o{ ANALYSIS_REPORTS : scored_by
    PROJECTS ||--o{ ENVIRONMENTS : runs_in
    ENVIRONMENTS ||--o{ ENVIRONMENT_VARIABLES : has
    CLOUD_ACCOUNTS ||--o{ ENVIRONMENTS : hosts
    PROJECTS ||--o{ SECRETS : keeps
    PROJECTS ||--o{ DEPLOYMENT_PLANS : planned_by
    DEPLOYMENT_PLANS ||--o{ GENERATION_RUNS : written_by
    GENERATION_RUNS ||--o{ CHANGE_SETS : produces
    CHANGE_SETS ||--o{ CHANGE_ITEMS : contains
    CHANGE_SETS ||--o{ APPROVALS : needs
    CHANGE_SETS ||--o| ROLLBACK_HANDLES : undone_by
    DEPLOYMENT_PLANS ||--o{ DEPLOYMENTS : delivered_as
    ENVIRONMENTS ||--o{ DEPLOYMENTS : receives
    CHANGE_SETS ||--o| DEPLOYMENTS : carries
    PROJECTS ||--o{ AUTONOMOUS_DEPLOYMENTS : runs
    AUTONOMOUS_DEPLOYMENTS ||--o{ AUTONOMOUS_DEPLOYMENT_STAGES : has
    PROJECTS ||--o{ INCIDENTS : files
    INCIDENTS ||--o{ INCIDENT_ANALYSES : explained_by
    PROJECTS ||--o{ POLICIES : ruled_by

    DEPLOYMENT_PLANS {
        uuid id PK
        string mode "manual, automatic"
        string stage "created to generated"
        jsonb questions
        jsonb files
        jsonb delivery
        text brief "the prompt"
    }
    CHANGE_SETS {
        uuid id PK
        string operation "one of 15"
        string status
        int version "nobody approves twice"
        int blast_radius_score
    }
    DEPLOYMENTS {
        uuid id PK
        string status "planning to discarded"
        jsonb delivery "the step"
        bool healthy
        bool stable
        jsonb report
    }
    CLOUD_ACCOUNTS {
        uuid id PK
        string kind "browser, profile, key"
        string region
        string state_bucket
        bytes sealed "only for a key"
    }
    AUDIT_EVENTS {
        bigint seq PK
        bytes prev_hash "hash-linked"
        bytes hash
        string action
        string outcome
    }
```

`audit_events` stands alone on purpose: it has no foreign keys, so that deleting a project cannot delete its history.

**Migrations:** 45 revisions, `0001_initial` to `0045_sites_on_vercel`. The last four are what this document is about:
`0042_cloud_accounts`, `0043_own_rules`, `0044_lessons` and `0045_sites_on_vercel`. The commands to look at the tables are in
[docs/reference/database-commands.md](../reference/database-commands.md).

---

## Technology stack — decided, by phase

| Layer             | Technology                                                          | Phase | Built?                                                   |
| :---------------- | :------------------------------------------------------------------ | :---- | :------------------------------------------------------- |
| Agent             | Go 1.26, `coder/websocket`, OPA's Go library, AWS SDK for Go        | 0–2   | 🟩                                                       |
| Backend           | Python 3.13, FastAPI, SQLModel, Pydantic v2                         | 0–2   | 🟩                                                       |
| Frontend          | Next.js 16 App Router, Radix UI, TanStack Query, Zustand            | 0–2   | 🟩                                                       |
| Database          | PostgreSQL 17 + pgvector                                            | 0     | 🟩 vectors only with a model for them                    |
| Cache and queue   | Redis Stack 7.4                                                     | 0     | 🟩                                                       |
| AI                | Google Gemini with the owner's key                                  | 2     | 🟩 other providers by configuration                      |
| Policy            | OPA 1.4.2 (Rego) + Cerbos 0.54 (YAML)                               | 0–2   | 🟩                                                       |
| Identity          | Authentik 2026.5.6, OIDC with PKCE                                  | 1     | 🟩                                                       |
| Secrets           | Sealed in PostgreSQL, or Infisical                                  | 1     | 🟩                                                       |
| IaC               | OpenTofu 1.12.5, Helm                                               | 0–2   | 🟩                                                       |
| Supply chain      | GoReleaser, Cosign, Syft, SLSA, Rekor                               | 0     | 🟩                                                       |
| Streaming         | Server-sent events                                                  | 1     | 🟩                                                       |
| Job queue         | ARQ                                                                 | 1     | 🟩                                                       |
| Durable workflows | **Inngest**                                                         | 2     | 🟩 only with `TASK_DISPATCHER=inngest`, no page          |
| GitOps            | **Argo CD**, Argo Rollouts                                          | 2     | 🟩 a sync and a webhook that records; rollouts read only |
| Notifications     | In the app, Slack, Discord, e-mail                                  | 2     | 🟩 without Novu, which was planned                       |
| Service mesh      | **Cilium** (eBPF), Istio Ambient fallback                           | 2     | 🟩 the decision and settings in `infra/`; not installed  |
| Telemetry         | OpenTelemetry in two tiers, Prometheus, Mimir, Loki, Tempo, Grafana | 2     | 🟩 Compose profile `observability`                       |
| Diagrams          | D2 (Mermaid fallback)                                               | 3     | ⬜                                                       |
| Cost              | AWS's own price list and Cost Explorer                              | 2     | 🟩 AWS only                                              |
| Backup            | Velero                                                              | 3     | ⬜                                                       |

### The models that think

Plans, files, reviews and repairs go to the models of `GENERATION_DEFAULT_ENDPOINTS`, in that order: `gemini-3.8-flash`,
`gemini-3.6-flash`, `gemini-2.5-flash`, `gemini-3.5-flash-lite`. A question to the engineer goes to `QUESTION_ENDPOINTS`, where the
quick ones come early and the next one is asked after 4 seconds of silence. Remarks and summaries go to `EVERYDAY_ENDPOINTS`:
`gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`. There is no template to fall back to: when no model answers, that is what the
user is told.

### Six model tiers — `backend/config/model-tiers.yaml`

They serve `POST /api/v1/ai/complete` and providers somebody adds. Each tier declares up to four levels:
`primary → secondary → cross_vendor → self_hosted`.

| Tier            | Primary          | Secondary           | Purpose                    |
| :-------------- | :--------------- | :------------------ | :------------------------- |
| `high_coding`   | gpt-5.6-sol      | claude-fable-5      | Multi-file code generation |
| `high_analysis` | claude-fable-5   | gpt-5.6-sol         | Reasoning about a codebase |
| `medium`        | grok-4.5         | claude-sonnet-5     | General work               |
| `medium_value`  | claude-sonnet-5  | deepseek-v4         | Cost-sensitive work        |
| `low_logs`      | gemini-3.6-flash | deepseek-v4         | Log summarisation          |
| `self_hosted`   | qwen3-coder-next | qwen3-coder-standby | Off unless it is asked for |

---

## Security invariants — non-negotiable across all phases

These hold in every phase; what is added must not weaken them.

1. **The AI never executes.** It proposes. The agent carries out named operations.
2. **No arbitrary shell.** 38 operations, matched by name.
3. **Nothing is done without a yes where one is needed.** Step by step that is a button. An automatic run is started with the
   files somebody has seen, and waits for a person wherever a rule, an environment or a new price asks for one.
4. **Every file is backed up before it is overwritten**, and an applied change can be undone byte for byte, once.
5. **Every change is audited** in a hash-linked, append-only chain.
6. **Secrets never reach a model.** They are taken out on the owner's computer and again from every prompt. The project's text
   does reach it.
7. **ForgeOps' own rules are asked twice**, on both sides of the connection. An organisation's rules can only make them stricter.
8. **Every container is pinned by digest**, never by a tag alone.

---

_Companion document: [`docs/history/architecture-phase-0-1.md`](../history/architecture-phase-0-1.md), the record of August 2026._
