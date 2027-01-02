# ForgeOps

**The open-source, self-hosted DevOps engineer. It reads your project, asks what you want, writes the files your project needs, deploys it, and looks after it.**

Point ForgeOps at a project. It scores how ready the project is, asks the questions an experienced engineer would ask,
proposes each file with its reason, writes the ones you approve, and delivers them: to Docker on your computer, to a
Kubernetes cluster, to **AWS**, to GitHub, to Vercel or to Cloudflare Pages. When something fails, it reads the exact output and corrects what
caused it. You decide which files it writes, and you see every price before anything is made.

## Install ForgeOps

One command installs what is missing, starts everything and checks that it really answers. It works the same way on Windows,
Linux and a Mac, and you can run it again at any time: it repairs what is broken and keeps your data.

|                    | You need                                                                                                    |
| :----------------- | :---------------------------------------------------------------------------------------------------------- |
| **Windows**        | Windows 10 or 11, 64 bit                                                                                    |
| **Linux**          | Ubuntu 22.04 or 24.04, Intel/AMD or ARM. Debian, Fedora and Arch should work; they are not tested each week |
| **Mac**            | macOS 14 or newer, Intel or Apple processor                                                                 |
| **On all of them** | 8 GB of memory, 15 GB of free disk, and the internet                                                        |

The first time takes 10 to 30 minutes, most of it downloading. After that it is a matter of seconds.

### Windows

1. Get ForgeOps. With [Git](https://git-scm.com/download/win), in a terminal:

   ```powershell
   git clone https://github.com/parag8487/ForgeOps.git
   cd ForgeOps
   ```

   Without Git: [download the ZIP](https://github.com/parag8487/ForgeOps/archive/refs/heads/main.zip), unpack it, and open the
   folder.

2. Double-click **`setup.cmd`**, or run it in the terminal:

   ```powershell
   .\setup.cmd
   ```

It installs Docker Desktop and Python with `winget` if they are missing. The first time, Docker Desktop asks you to accept its
terms, and Windows may want to be restarted for WSL 2. Do that, and run `setup.cmd` again: it goes on where it was.

### Linux

```bash
git clone https://github.com/parag8487/ForgeOps.git
cd ForgeOps
./setup.sh
```

It installs Docker from Docker's own repository, and asks for your password once for that. Nothing else has to be there.

### Mac

1. Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/), open it once and accept its terms. With
   [Homebrew](https://brew.sh), the setup installs it for you, and Python as well. Without Homebrew, install
   [Python 3.13](https://www.python.org/downloads/macos/) too: the one that comes with macOS is older.
2. In the Terminal, **without** `sudo`:

   ```bash
   git clone https://github.com/parag8487/ForgeOps.git
   cd ForgeOps
   ./setup.sh
   ```

### When it is done

The setup opens **<http://localhost:13000>** and prints how to sign in: the name `parag` (administrator) and a password that was
made for your installation. The password also stands in the file `.env` as `FORGEOPS_DEV_LOGIN_SECRET`. There are two more
accounts with the same password, `parag-developer` and `parag-viewer`, which may do less. Nobody else can sign in.

If a port was taken already, the setup took another one. The addresses it prints at the end are the right ones.

Then three things are left. **Getting started**, under Settings, leads you through them:

1. **A key for Google Gemini**, which is what the engineer thinks with. A [free one](https://aistudio.google.com/) is enough to
   begin.
2. **Connect your computer.** ForgeOps works on your files through a small program, the agent. The page **Your computers** gives
   you two commands to paste, for your system. After that it stays connected, and starts by itself when you sign in to your
   computer. [More about the agent](docs/connecting-an-agent.md).
3. **Add a project:** a folder on your computer, or a repository on GitHub. Then say what you want, for example _"Deploy my shop
   to Docker on this computer"_.

### If something goes wrong

The setup stops at the first real problem and says what to do. Running it again is always safe.

| What you see                                  | What to do                                                                                                                                                   |
| :-------------------------------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **The page says "ForgeOps is not answering"** | Start Docker, wait a minute. The page goes on by itself                                                                                                      |
| **Docker did not start** (Windows)            | Open Docker Desktop, accept its terms, wait until it says "running", and start the setup again. If it names WSL, run `wsl --update` and restart the computer |
| **Docker did not come up** (Mac)              | Open Docker from Applications, wait until the whale in the menu bar stands still, and start the setup again                                                  |
| **permission denied … docker.sock** (Linux)   | You are in the group `docker` only after signing in again. Sign out and in, or run `newgrp docker`                                                           |
| **only N GB free**                            | Make room. `docker system prune` removes what Docker does not use                                                                                            |
| **Your computer shows as not connected**      | On that computer: `forgeops-agent run --background`. `forgeops-agent doctor` says what is wrong                                                              |
| **This computer was away for too long**       | After a week without a connection the agent needs a new command from **Your computers**                                                                      |
| **Anything else**                             | `docker compose logs backend` says more. Please [open an issue](https://github.com/parag8487/ForgeOps/issues) with it                                        |

### Updating, and removing it

```bash
git pull
./setup.sh        # Windows: .\setup.cmd
```

It saves the database first (in `backups/`), and brings the agent's version along. To stop ForgeOps: `docker compose stop`. To
remove it with all its data: `docker compose down -v`, and `forgeops-agent uninstall --force --wipe-credentials` on each
computer with an agent.

<details>
<summary><b>All options, and what the setup does in detail</b></summary>

| `./setup.sh`     | `.\setup.cmd`  | What it does                                                |
| :--------------- | :------------- | :---------------------------------------------------------- |
| `--fresh`        | `-Fresh`       | begin from nothing, and delete all data. It asks first      |
| `--force`        | `-Force`       | do not ask                                                  |
| `--skip-install` | `-SkipInstall` | never install anything; say what is missing and stop        |
| `--rebuild`      | `-Rebuild`     | build the images anew                                       |
| `--no-browser`   | `-NoBrowser`   | do not open a browser at the end                            |
| `--no-reset`     | `-NoReset`     | use the containers that are there instead of replacing them |

- **Docker.** Linux gets Docker Engine and Compose from Docker's own repository. Your user joins the group `docker`, which is as
  powerful as an administrator on that computer. The socket is never opened for everybody.
- **Python 3.10 or newer** is only used by the setup itself. ForgeOps brings its own in a container.
- **Little memory** (Linux): below 2.5 GB and without swap, it makes a swap file of 2 GB, if the file system can hold one.
- **Ports.** Taken ones are avoided, and the chosen ones are written into `.env`. Everything listens on this computer only.
- **Secrets** are made at random for your installation and written into `.env`. One that is there is never replaced.
- **Proof.** It reads `/health/ready`, and checks that the sign-in opens from a browser and from the server. It does not call it
  done because containers started.

The setup runs every week on computers that have never seen ForgeOps: Ubuntu 22.04 and 24.04, ARM and Intel, and a Mac
([results](https://github.com/parag8487/ForgeOps/actions/workflows/setup-ci.yml)). The one for Windows is tested without Docker
there, because GitHub's Windows computers cannot run Linux containers; for `v0.3.0` the whole of it was run on a real Windows, in
a fresh copy.

**If it is interrupted**, by a restart for example, start the same command again. It sees that it never reached its end and goes
through all of its steps, with the configuration it had.

**What runs afterwards** is eleven containers: `postgres` (everything that has to survive), `redis` (queues and streams), `opa`
and `cerbos` (what may be changed, and who may do it), `authentik-server` and `authentik-worker` (signing in), `backend`,
`backend-agent` (where the agents connect), `worker` (automatic runs), `frontend` (the pages), and `inngest` (only used with
`TASK_DISPATCHER=inngest`). More start when they are asked for: `--profile local-models`, `--profile vault`, `--profile tools`
and `--profile observability`.

| What                  | Where                                 |
| :-------------------- | :------------------------------------ |
| The pages             | <http://localhost:13000>              |
| The API and its guide | <http://localhost:18000/api/v1/docs>  |
| Is everything ready?  | <http://localhost:18000/health/ready> |
| The accounts          | <http://localhost:19000/if/admin/>    |

</details>

## Why ForgeOps matters

Most AI coding tools stop at "here is some YAML". Getting software into production safely is
still the hardest part of shipping, and it is the part students, solo maintainers and small teams
get least help with. ForgeOps does the whole of it:

- **No templates.** Every file is written for the project in front of it, and no file name is decided beforehand. A run that
  cannot produce a file that passes the checks fails and says why. Nothing canned takes its place, and a check in CI keeps it
  that way.
- **You decide, with advice.** Where it runs, how it is packaged, scaling, recovery, databases, secrets: every question comes
  with a recommendation and its reason. The prompt is written when you press the button, and you can change it.
- **Say it, and it is done.** "Add my project from this folder and deploy it here." The engineer does it in front of you, waits for
  what takes time, and solves what goes wrong. What cannot be undone gets its own question.
- **Several places at once.** "Deploy it here, to Vercel and to Cloudflare, and push it to GitHub." Each place is delivered as you
  said it, one that fails does not stop the others, and trying again delivers only what is missing.
- **One engine.** _Step by step_ and _Automatic_ use the same plan, the same checks and the same agent. Automatic only presses
  the buttons for you.
- **AWS from the first question to the bill.** Connect the account with a browser sign-in. ForgeOps works out the plan, shows
  every resource with its monthly price before anything is made, deploys, watches, and stays: logs, load, real costs, new
  versions, going back, changes in your own words, and taking it all down again.
- **Done means that it answers.** A deployment succeeded when the result was seen running. What breaks later is noticed, filed
  with its log, and told to its owner.
- **Your rules, in your words.** "Nothing goes to production on a Friday." "Two people have to agree before infrastructure is
  changed in production." The engineer writes the rule, shows what it really answers in a few situations, and it counts from the
  moment you keep it, in every way of deploying.
- **The AI proposes and never executes.** Every change passes Cerbos (who may) and Open Policy Agent (what may) and is
  recorded in a hash chain. Whatever happens on your computer or in AWS is done by a small Go agent, which knows a fixed list
  of operations and keeps a backup of every file it touches.
- **Supply-chain security built in.** The release pipeline signs what it builds, keyless with Sigstore Cosign, and adds
  a CycloneDX SBOM and SLSA v1 provenance, so anyone can verify it without a shared secret.

**What leaves your computer.** ForgeOps thinks with a hosted model, Google Gemini by default, with your own key. The text of
your project goes there, with passwords and keys taken out first. With a free Google key, Google may use it to improve its
products; with a key whose project has billing turned on, it does not. Everything else, your credentials included, stays in
your installation. Models on your own computer can be switched on, but are too small for most projects.

## By the numbers

|            |                                                                                                                |
| :--------- | :------------------------------------------------------------------------------------------------------------- |
| Languages  | Python (FastAPI), TypeScript (Next.js 16 / React 19), Go agent, Rego policies                                  |
| Test suite | 320 Python, 146 Go and 85 frontend test files, plus mutation testing                                           |
| CI         | 6 GitHub Actions workflows: CI, end-to-end, Kubernetes, mutation, the setup on fresh computers, signed release |
| Policies   | 7 Rego policy modules and 6 Cerbos resource policies, with their own tests                                     |
| Services   | 11 containers by default: PostgreSQL + pgvector, Redis, OPA, Cerbos, Authentik, Inngest and ForgeOps itself    |

## Where it stands

On 2 January 2027:

- **Docker, Compose, Kubernetes and Helm** run for real in the tests: a real Docker, a real cluster, a real browser on the
  pages.
- **AWS: a first service ran in a real account.** ForgeOps planned it, built it as a Lambda function with an address of its
  own, repaired it from its log, and took all of it down again. **Containers, databases, load balancers and CloudFront have
  only been simulated**, because AWS had not opened them to that account yet. The simulation has the real OpenTofu and
  Amazon's real provider, with a pretend account behind them. Read the plan and its price before you agree to one.
- **The model is played by a script in the tests**, so that they give the same result every time. With the real Gemini, three
  projects were planned, written and deployed on the simulated AWS: a Go service that keeps files, a shop with PostgreSQL and
  a worker, and a static website. A Django application with a database, a queue and a worker, and a React page with an
  Express API and MongoDB, ran on one computer. Most of them needed a repair or two, which the engineer worked out from
  the log or from the page itself.
- **`v0.3.0` brings the new pages**: six areas, a dashboard with the deployment that runs now, and one line for each deployment
  that splits to its places. They are light unless you choose dark.
- **The agent is tested as a whole on Windows, macOS and Linux**: paired, connected with real certificates, renewed, and handed
  over to another project.
- **Several places in one deployment**: a real portfolio went to Docker, Vercel, Cloudflare Pages and GitHub in one run, in 5
  minutes and 54 seconds, with the real Gemini. Vercel works beside the others since then, which is tested with the places played.
- **The published agent is `v0.3.0`**, built and signed by the release workflow. One before `v0.3.0` stops after a
  day, because nothing renewed its certificate, and one before `v0.2.0` cannot deliver a plan.
- **It is made for one computer or a small team**, not for a server on the internet.
  [What is missing for that](docs/deployment.md#before-any-non-local-deployment).

What was done last, and what comes next, is at the top of [`PROGRESS.md`](PROGRESS.md).

## Who it is for

- **Open-source maintainers** who want reproducible, signed, policy-checked releases without
  paying for a platform team.
- **Students and educators** who need a real DevOps pipeline they can run on lab hardware in one command.
- **Small teams** who want AI help with infrastructure, plus approvals, audit logs and RBAC they
  can show an auditor.

Contributions are welcome: issues, policies and deployment targets all make a big difference.

---

- **Repository:** <https://github.com/parag8487/ForgeOps>
- **Owner:** `parag8487`
- **Go module path (agent):** `github.com/parag8487/ForgeOps/agent`
- **How it works:** [the whole system on one page](docs/architecture/canonical-architecture.md), and
  [how a deployment is made](docs/architecture/overview.md#how-a-deployment-is-made), step by step.
- **Design documents:** [the engine](docs/superpowers/specs/2026-12-22-senior-engineer-planner-design.md) and
  [AWS](docs/superpowers/specs/2026-12-23-aws-design.md).
- **All documents**, sorted by what you want to know: [`docs/`](docs/README.md).
- **How it was built, and what went wrong on the way:** the [learning journal](docs/history/learning-journal.md), and the
  [engineering write-ups](https://github.com/parag8487/engineering-writeups) with a case study.

## What it does

### Reads and scores the project

The agent sends the project's files, with secrets taken out. Plain code scores them, without a model: what is there, what is
missing, and what would go wrong. What your plan has no use for is not counted against you.

### Plans it with you

The engineer asks where it should run, how it is packaged, whether it scales and how it recovers, and settles the rest with a
reason. Then it proposes the files: each with its purpose and what goes into it, and what it left out. You keep, drop and
adjust. What kind of software it is does not matter: a web app, a worker, a job, a static site or a model server are all read
the same way.

### Writes exactly those files

Each file is checked without a model (syntax, paths, ports, volumes, permissions, versions that exist, no credential, no blank
left to fill in), corrected, and read once more by the model as a reviewer. Then it is one change: with a diff, a policy
decision, an approval and a backup.

### Delivers

| Where                      | How                                                                                                                                                                                         |
| :------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Docker, Compose            | built and started on the agent's computer, and watched until it answers                                                                                                                     |
| Kubernetes, Helm           | applied to the cluster you choose, followed until the rollout is finished                                                                                                                   |
| AWS                        | an OpenTofu module written for this project: containers, functions, virtual machines, databases, queues, buckets, websites, whatever it needs. Planned, priced, agreed to, applied, watched |
| Google Cloud, Azure        | through OpenTofu                                                                                                                                                                            |
| GitHub, Vercel, Cloudflare | through their APIs                                                                                                                                                                          |

### Looks after it

**Deployments** shows what runs everywhere and what it costs. Each deployment has a page: how its parts are doing, their logs,
restart, pause, deploy the current code, go back to an earlier version without building it again, say what should be
different, and the whole history of who did what. Something in AWS that stops working later becomes an incident by itself.

### Corrects what fails

The engineer gets the exact output, the files that were used, the whole project and everything tried before. It names the cause
with a quote from the output, changes only the files that caused it, and the step runs again. Automatic does this at most three
times. When the cause is in the application's own code, that is where the correction is made, as a change with a backup.

If the corrected deployment really runs, what the failure taught is used for your other projects. The Lessons page shows every
lesson, whether it helped, and whether deployments get better. You can switch each one off, and one that is wrong is dropped.

### Works beside you

On every page a small model may comment on what you just did, when it is worth saying. It can be asked, and it can be
switched off.

### Keeps people in charge

- Every organisation sees only its own projects, and roles decide who may do what.
- Step by step, nothing is written or delivered before you say so. Starting an automatic run says it for the files of the plan.
  New or dearer infrastructure, an environment that wants a confirmation, and whatever a rule asks for wait for a person in both.
  A rule can also ask for a second person. Whoever decides sees who asked, where it goes, which rule wants them to look, and
  what it costs.
- Every change is in a hash chain, and an administrator can have it checked on the Audit page.
- The agent connects out over mTLS and opens no port. It checks every command against its own copy of the rules.
- Values and keys are sealed. They are never written into a file and never shown to a model.

---

## For working on ForgeOps itself

With GNU Make and the toolchains installed:

```sh
make bootstrap   # verify the pinned toolchain, install the git hooks
make up          # start the default Compose profile, polling until readiness answers
```

`make down` stops the containers and preserves the volumes. The Compose profiles, the test containers, and what the setup
script does beyond this, such as the accounts for signing in, are in [`docs/development.md`](docs/development.md).

**What is reachable without signing in.** The health probes, the API documentation, the sign-in itself, and what proves
itself in another way: an agent with a pairing code, a signed webhook, and GitHub's answer to somebody who connected it.
`backend/src/auth/public_routes.py` is the whole list. Every other route requires an authenticated principal.

## Verifying a release

What the release pipeline builds is signed keyless with Cosign (OIDC → Fulcio → Rekor) and carries a
CycloneDX SBOM and an in-toto SLSA v1 provenance attestation. Nothing needs a shared secret
to check.

**`v0.1.0`, `v0.1.2`, `v0.2.0`, `v0.2.1`, `v0.2.2`, `v0.2.3` and `v0.3.0` have these. `v0.1.1` and `v0.1.3` do not**: files uploaded by hand stood in the way of the pipeline,
so they came out with a `checksums.txt` only.

```sh
# Signature and SBOM presence (design §13.4 `make verify-release`, criterion 16)
make verify-release ARTIFACT=forgeops-agent_<version>_<os>_<arch>.tar.gz

# SLSA provenance, verified from the Sigstore bundle. This works offline, because the
# Rekor inclusion proof travels inside the bundle.
cosign verify-blob-attestation \
  --bundle  forgeops-agent_<version>_<os>_<arch>.tar.gz.att.sigstore.json \
  --new-bundle-format --type slsaprovenance1 --check-claims=true \
  --certificate-identity-regexp '^https://github.com/parag8487/ForgeOps/.github/workflows/release.yml@refs/tags/v.*$' \
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \
  forgeops-agent_<version>_<os>_<arch>.tar.gz
```

Provenance is produced by `cosign attest-blob` rather than GitHub's artifact attestation
API, so it is **not** discoverable via `gh attestation verify`. See decision D-20 in
[`PROGRESS.md`](PROGRESS.md) for why.

The monorepo lives directly in the repository root: `agent/` (Go local agent and
CLI), `backend/` (FastAPI platform), `frontend/` (Next.js pages), `policies/`
(OPA and Cerbos), `infra/` (monitoring and service mesh settings), `scripts/`, `docs/`, and `.github/workflows/`. The four reference
documents at the root — `AI-Powered-DevOps-Platform-Complete-Technical-Research.md`,
`PRD.md`, `Tech-Stack-Analysis.md` and `phases.md` — are read-only inputs.

## Licence

ForgeOps is **open source under the Apache License 2.0** (`Apache-2.0`), the whole repository:
backend, frontend, policies, scripts, docs, and the `agent/` subtree (the local agent and the
CLI). You are free to use, modify and redistribute it, commercially or not, under the licence's
terms, which include an explicit patent grant.

Full texts: root [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE), plus [`agent/LICENSE`](agent/LICENSE)
and the agent's attribution notice in [`agent/NOTICE`](agent/NOTICE). `Apache-2.0` is the only
identifier used in package metadata, SPDX headers and SBOMs. Every contribution lands under
Apache-2.0.
