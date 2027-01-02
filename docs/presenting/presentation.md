# ForgeOps System Architecture and Technical Specification

> Describes ForgeOps as it is on 2026-12-24.

---

## 1. Problem Statement

Getting software into production safely is still the hardest part of shipping it, and the part most projects have no expert for:

1. **Fragility of Manual DevOps Scripting**: Scripts, unversioned Dockerfiles and commands typed by hand differ from one computer to the next, and nobody can say later what was done.
2. **AI That Writes Without Knowing**: A general assistant writes a plausible Dockerfile without having read the project, does not ask what is wanted, and does not notice whether the result runs. Giving it credentials makes its mistakes permanent.
3. **Automation Without a Say**: Most pipelines trust every command the same. Which change needs a second look, and whose, is left to habit.
4. **Credentials in the Wrong Places**: Passwords and tokens lie in `.env` files, shell histories and Git commits.
5. **Costs and Failures Found Out Late**: A cloud service that was forgotten, or a container that restarts for ever, is noticed on the bill or by a customer.

ForgeOps is a DevOps engineer that people run themselves. It reads the project, scores it, asks, writes the files this project needs, delivers them, and looks after what runs. The AI proposes. Rules and people decide. A small agent on the owner's computer carries out, from a fixed list of operations.

---

## 2. Project Scope and Completed Objectives

### In-Scope & Completed Objectives

- **One engine for both ways of working**: **Step by step** and **Automatic** use the same plan, the same checks and the same agent.
- **No templates**: Every file is written for the project in front of it, and a check in CI keeps ready-made files out of the product.
- **Local Agent Runtime Architecture**: `forgeops-agent`, one Go binary for Windows, macOS and Linux, which connects out and opens no port.
- **Readiness score**: 0 to 100 in six categories from 41 checks, in plain code, with every finding explained.
- **Delivery** to Docker, Compose, Kubernetes, Helm, AWS, GitHub and Vercel, and through OpenTofu to other providers.
- **AWS from the first question to the bill**: account, region, prices before anything is made, a yes to exactly that plan, delivery, watching, changes, going back, taking down.
- **Governance chokepoint**: roles, ForgeOps' own rules, rules in one's own words, blast radius, approvals, a hash-chained audit log, signed commands.
- **Repair from the exact output**, with the cause quoted from it.
- **Learning from repairs**: What a repair taught is used for the other projects, once the corrected deployment really runs. An administrator can make a rule of it.
- **Vault**: values are sealed, never given back, never written into a file and never shown to a model.
- **Incidents**: what fails or stops working, with its evidence, its cause and what was done about it.

### Not Proven Yet

- Whether lessons from repairs raise the number of deployments that run at the first attempt. It is counted, and there are too few yet.
- Containers, databases and CloudFront in a real AWS account. A Lambda function ran in one and was taken down again; the rest was run against a simulated account, with the real OpenTofu, provider, Docker and registry.
- Google Cloud and Azure go through OpenTofu without connecting an account, prices or watching.
- ForgeOps has not been run on a server for several people.
- The published agent is `v0.3.0`. One before it stops after a day, because nothing renewed its certificate. One before `v0.2.0` cannot deliver a plan.

---

## 3. Core Architectural Modules

---

### Module 0: The Pages

#### What It Is

The web application at `http://localhost:13000` after the setup script (Next.js 16, React 19, Tailwind CSS, TanStack Query).

#### Why It Is Needed

A deployment touches files, rules, costs, logs and people. They belong in one place, and what is not known has to be said and not painted green.

#### How It Is Implemented

Six areas, in the order somebody works through them. Everything else is a tab inside one of them, and a finder leads to every page.

- **Dashboard** shows the deployment that runs now, what waits for a decision, and every project with what it answers. Waiting changes are read and approved there.
- **Deploy** begins with a sentence or with the questions, and leads through score, files, prompt, writing and delivery.
- **Deployments** shows everything that runs in every project and what it costs together; each one has a page of its own. **Incidents** and **Monitoring** are beside it.
- **Projects** holds the projects, their **Readiness** and the **Vault**.
- **Approvals** shows what waits for a yes, the list and the chosen change side by side.
- **Settings** sets up what ForgeOps needs (Getting started, AI models, Pairing, Integrations) and keeps its rules and records (Policies, Lessons, Plan analysis, Audit).
- **One line stands for a deployment everywhere**, and splits to its places. Orange is only where work happens now, steel is finished, red has failed.
- **The engineer sits beside every page.** It can be asked, and may comment on what somebody just did when that is worth saying: at most 20 times an hour, nothing twice, and it can be switched off.
- What a role may not do is not offered.

---

### Module 1: Projects & GitHub

#### What It Is

A project is a folder on somebody's computer or a repository on GitHub, with its environments, its secrets, its agent and its history.

#### Why It Is Needed

Everything that is decided about a deployment depends on the code it is for, so everything hangs on the project.

#### How It Is Implemented

- **A path or a repository**: A project from GitHub is cloned by the agent, on the computer where it will be worked on.
- **GitHub** is connected on the Integrations page, with GitHub's own page or a token. The token is sealed.
- **Tags, favourites and archiving** help to find it again. Deleting a project is for administrators, and is refused while something of it still runs in AWS.

#### Alternatives Considered

- _Working on a copy on the server_: Not chosen as the normal way, because the server would need access to private repositories and to the network the project lives in. With an agent the code stays where it is.

---

### Module 2: Codebase Index

#### What It Is

What the agent sends about a project: the tree, the text of its files without secrets, languages, frameworks, entry points, functions and classes, and what files import each other.

#### Why It Is Needed

The score and the engineer work on the real project and not on a description of it.

#### How It Is Implemented

- **Scanning**: The agent walks the folder and leaves out `.git`, `node_modules`, its own backups, binaries and files over 1 MB. `.env`, `.pem` and SSH or AWS credentials are never opened. What the project's `.gitignore` leaves out is left out here as well.
- **Redaction**: Gitleaks' rules replace every secret before the report exists. Its place shows which kind it was.
- **Functions and classes** are found by their declaration lines in Go, Python, JavaScript and TypeScript.
- **What external tools say** about files that exist, such as `docker compose config` or `kubectl`, is part of the report.
- **Vectors** are made only when a model for them is configured, and nothing searches them yet. The engineer reads the whole project.
- **Reading again** is a button on the Readiness page and in the first step of a plan, or `forgeops-agent watch` while somebody edits.

---

### Module 3: Readiness Scoring Engine

#### What It Is

A score from 0 to 100 in six categories:

1. **Containerization** (25): a Dockerfile, several stages, no root user, a pinned base image, a health check.
2. **CI configuration** (20): a pipeline that runs the tests, linting, pinned actions.
3. **Orchestration** (15): manifests, a chart or Compose, limits, probes, valid files.
4. **Environment** (15): an example of the variables, no committed `.env`, declared dependencies.
5. **Security** (15): no secrets in files or images, a lock file, a security policy.
6. **Infrastructure as code** (10): sources, a provider lock, remote state.

#### Why It Is Needed & Why It Does Not Just Hand Files to an AI

The same project has to get the same score, every point has to be explainable, and a text in the project must not be able to talk to the one who judges it. So the score is code. The engineer explains findings and does not decide them.

#### How It Is Implemented

- **41 checks** over the index, each with points, partial points and an explanation.
- **What does not apply is not counted**: A static site is not blocked for having no Kubernetes manifests, and a plan for Vercel does not lose points for a missing Dockerfile.
- **From 80** it is ready, from 50 it needs improvement, below it is blocked. Nothing else is offered before there is a score.

---

### Module 4: The Engineer and the Writer

#### What It Is

The part that decides, with the owner, what a project needs, and writes it.

#### Why It Is Needed

The same Dockerfile does not fit every project. Which files are needed, what they are called and what goes into them depends on the code, on where it should run, and on what its owner wants.

#### How It Is Implemented

- **Questions** with a recommendation, a reason and the line of the project it comes from. Where it should run, how it is packaged, scaling and recovery are always asked.
- **Files**: each with a purpose and a reason, details that can be switched on and off, and what was left out and why. Every decision says which file carries it out.
- **Prompt**: written when the button is pressed. It can be read and edited, and the files it names are the files that are written.
- **Writing**: checked without a model (syntax, paths, ports, services, volumes, variables, permissions, versions that exist, no credentials, nothing left to fill in), corrected up to twice, and read once more by the model as a second engineer.
- **No template takes over**: A run that cannot do it fails, and says which file and why. The files that were right are kept.

---

### Module 5: Approvals & Blast Radius

#### What It Is

Everything that changes something is a change set or an operation that waits for its yes, where one is needed.

#### Why It Is Needed

**Why approve what the AI wrote?** Because it does not know what a mistake would cost in this company on this day. Somebody has to be able to look, and has to have looked.

#### How It Is Implemented

- **What is shown**: who asked, where it goes, which rule wants somebody to look, the difference in every file, and for AWS the price.
- **Blast radius**: a number for how much a change could break. A new file counts 2, a changed one 4, a deleted one 16, and a restart 4. From 10 a person is asked, and a large set that deletes something is blocked. An infrastructure plan is not judged by a number: a person sees every resource, its price and what would be deleted.
- **Step by step**, the button that puts files into the project is the yes. **An automatic run** is started with the files somebody has seen, and that is the yes for them. New or dearer infrastructure, an environment that asks for one and a rule that wants a person always wait.
- **Taking it back**: The agent keeps a backup of each file it overwrites. An applied change can be undone once, for 30 days.

---

### Module 6: Policy-as-Code

#### What It Is

Rules for what may be changed, by whom and when, in **Open Policy Agent** (Rego), and roles in **Cerbos**.

#### Who the Policy Is For & What It Enforces

1. **Roles**: A viewer looks. A developer works. An administrator also writes rules, revokes agents, deletes projects and secrets and keeps the keys of AI models.
2. **ForgeOps' own rules** in `policies/agent`: when a person has to agree, and the times and paths a project may set.
3. **Rules in one's own words**: "Nothing goes to production on a Friday." "Two people have to agree before infrastructure is changed in production."

#### How It Is Implemented

- **From a sentence**: On the Policies page the engineer writes the rule in Rego, says in plain words what it does and what no rule can do, and proposes examples. Their answers come from the OPA that decides, so what is shown is what will happen.
- **At once and everywhere**: A rule holds from the moment it is saved, for files, deployments, infrastructure, GitHub, Vercel and a restart, in both ways of working.
- **Only stricter**: It can never allow what ForgeOps' own rules deny.
- **Twice**: The agent holds ForgeOps' own rules and asks them again before it does anything.

---

### Module 7: Vault & Secrets Management

#### What It Is

A place for the values an application runs with, for each environment.

#### Why We Need a Vault When `.env` Already Exists

- **`.env` files get committed**, copied and built into images.
- **They are readable** by everybody who has the disk or a backup.
- **Nobody knows who changed one.** A value in the vault has an entry in the audit log, with its name and never its value.

#### How It Is Implemented

- **Goes in, never comes out**: sealed with AES-256-GCM in ForgeOps' database, or in the owner's own Infisical project.
- **To the application**: inside a signed command to the agent, as an environment variable, a Secret of the cluster, or Parameter Store in AWS. Not into OpenTofu's state, and not into a file.
- **By name only** to a model, which is told that a value exists and never what it is.

---

### Module 8: Agent Architecture & Pairing Security

#### What It Is

The agent runs next to the code, connects out to ForgeOps, and does what is on its list: 38 operations, 17 of which change something.

#### Why Pairing Codes & What Are the Commands

1. **A code** of six characters, valid for five minutes and for one use, made on the page by a developer or an administrator.
2. **Commands**:
   - `forgeops-agent connect --code <code> --backend <url> --project <id> --workspace <folder>`: pairs, reads the project and stays connected. The page prints it filled in.
   - `forgeops-agent run`: connects again later.
   - `forgeops-agent scan`, `watch`: read the project once, or while it is edited.
   - `forgeops-agent doctor`: says what works and what does not.
   - `forgeops-agent uninstall`: removes it.

#### How the Connection Works Under the Hood

- **Two ways in**: Pairing goes to the ordinary port. Everything after it goes to a listener of its own that demands the client certificate the agent got when it paired, and a device token.
- **Signed commands**: HMAC-SHA256 with a key of this device, a growing number, a nonce that works once, and five minutes to live. The agent checks all of that before anything else.
- **Heartbeats** every 30 seconds. After a break the agent connects again within a second to a minute and sends what it could not send before.
- **Why the backend does not read files itself**: It has no access to the computer and does not want any. The agent writes only inside the project's folder.

---

### Module 9: Plan Analysis

#### What It Is

The page **Plan analysis** takes the JSON of any OpenTofu plan and says what it would do and how much it could break. The infrastructure plans ForgeOps makes itself are shown on the deployment's page, resource by resource.

#### Why It Is Needed

A plan is hundreds of lines. Which of them deletes a database is the question that matters.

#### How It Is Implemented

- On the page, each resource counts by what happens to it (creating 1, changing 2, replacing 5, deleting 8) and by its kind (data and permissions 3, networks 2, computing 1). From 10 it warns, from 25 it blocks, and replacing or deleting something that stores data blocks always.
- For its own plans in AWS, ForgeOps shows what is new, changed, replaced and deleted, the price of each resource from AWS's list, the price when it has scaled to its limit, and says plainly what has no price.
- `iac.apply` carries out exactly the plan somebody agreed to, found by its digest.

---

### Module 10: Models

#### What It Is

ForgeOps thinks with a hosted model, Google Gemini by default, with the owner's own key.

#### Why It Is Needed

- **Reading a whole project and planning for it** needs a large model. Those that run on an ordinary computer can be switched on, and are too small for most projects.
- **Availability**: A free key answers a limited number of requests a day, and providers are slow sometimes. So there is a list: when one model is used up the next one answers, and when one is slow to begin the next is asked as well. Work that was begun is not thrown away.
- **Costs**: Remarks and summaries use small models, so that they do not use up what a plan needs.

#### What Leaves the Computer

The text of the project, with passwords and keys taken out twice. With a free Google key, Google may use it to improve its products; with a key whose project has billing turned on, it does not. No document of ForgeOps promises that code never leaves the computer.

---

### Module 11: Immutable Audit Trail

#### What It Is

One entry for every change that went through governance, chained by hashes.

#### Why It Is Needed & How It Works

- **Who, what, when, on which grounds, with which result.** Files, deliveries, approvals, rules, secrets (by name), pairing.
- **Chained**: Every entry contains the hash of the one before it. Changing or deleting one breaks the chain from there on.
- **Protected by the database**: The application's own role may add and read, and a trigger refuses the rest.
- **Checked on demand**: An administrator has the chain verified on the Audit page.

---

### Module 12: Integrations

#### What It Is

What ForgeOps is connected to: AWS accounts, GitHub, Vercel, and the identity provider.

#### How It Is Implemented

- **AWS**: signed in with AWS's own page, with a login of the computer, or with a sealed access key. The account is looked at before anything is planned, and its region is the one its login names.
- **GitHub and Vercel**: with tokens that are sealed and never put into the browser's storage. ForgeOps commits or opens a pull request, and deploys to Vercel, through their APIs.
- **Authentik**: signs people in (OIDC with PKCE).
- **Notifications**: in the app, and in Slack, Discord or by e-mail where somebody has set that up in a project.

---

### Module 13: Deliveries, Automatic Runs and Repairs

#### What It Is

The steps of a plan carried out in order, by a person or by a worker in the background, with a repair when one fails.

#### Why It Is Needed

1. **Success that is not one**: A pipeline is green when a container starts, even if nothing answers.
2. **Correcting blind**: An assistant that did not see the output changes what it thinks of first.
3. **Losing the thread**: When a computer or a worker stops in the middle, nobody knows what was done.

#### How It Is Implemented

- **Steps**: `docker`, `compose`, `kubernetes`, `helm`, `opentofu`, `github`, `vercel`, and `manual` for what only a person can do.
- **Done means that it answers**: a health check, a finished rollout, a first request that was answered. With Docker, the old container comes back when the new one is not healthy.
- **Repair**: The engineer gets the exact output, the files, the whole project and everything tried before. It quotes the line that shows the cause and changes only the files that caused it. Automatic does this at most three times.
- **A run survives its worker**: It has a lease, and another worker goes on at the stage that was reached. A number that only grows keeps the old one from interfering.
- **A receipt** at the end says what was verified and when, signed with a key of this installation.
- **Incidents**: A failure is filed with its output. So is anything that stops working later, which a watchman notices by looking every five minutes. A container or a workload is started again by itself, within limits, and the incident says so.

---

## 4. Comprehensive Breakdown of the Project View Interface

```
+---------------------------------------------------------------------------------------------------+
| PROJECT: its name, its folder on the computer, its repository, tags                               |
+---------------------------------------------------------------------------------------------------+
| 1. CODEBASE INDEX                 | 2. READINESS                    | 3. CHANGE HISTORY           |
| - files, languages, frameworks    | - score of six categories       | - every change set, its      |
| - what imports what               | - every finding                 |   radius, state and undo    |
+-----------------------------------+---------------------------------+-----------------------------+
| 4. ENVIRONMENTS                   | 5. DEPLOYMENTS                  | 6. RELEASES                 |
| - values, approval, AWS place     | - what was delivered where      | - promote, go back          |
+-----------------------------------+---------------------------------+-----------------------------+
| 7. NOTIFICATIONS                  | 8. DEVELOPER TOOLS              | 9. DOCKER AND KUBERNETES    |
| - what, to whom, by which way     | - the project's own tests,      | - what runs on the agent's  |
|                                   |   linters, build, migrations    |   computer and cluster      |
+-----------------------------------+---------------------------------+-----------------------------+
| 10. SECRETS: names only           | 11. ACTIVITY: who did what, in the order it happened          |
+-----------------------------------+---------------------------------------------------------------+
```

---

### Detailed Section Breakdown

#### 1. Codebase Index

- **Files and size** say what the agent has read, and when. What it left out is listed with the reason.
- **Dependencies** that lead to a file of the project are resolved. The others are libraries, and are shown as such instead of being guessed at.
- **Reading again** is a button; the agent does the reading.

#### 2. Readiness

- The score, the six categories and every finding, each with what it means and where. **Deploy** starts from here.

#### 3. Change History

- Every change set with where it came from, its blast radius and its state: waiting, applied, rolled back, undone.
- `rolled_back` means that writing failed and everything is as it was. `reverted` means that somebody undid something that had worked.

#### 4. Environments

- Where this project runs: development, test, staging, production or one of its own. Each has its values, whether it asks for a confirmation, and for AWS the account and region. Production always asks.
- An environment that still has something in AWS cannot be deleted.

#### 5. Deployments

- What was delivered into which environment, by which plan and step, and whether it is healthy. Each leads to its page: parts, logs, load, costs, restart, pause, go back, change in one's own words, take down.

#### 6. Releases

- What was healthy can be promoted to the next environment, with the images that were tested, or gone back to.

#### 7. Notifications

- Who is told what, and by which way.

#### 8. Developer Tools

- The project's own tests, linters, build, Compose stack and migrations, started on the agent's computer. A kind of tool is named, never a command line, and it needs an approval, because a project's own scripts can do anything.

#### 9. Docker and Kubernetes

- Containers, images and volumes, or workloads and pods, with their logs. Load is a sample. What could not be measured says so and is not shown as zero.

#### 10. Secrets

- Names and environments. A value can be replaced and never read.

#### 11. Activity

- The audit entries of this project.

---

## 5. Technical Summary Table

| Architectural Dimension   | Traditional CI/CD / Scripts          | Generic AI Assistants | ForgeOps                                                                     |
| :------------------------ | :----------------------------------- | :-------------------- | :--------------------------------------------------------------------------- |
| **Execution Boundary**    | A server with access to the machines | A shell, or none      | An agent that connects out and knows 38 operations                           |
| **Knowledge of the code** | None                                 | What fits into a chat | The whole project, read by the agent, without secrets                        |
| **Files**                 | Templates                            | Plausible, unchecked  | Written for the project, checked by code, corrected, reviewed                |
| **Decisions**             | Written into scripts                 | Taken silently        | Asked, with a recommendation and a reason                                    |
| **Governance**            | Pass or fail                         | None                  | Roles, ForgeOps' rules, one's own rules, blast radius, approvals             |
| **Success**               | A command returned 0                 | An answer in a chat   | The result was seen running                                                  |
| **Failure**               | Somebody reads a log                 | A new guess           | Cause quoted from the output, corrected files, at most three times by itself |
| **Costs in the cloud**    | On the bill                          | From memory           | Priced from AWS's list before anything is made, real costs afterwards        |
| **Secrets**               | `.env` files, CI variables           | In the prompt         | Sealed, handed over at the last moment, never shown to a model               |
| **Afterwards**            | Another tool                         | Nothing               | One page: status, logs, load, costs, new versions, going back, taking down   |
| **Traceability**          | Log files                            | A chat history        | A hash chain with who, what, when and why                                    |
