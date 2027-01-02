# ForgeOps — Master Technical Document

> Written for ForgeOps as it was on 2026-12-24. The pages and the counts were brought up to date on 2027-01-02.

**Authoritative Technical Reference and System Specification**
**Repository:** [github.com/parag8487/ForgeOps](https://github.com/parag8487/ForgeOps)
**License:** Apache-2.0 (whole repository)
**Version:** 0.3.0

---

## 1. Project Identity and Executive Overview

### 1.1 Simple Overview

ForgeOps is a self-hosted DevOps engineer. It reads a project, says how ready it is to be deployed, asks what its owner wants, writes the files that this project needs, and delivers them: to Docker or a Kubernetes cluster, to AWS, to GitHub or to Vercel. When a step fails, it reads the exact output, names the cause and corrects the files that caused it. What runs afterwards is watched, and can be restarted, changed in plain words, taken back to an earlier version or taken down.

The thinking is done by a hosted AI model, Google Gemini by default, with the owner's own key. The deciding is done by people and by rules. The carrying out is done by a small program on the owner's computer, which knows a fixed list of operations.

### 1.2 Technical Overview

Architecturally, ForgeOps is a control plane made of a FastAPI modular monolith, an ARQ worker on Redis, a Next.js 16 (React 19) web application, Open Policy Agent (OPA) and Cerbos for decisions, Authentik for signing in, and a Go agent that connects out from the computer where the project is. Every deployment goes through the same steps, whether a person presses each button (**Step by step**) or starts a run that presses them (**Automatic**):

1. **Score.** The agent sends the project's files, with secrets taken out. Plain code scores them in six categories.
2. **Questions.** The engineer asks what only the owner can decide, each time with a recommendation, a reason and the line of the project it comes from.
3. **Files.** It proposes the files this project needs. Every decision names the file that carries it out, or says why it needs none. The owner keeps, drops and adjusts them.
4. **Prompt.** Written when the owner presses the button, from the score, the answers and the files. It can be edited.
5. **Writing.** Exactly those files, checked without a model, corrected up to twice, and read once more by the model as a reviewer.
6. **Governance.** The files become one change set: policy, blast radius, approval, an audit entry and a signed command to the agent.
7. **Delivery.** The steps of the plan, in order: `docker`, `compose`, `kubernetes`, `helm`, `opentofu`, `github`, `vercel`, or `manual` for what only a person can do.
8. **Verification and repair.** A step succeeded when the result was seen running. When it fails, the engineer gets the output, the files, the project and everything tried before.

There are no templates and no predefined file names. `scripts/check-nothing-is-canned.py` fails the build when a ready-made file body appears in the product.

### 1.3 Implementation Status

| Part                                            | State on 2026-12-24                                                                                                                                                                                          |
| :---------------------------------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Step by step and Automatic                      | Built, one engine for both                                                                                                                                                                                   |
| Docker, Compose, Kubernetes, Helm               | Built. Tests run against a real Docker daemon and a real cluster in CI                                                                                                                                       |
| AWS, from connecting the account to taking down | A Lambda function ran in a **real account**, and was taken down again. Containers, databases and CloudFront are proven with the real OpenTofu, AWS provider, Docker and registry against a **simulated** AWS |
| Google Cloud, Azure                             | Through OpenTofu only: no connection of the account, no prices, no watching                                                                                                                                  |
| GitHub, Vercel                                  | Built, through their APIs                                                                                                                                                                                    |
| Rules of one's own                              | Built                                                                                                                                                                                                        |
| Command Center, release pipeline, rollouts      | An API and no page yet                                                                                                                                                                                       |
| The published agent (`v0.3.0`)                  | Built, signed and published by the release workflow from this code                                                                                                                                           |

---

## 2. Problem Statement

### 2.1 Core Problem Statement

1. Getting software into production safely needs an experienced engineer, and most projects of students, maintainers and small teams do not have one. AI tools write configuration on request, but do not know the project, do not ask, do not carry anything out and do not notice whether it works.

### 2.2 Supporting Industry & Engineering Challenges

- **Generic files.** Generators and assistants write the same Dockerfile and the same manifests for every project. A port that the application does not listen on, a path that is not in the build context or a version that does not exist is found at the end, during the deployment.
- **Fragmented Workflows.** Deploying a modern application takes Docker, Git, an infrastructure tool, a cloud console and a hosting provider, each with its own credentials, logs and idea of success.
- **Misleading success.** A container that is "running" may refuse every connection. A platform may report `READY` while its address redirects to a login page. An infrastructure tool that exits with 0 says nothing about whether the service answers.
- **Costs without a price tag.** A plan for a cloud account rarely says what it will cost each month, and what was forgotten goes on costing money.
- **Unaccountable automation.** An assistant with a shell can do anything. Who allowed what, on which grounds, and how it is taken back has to be a property of the system and not of the prompt.

---

## 3. Project Scope

### 3.1 In-Scope Capabilities

- **Reading any project**: a folder on the owner's computer or a repository on GitHub, whatever kind of software it is: a web application, a worker, a job, a static site, a model server.
- **Readiness**: a score from 0 to 100 with every finding explained, computed by code from the indexed files.
- **Planning with the owner**: questions with recommendations, a reasoned list of files, an editable prompt, one plan for both ways of working.
- **Delivery** to Docker, Compose, Kubernetes, Helm, AWS, GitHub and Vercel, and through OpenTofu to other providers.
- **AWS for its whole life**: connecting an account, choosing a region, prices before anything is made, delivery, logs, load, real costs, new versions, going back, changes, taking down.
- **Repair** from the exact output, at most three times in an automatic run.
- **Lessons** from repairs after which the deployment really ran, for the other projects of the same organisation.
- **Incidents**: what fails or stops working is kept with its evidence, its cause and what was done.
- **Governance**: roles, ForgeOps' own rules, rules of one's own in plain words, approvals, a tamper-evident audit log, backups of every file.
- **Separate organisations**: every request is answered for the caller's organisation only.

### 3.2 Out-of-Scope & Intentional Limitations

- **Running ForgeOps itself in production.** The Compose stack binds to loopback (`127.0.0.1`) and is meant for local use on a trusted machine. What else would be needed is listed in [docs/deployment.md](../deployment.md#before-any-non-local-deployment).
- **Local models as the normal way.** They can be switched on with `docker compose --profile local-models up -d`, are off by default, and are too small for most projects.
- **Changing application code without a reason.** The engineer proposes a change to the project's own source only when the deployment is unsafe or impossible without it, and a repair may make one when the cause is there. It is marked as such, and it is a change like any other: seen, recorded, backed up.
- **Unbounded retries.** An automatic run repairs at most three times and then says what is left to do.

---

## 4. Project Objectives

| Objective                   | Rationale                                            | ForgeOps Mechanism                                                                                       | How it is judged                                                              |
| :-------------------------- | :--------------------------------------------------- | :------------------------------------------------------------------------------------------------------- | :---------------------------------------------------------------------------- |
| **Fit the project**         | Generic files fail late.                             | The model reads the whole project, and nothing is written from a template.                               | Files pass the checks of `generation/gate.py`, or the run fails and says why. |
| **Decide with the owner**   | Where and how something runs is a business decision. | Four topics are always asked; the rest is asked or settled with a reason.                                | Every decision is in the plan, with who made it.                              |
| **Mean "done"**             | A finished command is not a working service.         | The agent waits for rollouts, health checks and an answer from the address.                              | `applied` and `degraded` are different states.                                |
| **No surprise on the bill** | Cloud costs are found out after the fact.            | `iac.plan` changes nothing and is priced from AWS's price list; `iac.apply` does exactly that plan.      | Nothing dearer is created without a yes.                                      |
| **Stay in charge**          | Automation must be accountable.                      | One chokepoint for every change: policy, approval, audit, signed command.                                | `scripts/check-chokepoint.sh` proves that there is no other path.             |
| **Keep secrets out**        | Projects contain credentials, and prompts travel.    | Redaction on the computer and again before each prompt; values are sealed and never written into a file. | A model never sees a value.                                                   |

---

## 5. What the Project Does — End-to-End User Experience

```mermaid
flowchart TD
    A["Owner adds a project and connects the agent"] --> B["The agent sends the files, without secrets"]
    B --> C["Score: six categories, every finding explained"]
    C --> D["The engineer asks, with recommendations"]
    D --> E["Files, each with its reason, and the owner decides"]
    E --> F["Prompt, written on request and editable"]
    F --> G{"Step by step or Automatic?"}
    G -- "Step by step" --> H["The owner starts each step"]
    G -- "Automatic" --> I["The worker starts each step"]
    H --> J["Write, check, correct, review"]
    I --> J
    J --> K["Change set: policy, blast radius, approval, audit"]
    K --> L["The agent writes the files, with a backup"]
    L --> M["Deliver the steps of the plan"]
    M --> N{"Does it answer?"}
    N -- Yes --> O["It has a page: status, logs, load, costs, history"]
    N -- No --> P["Exact output to the engineer: cause and correction"]
    P --> J
    O --> Q["Restart, new version, change in words, go back, take down"]
```

### User Walkthrough

1. **Set up.** The owner opens ForgeOps, adds a Google Gemini key under **AI models**, creates a project from a folder or from GitHub, and connects the agent on the computer where it is.
2. **Score.** The page shows what is there, what is missing and what would go wrong. Nothing else is offered before there is a score.
3. **Questions.** Where should it run? How is it packaged? Should it scale? How does it recover? Each has a recommendation. For AWS the engineer knows the account and its prices.
4. **Files.** A list with a reason for each file, the details that can be switched on and off, and what was left out and why.
5. **Prompt.** One button. The text can be read and changed, and the files it names are the files that are written.
6. **Writing and putting them there.** The files appear while they are written. **Put them into my project** makes the agent write them.
7. **Delivery.** Step by step the owner starts each one. For AWS, the plan with every resource and its monthly price comes first, and waits for a yes.
8. **Afterwards.** The deployment has a page of its own.

---

## 6. Complete Feature Catalogue

| Feature                    | Description                                                                                                           | Component             | Implementation                                                                                                                                                     | Limitations                                                                                                                                                           |
| :------------------------- | :-------------------------------------------------------------------------------------------------------------------- | :-------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Readiness score**        | 41 checks in six categories, computed by code from the indexed files. What the plan has no use for does not count.    | Core                  | [`core/readiness.py`](../../backend/src/core/readiness.py)                                                                                                         | Judges files, not a running system.                                                                                                                                   |
| **Engineer**               | Questions, files, prompt, diagnosis, improvements, remarks.                                                           | Engineer              | [`engineer/`](../../backend/src/engineer)                                                                                                                          | Needs a model key.                                                                                                                                                    |
| **Writing**                | Writes the approved files, checks, corrects, reviews.                                                                 | Generation            | [`generation/`](../../backend/src/generation/README.md)                                                                                                            | A run started step by step stops when its page is left.                                                                                                               |
| **Governance chokepoint**  | The one way to change anything.                                                                                       | Governance            | [`governance/chokepoint.py`](../../backend/src/governance/chokepoint.py)                                                                                           | —                                                                                                                                                                     |
| **Rules of one's own**     | Written from a sentence, tried in the OPA that decides, in force when saved, only stricter.                           | Policies              | [`policies/rules.py`](../../backend/src/policies/rules.py), [`engineer/ruling.py`](../../backend/src/engineer/ruling.py)                                           | Sees the kind of change, not its content.                                                                                                                             |
| **Automatic run**          | The same plan, carried out by the worker with a lease and repairs.                                                    | Deployments, worker   | [`autonomous_worker.py`](../../backend/src/deployments/autonomous_worker.py), [`plan_delivery.py`](../../backend/src/deployments/plan_delivery.py)                 | Three repairs.                                                                                                                                                        |
| **Docker and Compose**     | Builds and starts the approved files, waits for an answer, puts the old version back when the new one is not healthy. | Agent                 | [`deliver_docker.go`](../../agent/internal/executor/deliver_docker.go), [`deliver_compose.go`](../../agent/internal/executor/deliver_compose.go)                   | Docker has to run on that computer.                                                                                                                                   |
| **Kubernetes and Helm**    | Applies manifests, Kustomize or a chart to a chosen context and follows the rollout.                                  | Agent                 | [`deliver_cluster.go`](../../agent/internal/executor/deliver_cluster.go)                                                                                           | Needs `kubectl`, and `helm` for charts.                                                                                                                               |
| **AWS**                    | Account, region, plan with prices, yes, apply, watching, day two.                                                     | Agent, deployments    | [`agent/internal/cloud/`](../../agent/internal/cloud), [`cloud/`](../../backend/src/cloud), [`infrastructure.py`](../../backend/src/deployments/infrastructure.py) | Not yet with a real account.                                                                                                                                          |
| **Watchman**               | Looks every five minutes at what runs, and starts a container or a workload again that does not work any more.        | Deployments           | [`watchman.py`](../../backend/src/deployments/watchman.py)                                                                                                         | Needs a connected agent.                                                                                                                                              |
| **GitHub publishing**      | Commits or opens a pull request with only the files that differ.                                                      | Deployments           | [`github_publish.py`](../../backend/src/deployments/github_publish.py)                                                                                             | Needs a connected account or token.                                                                                                                                   |
| **Vercel**                 | Deploys, stores the variables in the Vercel project, checks the production address.                                   | Deployments           | [`autonomous_gates.py`](../../backend/src/deployments/autonomous_gates.py)                                                                                         | Needs a token.                                                                                                                                                        |
| **Incidents**              | Failures and what broke while running, counted, with evidence and cause.                                              | Incidents             | [`incidents/`](../../backend/src/incidents/README.md)                                                                                                              | Looks after AWS by itself; elsewhere when somebody looks or something fails.                                                                                          |
| **Guarded healing**        | A safe remedy, restarting a container, with limits on number and frequency.                                           | Incidents             | [`healing.py`](../../backend/src/incidents/healing.py)                                                                                                             | Only for the incident of a container that exited, and nothing files that kind yet. The remedy for a pod names an operation that does not exist and is always refused. |
| **Environments and vault** | Environments with their own values, approval rule and AWS place; secrets sealed with AES-256-GCM.                     | Environments, secrets | [`environments/`](../../backend/src/environments), [`secrets/`](../../backend/src/secrets/README.md)                                                               | Infisical is optional.                                                                                                                                                |
| **Audit chain**            | Every transit of the chokepoint is a hash-linked row the database refuses to change.                                  | Audit                 | [`audit/`](../../backend/src/audit)                                                                                                                                | An administrator has it verified.                                                                                                                                     |
| **Learning**               | What somebody tells the engineer to remember about how they work; readable and removable.                             | Learning              | [`learning/`](../../backend/src/learning)                                                                                                                          | Drawing conclusions from feedback has an API and no page.                                                                                                             |
| **MCP gateway**            | A Model Context Protocol gateway with its own token audience and policy.                                              | MCP                   | [`mcp/`](../../backend/src/mcp)                                                                                                                                    | For machines, no page.                                                                                                                                                |

---

## 7. Functional Requirements

- **FR-01 (Score first)**: The system must score the indexed project before it offers a plan, in code and without a model, and say for every finding what it is and where.
- **FR-02 (Questions)**: The engineer must always ask about target, packaging, scaling and recovery. Every other topic (exposure, data, secrets, CI/CD, observability, environments, cost and security, machine learning) must be asked, or settled with a reason. An evidence line it quotes must exist in the project.
- **FR-03 (Files)**: A plan must propose each file with a purpose and a reason, say what it left out and why, and account for every decision by the file that carries it out. The owner must be able to remove any file and any optional detail.
- **FR-04 (Prompt)**: The prompt must be written only on request, must be editable, and must name exactly the files that will be written.
- **FR-05 (Writing)**: Only the named files may be written. A file that fails a check must go back to the model with the exact complaint, at most twice. A run that cannot produce a passing file must fail and say which file and why.
- **FR-06 (No canned content)**: No product code may contain a ready-made deployment file or a fixed list of file names.
- **FR-07 (Safeguards)**: A correction must not make an error go away by giving up a non-root user, a health check, a limit, a pinned version or a password; one that does must be reported.
- **FR-08 (One way to change)**: Every change must pass the chokepoint: role, policy, blast radius, approval where one is needed, audit, and a signed command whose approval the agent checks.
- **FR-09 (Files on disk)**: The agent must refuse to overwrite a file that changed since it was read, keep a backup of each file it overwrites, and put everything back when a write fails.
- **FR-10 (Delivery)**: The agent must deliver the approved files unchanged, wait until the result is seen running, and report the exact output otherwise.
- **FR-11 (Infrastructure in two steps)**: `iac.plan` must change nothing. `iac.apply` must carry the digest of the plan a person agreed to and refuse any other. Only a plan that changes nothing may go on without a new yes, and one that only puts a new version in place and costs no more, where the environment asks for no confirmation.
- **FR-12 (Prices)**: An AWS plan must show the monthly price of each resource from AWS's price list for the region, and name a resource whose price is not known.
- **FR-13 (Repair)**: A diagnosis must quote a line that is in the output. An automatic run may repair at most three times.
- **FR-14 (Rules of one's own)**: A saved rule must count for every kind of change at once, may only make a decision stricter, and must be tried in OPA before it is saved.
- **FR-15 (Cancellation)**: An automatic run must be cancellable, and a run whose worker died must be taken over by another with a higher fence token.
- **FR-16 (Traceability)**: Every step must stream its events, keep its log (up to 5,000 lines for a run) and leave an audit entry that can be verified.

---

## 8. Non-Functional Requirements

- **NFR-01 (Secret isolation)**: Secrets are removed on the computer before a file is sent, and again from every prompt. Values are sealed in the database, travel inside a signed command, and are masked in logs.
- **NFR-02 (Resilience)**: A lease of 300 seconds, renewed every 10, protects an automatic run. When the worker is gone, the run is resumed at the stage it had reached.
- **NFR-03 (Determinism where it matters)**: The score, the checks, the price of a plan, the blast radius and every policy decision are computed by code, not by a model.
- **NFR-04 (Fail closed)**: An OPA or Cerbos that does not answer means a refusal, reported as unavailable and not as forbidden.
- **NFR-05 (Isolation)**: Every query names the caller's organisation, and something that belongs to another one looks as if it did not exist.
- **NFR-06 (Observability)**: Work that takes longer is streamed with server-sent events. Metrics and traces go to an OpenTelemetry collector when one is configured, without prompts or answers.

---

## 9. Technology Stack and Dependencies

| Layer                 | Technology                                                         | Version                       | Purpose in ForgeOps                                                                                                           |
| :-------------------- | :----------------------------------------------------------------- | :---------------------------- | :---------------------------------------------------------------------------------------------------------------------------- |
| **Frontend**          | Next.js / React                                                    | 16.3.4 / 19.2.8               | The pages. App Router, Tailwind CSS 4, TanStack Query, Zustand.                                                               |
| **Backend API**       | FastAPI / Python                                                   | 0.139.2 / 3.13                | Modular monolith with REST, server-sent events and RFC 9457 errors.                                                           |
| **Task Queue**        | ARQ / Redis Stack                                                  | 0.26.3 / 7.4                  | Runs automatic deployments. Redis also holds caches, limits and commands on their way.                                        |
| **Durable execution** | Inngest                                                            | 0.4.19 (SDK), 1.13.1 (server) | The release pipeline, only with `TASK_DISPATCHER=inngest`.                                                                    |
| **Database**          | PostgreSQL + pgvector                                              | 17                            | 55 tables, 47 migrations. Vectors only when an embedding model is configured.                                                 |
| **AI models**         | Google Gemini                                                      | `gemini-3.8-flash` first      | Plans, files, reviews and repairs, with the owner's key. Other providers are configured in `backend/config/model-tiers.yaml`. |
| **Policy engine**     | Open Policy Agent                                                  | 1.4.2                         | ForgeOps' own rules, rules of one's own, the MCP gateway. The same library is inside the agent.                               |
| **Roles**             | Cerbos                                                             | 0.54.0                        | What a role may do with a resource.                                                                                           |
| **Identity**          | Authentik                                                          | 2026.5.6                      | OIDC with PKCE.                                                                                                               |
| **Agent**             | Go                                                                 | 1.26                          | One static binary (`CGO_ENABLED=0`) for six platforms.                                                                        |
| **Infrastructure**    | OpenTofu                                                           | 1.12.5                        | Fetched by the agent and checked by checksum.                                                                                 |
| **Monitoring**        | OpenTelemetry, Prometheus, Mimir, Loki, Tempo, Grafana             | see `docker-compose.yml`      | Optional, Compose profile `observability`.                                                                                    |
| **Tests**             | Pytest, Go test, Vitest, Playwright, Hypothesis, rapid, fast-check | see the lock files            | Unit, integration, property, mutation and browser tests.                                                                      |

---

## 10. System Architecture

```mermaid
graph TB
    subgraph YOU["The owner's computer"]
        BROWSER["Browser"]
        AGENT["Agent (Go): 38 named operations"]
        PROJECT[("The project")]
        TOOLS["Docker · kubectl · Helm · OpenTofu"]
    end

    subgraph CONTROL["ForgeOps (Docker Compose)"]
        UI["Frontend (Next.js 16)"]
        API["Backend (FastAPI): 199 operations"]
        ENG["Engineer and generation"]
        GOV["Governance chokepoint"]
        HUB["backend-agent (mTLS)"]
        WRK["Worker (ARQ)"]
        PG[("PostgreSQL 17")]
        RD[("Redis Stack")]
        OPA["OPA"]
        CERBOS["Cerbos"]
        IDP["Authentik"]
    end

    MODEL["Google Gemini"]
    AWS["AWS"]
    CLUSTER["Kubernetes"]
    GH["GitHub"]
    VC["Vercel"]

    BROWSER --> UI --> API
    BROWSER --> IDP
    API --> ENG --> MODEL
    API --> CERBOS
    ENG --> GOV
    API --> GOV --> OPA
    WRK --> API
    WRK --> GH
    WRK --> VC
    GOV --> RD --> HUB
    AGENT -- "connects out" --> HUB
    AGENT --> PROJECT
    AGENT --> TOOLS --> CLUSTER
    AGENT --> AWS
    API --- PG
    WRK --- PG
```

### Component Trust Boundaries

- **Browser to backend**: A session cookie that no script can read, and a short-lived access token in the page's memory. Every request that changes something is put to Cerbos once, and a route that nobody listed in `auth/permissions.py` is refused.
- **Backend to model**: The project's text leaves the installation for the model's provider, with secrets taken out first. With a free Google key, Google may use it to improve its products.
- **Backend to agent**: The agent connects out and proves itself with a client certificate of ForgeOps' own CA and a device token. Commands are signed (HMAC-SHA256 over canonical JSON, one key per device), numbered and valid for five minutes.
- **Agent to the owner's computer**: Only named operations. Files are written inside the project's folder and nowhere else. Every command is checked against ForgeOps' own rules a second time.
- **Agent to AWS**: With a login that is on the owner's computer, or an access key that the server keeps sealed and lends for one command.
- **Worker to GitHub and Vercel**: Over TLS with the owner's token, after the same policy as every other change.

---

## 11. Repository and Source-Code Structure

```text
ForgeOps/
├── agent/                                # The Go agent
│   ├── cmd/agent/                        # Entry point
│   └── internal/
│       ├── app/                          # Commands: connect, pair, scan, run, watch, doctor, uninstall
│       ├── session/ connection/ identity/ # The connection to ForgeOps, reconnecting, the journal
│       ├── envelope/ policy/             # Signature, freshness, order; the agent's own rules
│       ├── executor/                     # The 38 operations; internal/mutate writes files
│       ├── cloud/ iac/                   # AWS, and OpenTofu
│       └── scanner/ secretscan/          # Reading a project, taking secrets out
├── backend/
│   ├── src/
│   │   ├── core/                         # What the domains share: readiness, plan contract, dossier, ports
│   │   ├── engineer/                     # Questions, files, prompt, diagnosis, improving, ruling, watching
│   │   ├── generation/                   # Writing and checking files
│   │   ├── governance/                   # Chokepoint, blast radius, envelope
│   │   ├── deployments/ cloud/           # Delivering, what runs, AWS accounts, automatic runs
│   │   ├── policies/ auth/ audit/        # Rules, sign-in and roles, the audit chain
│   │   ├── incidents/ monitoring/        # Failures, and what was measured
│   │   ├── ai/ analysis/ mcp/            # Models, the code index, the MCP gateway
│   │   └── main.py                       # The application factory
│   ├── alembic/versions/                 # 0001 to 0043
│   ├── config/                           # Model tiers, MCP servers
│   └── tests/                            # unit, integration, property, meta, mutation
├── frontend/
│   ├── app/(shell)/                      # The pages
│   └── features/                         # What they are made of
├── policies/                             # agent/ and mcp/ (Rego), cerbos/ (roles)
├── infra/                                # Monitoring and service mesh settings
├── scripts/                              # Setup, checks, CI helpers
├── docker-compose.yml                    # 22 services, 11 of them by default
├── setup.sh, setup.cmd                   # One-command installation
└── docs/
```

---

## 12. Complete Deployment Workflow — User-Level Explanation

### 12.1 What was done, and whether it works

A core tenet of ForgeOps is the distinction between an action that ended and a result that works:

1. **Written and valid.** A file that passed its checks can still be wrong for the cluster. The checks prove what can be proven without running anything.
2. **Started and answering.** A container that runs may refuse connections. The agent waits for a health check, for a rollout to finish, or for the address to answer over HTTP or TCP.
3. **`READY` and reachable.** Vercel reports `READY` when a build is finished. ForgeOps asks the production address itself, follows its redirects, and treats a login page as not reachable.
4. **Applied and healthy.** OpenTofu can finish while a service in AWS restarts for ever. The agent follows services, virtual machines, databases, functions and distributions until they are steady. AWS's own fall-back to the previous version counts as the failure it is.

`applied`, `degraded` and `failed` are different states of a deployment, and only a healthy one can be gone back to later.

---

## 13. Detailed Step-by-Step Workflow

### 13.1 Score

- **Input**: The agent's scan: paths, contents without secrets, languages, manifests, frameworks, what external validators said.
- **Work**: 41 checks in six categories with the weights 25 (containers), 20 (CI), 15 (orchestration), 15 (configuration), 15 (security) and 10 (infrastructure as code). A check that does not apply to this project is not counted. 80 and more is ready, 50 and more needs work, less is blocked.
- **Result**: A score with the findings, each with an explanation. The page can ask the engineer about any of them.

### 13.2 Questions

- **Input**: The project as a dossier of at most 240,000 characters, the score, what ForgeOps can deliver on this computer, what is remembered, and for AWS the facts of the account.
- **Work**: Between four and ten questions with two to seven options each, one recommendation and its reason. Quoted lines are looked up in the project and dropped when they are not there.
- **Result**: Open questions, and settled topics with their reasons. The owner answers or takes the recommendations.

### 13.3 Files

- **Work**: Up to 32 files, each new or replacing one, with a purpose, a reason, optional details and the findings it resolves, and up to eight delivery steps. Every decision accounts for itself: these files carry it out, or none is needed because of this.
- **Checks**: The plan is checked against the project and against itself, and goes back to the model with the exact complaint. A file name is the engineer's decision, and the project's own layout comes first.

### 13.4 Prompt

- Written when the button is pressed, at most 120,000 characters. It has a section for each file, and those sections decide what is written. The owner can edit it.

### 13.5 Writing

- **Work**: One request for all files, streamed. Then the checks: syntax for each kind, paths and what the build ignores, ports, services, volumes and variables that agree, permissions of a non-root user, versions that exist (looked up in the registries), no credentials, nothing left to fill in, and for an AWS module what ForgeOps does around it. What fails goes back at most twice. A mistake in the form of an OpenTofu file, such as several settings of a block in one line, is put right by code.
- **Review**: The model reads the files once more as a second engineer, within 90 seconds.
- **Result**: One change set with a difference for each file. Files that were right are kept on the plan for the next attempt.

### 13.6 Governance

- **Order**: role, ForgeOps' own rules and the organisation's, blast radius, approval where one is needed, audit entry, backup information, signed command.
- **Step by step**, the button **Put them into my project** is the approval. **In an automatic run**, the start of the run is the approval for the files of its plan, unless a rule asks for a person.

### 13.7 Delivery

| Kind         | What the agent does                                                                                                                                                                                                                                                                                                                                                             |
| :----------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `docker`     | `docker build` with the approved Dockerfile, then a container with the values of the environment. The old one is set aside and put back when the new one is not healthy. A taken port becomes the next free one. Five versions are kept to go back to.                                                                                                                          |
| `compose`    | Builds, then `docker compose up` for the project, waits for its services, and reports the log of each that fails.                                                                                                                                                                                                                                                               |
| `kubernetes` | Finds out first whether the cluster answers. Builds images and loads them into a cluster on this computer, or pushes them when their name says where. Applies the files, writes the values into a Secret, follows each rollout, collects events and logs of what does not come up.                                                                                              |
| `helm`       | Installs or upgrades the chart as one release and lets Helm put the previous one back on failure.                                                                                                                                                                                                                                                                               |
| `opentofu`   | `iac.plan`: runs `tofu init` and `tofu validate`, builds the images, runs `tofu plan`, prices it. A mistake in the module is found before anything is built. Then a person agrees. `iac.apply`: pushes images to the account's registry, writes values to Parameter Store, applies the saved plan, uploads a website if there is one, and waits until it is steady and answers. |
| `github`     | The server commits the files that differ through GitHub's Git Data API, to a branch or as a pull request.                                                                                                                                                                                                                                                                       |
| `vercel`     | The server uploads the files, stores the variables in the Vercel project, creates the deployment, waits for `READY`, and asks the production address.                                                                                                                                                                                                                           |
| `manual`     | Shown as steps for a person.                                                                                                                                                                                                                                                                                                                                                    |

### 13.8 Automatic runs

The worker takes a run with a lease and a fence token and goes through its stages: everything needed is there, writing the files, checking that they fit, one stage for each step of the plan, and at the end whether it really runs. The stage names in the database still say `G1`, `G2`, `G3` and `G7`; what used to be `G4` to `G6` is now the plan's own steps. A finished run has a receipt, signed with a key of this installation, that says what was verified and when.

---

## 14. Repair and Recovery

### 14.1 When a step fails

1. The engineer gets the phase, the exact output and logs, the files that were used, the whole project, and every earlier attempt.
2. It answers with what happened in plain words, the cause, a quote from the output that shows it, how sure it is, what has to change in which file, and what only a person can do (Docker is not running, a missing login).
3. The files are written again by the same writer, with the same checks, and compared with what they replace.
4. The run goes on at the first step that delivers a changed file.

When ForgeOps saw the cause itself, because the agent went away, or Docker, a tool, the account or the state bucket is missing, it says so at once and asks no model.

A diagnosis that quotes a line that is not in the output is asked again. Step by step, the owner sees the diagnosis and presses the button. An automatic run does this at most three times.

### 14.2 When the worker dies

Every minute the backend looks for runs whose lease has run out. One is taken over with a higher fence token, so that a worker that comes back late cannot write any more. The new one goes on at the first stage that was not finished. Publishing to GitHub and putting files into the project can be repeated without doing anything twice.

### 14.3 When something breaks later

A failed deployment, and anything that stops working in two rounds of the watchman, become incidents with their log. In Docker and in a cluster, the container or workload that does not work any more is started again by itself: at most three times, five minutes apart, and never again after it failed. AWS does that on its own. What somebody stopped on purpose stays stopped. The engineer can work on them like on any failure. They close by themselves when the same delivery works in that environment.

---

## 15. Docker Build and Runtime Architecture

### 15.1 Where builds happen

Images are built on the computer where the project is, by the agent, with the Docker of that computer. The server has no Docker socket. An earlier version built images in the worker through the BuildKit API; that code is gone.

### 15.2 What the agent changes about a build

Nothing in the files. The approved Dockerfile is built as it is. Only failures of the network are tried again, and a base image that Docker Hub does not deliver in time is fetched from a mirror. A build that fails is a result: the phase, the command, the output and the logs go to the engineer.

### 15.3 Values and secrets

Values the application needs are asked for by name. They come from the environment in ForgeOps or from the vault, travel in the signed command, reach the container as environment variables, and are masked in what is logged. They are not baked into an image and not written into a file. The same names in a `.env` of the project are used only when ForgeOps has none.

### 15.4 Measurements

This document used to compare build times of the old BuildKit client with an older builder. Those numbers described code that no longer exists. No build time of today's agent has been measured for this document, and none is claimed.

---

## 16. Ports

A port that the application listens on is read from the project and stays as it is. The side that faces the computer can move: when a single container's port is taken, the agent takes the next free one and says which. For Compose, a taken port is a failure whose output names it, and the engineer changes only the side of the mapping that faces the computer.

The checks before a delivery compare the ports that a Dockerfile exposes, a Service targets, a probe asks and Compose publishes, and send back files that disagree.

---

## 17. GitHub Publishing Workflow

ForgeOps talks to GitHub's **Git Data API**, without a Git program on the server:

1. **Compare**: The files are compared by Git's own checksums, so a file that is already there is not committed again, and one the project does not have is left alone.
2. **Blobs, tree, commit**: Only what differs is uploaded, put into a tree and committed on the branch's head.
3. **Branch or pull request**: The branch is moved, or a branch is made and a pull request opened.
4. **Verification**: The commit is asked for on GitHub.

Publishing twice is the same as publishing once, so a run that stopped half way can be repeated. The account is connected on the Integrations page, and its token is sealed.

---

## 18. Vercel Deployment Workflow

1. **Files**: Each file is sent under its checksum. One that Vercel has already is not stored again.
2. **Variables**: The values the project needs are stored in the Vercel project, encrypted there.
3. **Deployment**: Created through `POST /v13/deployments` and followed until `READY`.
4. **Address**: ForgeOps asks the assigned production address. Redirects are followed, and one to Vercel's login or to a page that asks for a sign-in counts as not reachable.

---

## 19. API and Data Flow

The API has 217 operations on 185 paths, all described in [docs/api.md](../api.md) and, on a running installation, under `/api/v1/docs`. The ones a deployment goes through:

| Method        | Path                                                                               | Purpose                                       |
| :------------ | :--------------------------------------------------------------------------------- | :-------------------------------------------- |
| `POST`        | `/api/v1/projects/{project_id}/scan`                                               | Have the agent read the project again         |
| `GET`         | `/api/v1/projects/{project_id}/readiness`                                          | The score and its findings                    |
| `POST`        | `/api/v1/projects/{project_id}/plans`                                              | Start a plan                                  |
| `POST`        | `/api/v1/plans/{plan_id}/consult`                                                  | Ask the engineer for its questions (streamed) |
| `PUT`         | `/api/v1/plans/{plan_id}/answers`                                                  | The owner's answers                           |
| `POST`, `PUT` | `/api/v1/plans/{plan_id}/files`                                                    | Propose the files; the owner's choice         |
| `POST`, `PUT` | `/api/v1/plans/{plan_id}/prompt`                                                   | Write the prompt; the owner's edit            |
| `POST`        | `/api/v1/generation/runs`                                                          | Write the files (streamed), as one change set |
| `POST`        | `/api/v1/approvals/{change_set_id}/approve`                                        | Agree                                         |
| `POST`        | `/api/v1/projects/{project_id}/deployments`                                        | Deliver a step of the plan                    |
| `POST`        | `/api/v1/projects/{project_id}/deployments/{deployment_id}/apply`                  | The yes to exactly the priced plan            |
| `GET`         | `/api/v1/projects/{project_id}/deployments/{deployment_id}/now`                    | How it is doing                               |
| `POST`        | `/api/v1/projects/{project_id}/deployments/{deployment_id}/go-back`, `…/take-down` | An earlier version; everything away           |
| `POST`        | `/api/v1/projects/{project_id}/autonomous-deploy`                                  | Start an automatic run                        |
| `GET`         | `/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/events`                  | Its events (server-sent)                      |
| `POST`        | `/api/v1/projects/{project_id}/fix`                                                | Diagnose a failure                            |

---

## 20. Database, Task Queue, and Execution State

### Data Model Architecture

- `deployment_plans`: One plan with its stage, questions, answers, files, steps, prompt, drafts, history of repairs and what the model used.
- `generation_runs`: One writing of files: the model that was asked for and the one that answered, attempts, timings, why it failed.
- `change_sets`, `change_items`, `approvals`: What is to be changed, file by file, and who agreed.
- `deployments`: One delivery into one environment, with the step it belongs to, the agent's report and whether it is healthy and stable.
- `environments`, `environment_variables`, `cloud_accounts`: Where to, with which values, in which AWS account and region.
- `autonomous_deployments`, `autonomous_deployment_stages`, `autonomous_deployment_logs`, `autonomous_deployment_outbox`: Automatic runs. Events are stored in the same transaction as the state they describe, so none is lost.
- `incidents` and the tables beside it: what failed, its evidence, its cause, what was done.
- `audit_events`: the hash chain.

[docs/reference/database-commands.md](../reference/database-commands.md) shows how to look at them. Redis holds the worker's queue, the stream of commands to each agent, the numbers of envelopes, limits and caches. Nothing in it is the only copy of what happened.

---

## 21. Security and Safety Controls

- **Redaction**: Gitleaks' rules on the computer before a file is sent, and `secrets/redaction.py` before every prompt. `.env`, `.pem`, `~/.ssh` and `~/.aws` are never read.
- **Path confinement**: The agent resolves every path against the project's folder, refuses links that lead out of it, and refuses to write secret files.
- **Signed commands**: Canonical JSON (RFC 8785), signed per device, with a number that only grows, a nonce that works once and five minutes to live.
- **Two opinions**: The server's OPA decides. The agent evaluates ForgeOps' own rules again and refuses what they deny.
- **Fail closed**: No answer from Cerbos or OPA means no.
- **Roles**: administrator, developer, viewer. Writing rules, revoking agents, deleting projects and secrets, and the keys of AI models are for administrators.
- **Organisations**: every query is scoped, and a test asks every route for somebody else's data.
- **Supply chain**: images pinned by digest, dependencies by hash. The release pipeline signs with Cosign and adds an SBOM and SLSA provenance; `v0.1.1` and `v0.1.3` were published by hand and have checksums only.

Until 2026-12-24 the setup script also created `forgeops-e2e-admin`, an administrator for the browser tests whose password is in the repository. It no longer does, and closes the account where an earlier setup made it.

---

## 22. Error Handling and Troubleshooting

| Symptom                                                                                   | Likely Cause                                             | What to do                                                                                               |
| :---------------------------------------------------------------------------------------- | :------------------------------------------------------- | :------------------------------------------------------------------------------------------------------- |
| "This project has not been scanned, so there is nothing to write files for."              | No agent has read it yet.                                | Connect the agent, then **Read the project**.                                                            |
| A deployment stays `applying`                                                             | The agent is not running, or `backend-agent` is not.     | `forgeops-agent doctor`; `docker compose ps backend-agent`.                                              |
| "operation is not in the closed catalogue"                                                | The agent is older than ForgeOps.                        | Build a newer one, see [Connecting an agent](../connecting-an-agent.md).                                 |
| "Docker is not running on this computer, and the images have to be built with it."        | Docker Desktop or the daemon is stopped.                 | Start it and press the step again.                                                                       |
| "The bucket … is gone" on the Integrations page                                           | Somebody deleted the bucket that holds OpenTofu's state. | Delete what is left of the project in the AWS console first, then have the bucket made again there.      |
| "Helm is not installed on this computer. Install it and deploy again."                    | A `helm` step without Helm.                              | Install Helm on the agent's computer.                                                                    |
| "There is no AWS login on this computer."                                                 | No profile, and nobody signed in.                        | Under **Integrations**, sign in with the browser, choose a login of the computer, or give an access key. |
| The deployment waits                                                                      | A rule, the environment or a dearer plan wants a person. | Open **Approvals**. Whoever decides sees which rule asks.                                                |
| A rollout or a service never becomes healthy                                              | Wrong port, a missing value, too little memory.          | Read the log on the deployment's page, or let the engineer find the cause.                               |
| "policy engine unavailable; failing closed", or `503` "Authorization service unavailable" | OPA or Cerbos does not answer.                           | `docker compose ps opa cerbos`. Nothing is allowed until they do.                                        |

---

## 23. Testing Strategy and Verified Evidence

### 23.1 Test Architecture

- **Python**: 321 test files: unit, integration with real PostgreSQL and Redis, property tests, and tests about the repository itself.
- **Go**: 142 test files, some of which use a real Docker daemon and a real cluster when `FORGEOPS_REAL_DOCKER` and `FORGEOPS_REAL_CLUSTER` are set, as they are in CI.
- **Frontend**: 74 Vitest files and 8 Playwright suites.
- **Mutation**: 31 correctness properties, each with a deliberate change to the code that has to make its test fail.
- **No test asks a real model.** The provider is played inside the tests, or by `scripts/ci/scripted_gemini.py`.

### 23.2 What is proven, and what is not

| Claim                                                               | How it is proven                                                                                                                                                                                                                    |
| :------------------------------------------------------------------ | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Nothing can change a file or a system except through the chokepoint | `scripts/check-chokepoint.sh` reads both code bases, and Go's compiler refuses an import of `mutate` from elsewhere                                                                                                                 |
| The agent delivers to Docker and to a cluster                       | Tests against the real ones in CI                                                                                                                                                                                                   |
| AWS from an empty account to an empty account                       | `agent-aws` in CI, with the real OpenTofu, AWS provider, registry and Docker, against `scripts/ci/pretend_aws.py`                                                                                                                   |
| The same by clicking                                                | `frontend/e2e/aws.spec.ts`, started by hand                                                                                                                                                                                         |
| A real AWS account                                                  | **For a function**: connecting with a sign-in of this computer, looking, prices, plan, image, repair, log, taking down. Open are containers, databases, load balancers, CloudFront and certificates, and the figures of a real bill |

Numbers of passed tests are not repeated here, because they belong to a run and not to a document. CI shows them for every commit.

---

## 24. Installation, Setup, and Local Development

### 24.1 Prerequisites

- **Operating System**: Ubuntu 22.04/24.04 LTS for `setup.sh`, or Windows with Docker Desktop for `setup.cmd`.
- **Memory and disk**: about 4 GB RAM and 10 GB of disk.
- **For working on ForgeOps**: Python 3.13, Go 1.26, Node.js with pnpm 10, Docker Compose 2.24.7.

### 24.2 Automated Setup

```bash
./setup.sh          # Linux / Ubuntu
setup.cmd           # Windows
```

### 24.3 Manual Development Setup

```bash
make bootstrap      # verify the pinned toolchain
make up             # create .env and a development CA if there are none, start the default services
make migrate        # apply the migrations
```

Signing in needs an application and accounts in Authentik. The setup scripts make them; how to do it by hand, how to run the parts outside Docker, and the tests are in [docs/development.md](../development.md).

---

## 25. Deployment Targets and Combinations

A plan has as many steps as the project needs, in the order they depend on each other. Common combinations:

| Steps                   | For                                                                                       |
| :---------------------- | :---------------------------------------------------------------------------------------- |
| `docker` or `compose`   | Trying an application where it is developed, or a server at home                          |
| `kubernetes` or `helm`  | A cluster that exists, on this computer or elsewhere                                      |
| `opentofu`              | AWS, with whatever the project needs: containers, functions, databases, queues, a website |
| `github`                | The files in the repository, or as a pull request                                         |
| `github`, then `vercel` | A frontend that Vercel hosts                                                              |
| `compose` and `github`  | A stack on this computer, with its files under version control                            |

---

## 26. Observability and Operational Artifacts

- **A page for every deployment**: what it consists of and how each part is doing, logs, load of two weeks and real costs for AWS, what was agreed to, and the history with who did what.
- **`/deployments`**: everything that runs in every project, and what it costs together. A run that is on its way stands at the top, also when the page is opened in the middle of it.
- **How fast an application answers**: measured by the browser that shows it, call by call, and kept there for a day. Nothing is drawn for the time in which nobody measured.
- **A run's record**: stages, timings, log, diagnosis of each repair and the receipt.
- **Metrics**: The Monitoring page asks Prometheus or Mimir a fixed list of questions, and says so when nothing is measured.
- **Audit**: who changed what, when, on which grounds and with which outcome.

---

## 27. Limitations, Assumptions, and Known Issues

- **Containers, databases and CloudFront on AWS** have only been simulated. See 23.2.
- **An agent before `v0.2.0`** cannot deliver a plan, and has to be replaced.
- **Functions and classes** are found by their declaration lines, in Go, Python, JavaScript and TypeScript, and not from a syntax tree.
- **Free model keys** answer a limited number of requests a day.
- **One server for one team.** ForgeOps has not been run on a server for several people.

---

## 28. Future Development Roadmap

1. Containers, a database and CloudFront in a real AWS account.
2. Connecting Google Cloud and Azure accounts, with prices, as for AWS.
3. Pages for the command center, the release pipeline and rollouts.
4. Phase 3 of the plan in `phases.md`: scale, collaborate and polish.

---

## 29. Evaluation and Demonstration Guide (Viva / Review)

1. **Show that it runs.** `http://localhost:18000/health/ready` names PostgreSQL, Redis, Cerbos and OPA when one is missing. The start page shows what is connected.
2. **Show the score.** Open **Readiness** for a small project, and ask the engineer about one finding.
3. **Plan together.** Start a deployment, change one answer, drop one file, and show that the prompt follows.
4. **Show the checks.** Let it write the files, and open the difference and the checks they passed.
5. **Show the rules.** On **Policies**, write "Nothing goes to production on a Friday." Show the examples it was tried on, and that a deployment then waits or is refused.
6. **Deliver to Docker.** Open the address it names, then break something small and let the engineer find it.
7. **Show who did what.** Open **Audit** and have the chain verified.
8. **Say what is not proven.** Containers and databases on AWS against a simulated account, and the open points of section 27.

---

## 30. Glossary and References

- **Plan**: One decided way to deploy a project: questions, answers, files, prompt and steps. Both ways of working carry out the same one.
- **Change set**: A list of files to create, change or delete, or one operation, that goes through governance as a whole.
- **Chokepoint**: The one function through which every change goes.
- **Envelope**: A signed command to an agent, valid once and for five minutes.
- **Blast radius**: A number for how much a change could break, from the kinds of resources and what happens to them.
- **Watchman**: Looks every five minutes at what runs in AWS.
- **Fence token**: A number that grows with each worker that takes a run, so that an old one cannot write any more.
- **Dossier**: The project as the model reads it, without secrets.

### Key Document Links

- How a deployment is made: [`docs/architecture/overview.md`](../architecture/overview.md#how-a-deployment-is-made)
- The engine's design: [`2026-12-22-senior-engineer-planner-design.md`](../superpowers/specs/2026-12-22-senior-engineer-planner-design.md)
- AWS: [`2026-12-23-aws-design.md`](../superpowers/specs/2026-12-23-aws-design.md)
- System Design: [`docs/presenting/system-design.md`](system-design.md)
- Technical specification: [`docs/presenting/technical-specification.md`](technical-specification.md)
- Product Requirements: [`PRD.md`](../../PRD.md) and the plan of phases, [`phases.md`](../../phases.md)
- Development and deployment of ForgeOps: [`docs/development.md`](../development.md), [`docs/deployment.md`](../deployment.md)

---

## 31. Final Project Summary

ForgeOps does the work of a DevOps engineer for a project: it reads it, says what is missing, asks what its owner wants, writes the files, delivers them, and looks after what runs. It does so with one engine for both ways of working, without templates, and with an AI that proposes and never executes. Every change goes through roles, rules, approvals and an audit log, and is carried out by a small agent that can only do what is on its list. What is proven and what is not is written down beside the feature it belongs to.
