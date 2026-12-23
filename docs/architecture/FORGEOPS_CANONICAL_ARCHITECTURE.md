# ForgeOps — Canonical System Architecture

**Repository:** [github.com/parag8487/ForgeOps](https://github.com/parag8487/ForgeOps)
**License:** Apache-2.0 (whole repository)

This is the whole system on one page. How a deployment is planned, written, delivered and repaired is described step by
step in [How a deployment is made](../architecture.md#how-a-deployment-is-made).

---

## 1. Overview

ForgeOps works on a project the way an experienced DevOps engineer does. It reads all of it, says how ready it is, asks
what you want, proposes the files this project needs, writes them, delivers them, and finds out what went wrong when
something fails. Four things hold everywhere:

1. **One engine.** Step by step and Automatic go through the same plan, the same checks and the same agent.
2. **No templates.** Every file is written for the project in front of it. A run that cannot do it fails and says why.
3. **The AI proposes and never executes.** What changes something goes through policy, approval and a backup, and is
   carried out by an agent that knows a fixed list of operations.
4. **Done means that it answers.** A deployment succeeded when the result was seen running, not when a command returned 0.

---

## 2. Diagram

```mermaid
graph TB
    subgraph YOU["Your computer"]
        BROWSER["Browser"]
        AGENT["<b>Agent</b> (Go)<br/>reads the project · writes approved files with a backup<br/>builds, starts and watches"]
        TOOLS["Docker · Compose · kubectl · Helm · OpenTofu"]
        LOGIN["Your AWS login"]
        PROJECT[("The project")]
    end

    subgraph FRONT["Frontend (Next.js 16)"]
        UI["Score · questions · files · prompt · delivery<br/>everything that runs, with its history and costs<br/>incidents · approvals · the engineer beside you"]
    end

    subgraph BACK["Backend (FastAPI)"]
        READY["<b>Readiness</b><br/>plain code, no model"]
        ENG["<b>Engineer</b><br/>questions · files · prompt · diagnosis"]
        WRITE["<b>Writing</b><br/>write · check · correct · review"]
        GOV["<b>Governance chokepoint</b><br/>policy · blast radius · approval · audit · signed command"]
        HUB["Agent hub (mTLS)"]
        WATCH["<b>Watchman</b><br/>looks at what runs in AWS"]
        INC["Incidents"]
        VAULT["Sealed values and keys"]
    end

    WORKER["<b>Worker</b> (ARQ)<br/>Automatic: the same API, without your clicks"]

    subgraph STATE["State"]
        PG[("PostgreSQL + pgvector")]
        RD[("Redis")]
    end

    subgraph RULES["Rules and sign-in"]
        OPA["OPA"]
        CERBOS["Cerbos"]
        IDP["Authentik (OIDC)"]
    end

    MODEL["<b>Model provider</b><br/>Google Gemini by default, with your key"]
    GH["GitHub"]
    VC["Vercel"]
    AWS["<b>AWS</b><br/>services · images · state · values · prices · bill"]
    CLOUD["Kubernetes · Google Cloud · Azure"]

    BROWSER --> UI --> READY & ENG & WRITE & INC
    BROWSER --> IDP
    WORKER --> ENG & WRITE & GOV
    READY --> ENG --> WRITE --> GOV
    ENG & WRITE -->|"the project's text, without secrets"| MODEL
    GOV --> OPA & CERBOS
    GOV --> HUB <-->|"outbound connection only"| AGENT
    AGENT --> PROJECT
    AGENT --> TOOLS --> CLOUD & AWS
    AGENT --> LOGIN --> AWS
    WATCH --> GOV
    WATCH -->|"it stopped working"| INC
    HUB -->|"exact output of a failure"| INC --> ENG
    VAULT -->|"values, never shown to a model"| HUB
    WORKER --> GH & VC
    BACK --- PG & RD
    WORKER --- PG & RD
```

---

## 3. The parts

### 3.1 Frontend

Next.js 16 (React 19, App Router), Tailwind CSS, TanStack Query. The session cookie is `httpOnly` and is exchanged for a
short-lived access token that lives only in memory; it is never put in an address. Everything that takes longer is
streamed with server-sent events. The engineer's work, a deployment and an automatic run go on when the page is closed, and
their result is kept. Writing the files step by step is the exception: it stops with the page and has to be started again.

### 3.2 Backend

FastAPI (Python 3.13), one process with separate domains that may not import each other; `core` declares what passes
between them, and `scripts/check-chokepoint.sh` enforces it.

| Part                       | What it does                                                                                                   |
| :------------------------- | :------------------------------------------------------------------------------------------------------------- |
| `core/readiness.py`        | Scores the indexed files in six categories. What the plan has no use for is not counted against you.           |
| `core/project_dossier.py`  | The whole project as the model reads it, with secrets taken out.                                               |
| `engineer/`                | The questions, the files, the prompt, the diagnosis of a failure, and the remarks beside you.                  |
| `generation/`              | Writes the approved files, checks them, corrects them, and hands them over as one change set.                  |
| `governance/chokepoint.py` | The only way to change anything: policy, blast radius, approval, audit, backup, signed command.                |
| `deployments/`             | Environments, deliveries, what runs now and what can be done with it, the automatic run, GitHub and Vercel.    |
| `cloud/`                   | Connected AWS accounts, what is in them, and which environment lives where.                                    |
| `incidents/`               | What failed, what caused it, and that it is over.                                                              |
| `policies/`                | The rules your organisation wrote, checked and tried in OPA, and the bundle with ForgeOps' own for the agents. |
| `secrets/`                 | Values and keys, sealed. They leave only towards the agent or a hosting provider.                              |
| `learning/`                | What you told it to remember about how you work. You can read, change and remove it.                           |

### 3.3 Worker

Automatic mode runs in an ARQ worker. It holds a lease with a fencing token, so a worker that died is replaced and one
that comes back late cannot interfere. It talks to the same HTTP API as the browser, with the rights of the person who
started the run. Repairs are limited to three.

### 3.4 Agent

A single Go program on the computer where the project is. It connects out over mTLS and opens no port. It accepts only
signed commands from a fixed list of 38, checks each against its own copy of the rules, writes only inside the project's
folder, and keeps a backup of every file it changes. It is also the only part that talks to AWS, with a login that stays on that
computer. An access key that was typed into the page is kept sealed by the server, and lent to the agent for one command.

### 3.5 Rules and sign-in

- **Authentik** signs people in (OIDC with PKCE).
- **Cerbos** decides what a role may do with a resource, and denies when it does not answer.
- **OPA** decides whether a change is allowed, needs approval, or is refused. ForgeOps publishes its own rules by itself, and
  the agent checks every command against the same ones again.
- **Your own rules** are written from your words by the engineer, tried in that same OPA, and count from the moment they are
  saved. They can only make a decision stricter. See [Rules of your own](../architecture.md#rules-of-your-own).
- Every organisation sees only its own data. Something that belongs to another one looks as if it did not exist.
- Every change is recorded in a hash chain, which an administrator can have verified on the Audit page.

### 3.6 State

PostgreSQL 17 with pgvector holds everything that has to survive. Redis holds queues, rate limits, streams and caches.
Vectors of the code are stored only when an embedding model is configured (`EMBEDDING_BACKEND`, `none` by default), and nothing
searches them yet: the engineer reads the whole project.

---

## 4. From a project to something that runs

| Step | Who                   | What                                                                                                                     | What is certain afterwards                                                                        |
| :--- | :-------------------- | :----------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------ |
| 1    | Agent                 | Sends the project's files                                                                                                | The score and every later step are about the real files                                           |
| 2    | Backend               | Scores them                                                                                                              | A plan can be started                                                                             |
| 3    | Engineer              | Asks, and settles the rest with a reason                                                                                 | Every decision is yours or was explained                                                          |
| 4    | Engineer              | Proposes files, each with what goes into it                                                                              | You know what will be written, and what will not                                                  |
| 5    | Engineer              | Writes the prompt when you press the button                                                                              | You can read and change exactly what the writer is told                                           |
| 6    | Generation            | Writes, checks, corrects, reviews                                                                                        | Every file passed its checks, or the run failed and says why                                      |
| 7    | Chokepoint            | Policy, blast radius, approval, audit                                                                                    | Nothing reached the project without permission                                                    |
| 8    | Agent                 | Puts the files in place, with a backup                                                                                   | They can be taken back byte for byte                                                              |
| 9    | Agent, GitHub, Vercel | Carry out the plan's steps. In AWS: work out what would change and what it costs, and do it after a yes                  | Each step's output is kept whole, and nothing that costs money was made without being shown first |
| 10   | Agent                 | Watches it start                                                                                                         | It answers, or the exact failure is known                                                         |
| 11   | Engineer              | On a failure: cause, correction, step 9 again. What ForgeOps saw itself, such as an agent that went away, needs no model | Only the files that caused it were changed                                                        |

An automatic run ends with a receipt: what was verified, when, and signed with the installation's own secret.

What was delivered has a page of its own afterwards, with its history. A new version, a restart, an earlier version, a
change in your own words and taking it down all start there.

---

## 5. Services

Eleven containers start by default: `frontend`, `backend`, `backend-agent`, `worker`, `postgres`, `redis`, `opa`,
`cerbos`, `authentik-server`, `authentik-worker`, `inngest`. Others are started by name: `local-models` (Ollama), `vault`
(Infisical), `observability` (OpenTelemetry, Prometheus, Mimir, Loki, Tempo, Grafana) and `tools`.

---

## 6. Related documents

- [How a deployment is made](../architecture.md#how-a-deployment-is-made)
- [Connecting an agent](../connecting-an-agent.md)
- [API reference](../api.md)
- [Development](../development.md) and [deployment of ForgeOps itself](../deployment.md)
- [The design of the engine, and what the check before it found](../superpowers/specs/2026-12-22-senior-engineer-planner-design.md)
- [AWS, from the first question to the bill](../superpowers/specs/2026-12-23-aws-design.md)
