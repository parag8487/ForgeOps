# ForgeOps

**The open-source, self-hosted DevOps engineer. It reads your project, asks what you want, writes the files your project needs, deploys it, and looks after it.**

Point ForgeOps at a project. It scores how ready the project is, asks the questions an experienced engineer would ask,
proposes each file with its reason, writes the ones you approve, and delivers them: to Docker on your computer, to a
Kubernetes cluster, to **AWS**, to GitHub, to Vercel or to Cloudflare Pages. When something fails, it reads the exact output and corrects what
caused it. You decide which files it writes, and you see every price before anything is made.

### Why ForgeOps matters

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

### By the numbers

|            |                                                                                                             |
| :--------- | :---------------------------------------------------------------------------------------------------------- |
| Languages  | Python (FastAPI), TypeScript (Next.js 16 / React 19), Go agent, Rego policies                               |
| Test suite | 321 Python, 142 Go and 84 frontend test files, plus mutation testing                                        |
| CI         | 5 GitHub Actions workflows: CI, end-to-end, Kubernetes, mutation, signed release                            |
| Policies   | 7 Rego policy modules and 6 Cerbos resource policies, with their own tests                                  |
| Services   | 11 containers by default: PostgreSQL + pgvector, Redis, OPA, Cerbos, Authentik, Inngest and ForgeOps itself |

### Where it stands

On 26 December 2026:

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
- **The pages were built anew on 31 December 2026**, and are on `main` and not in a release yet: six areas, a dashboard with the
  deployment that runs now, and one line for each deployment that splits to its places.
- **Several places in one deployment** are tested on a real database, with the outcome of each place played. With the real Gemini
  and Docker, the part on one's own computer ran. A whole run to Vercel and GitHub in real accounts has not been done.
- **The published agent is `v0.2.3`**, built and signed by the release workflow. One before `v0.2.0` pairs and scans, and cannot
  deliver a plan.
- **It is made for one computer or a small team**, not for a server on the internet.
  [What is missing for that](docs/deployment.md#before-any-non-local-deployment).

What was done last, and what comes next, is at the top of [`PROGRESS.md`](PROGRESS.md).

### Who it is for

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
- **How it works:** [the whole system on one page](docs/architecture/FORGEOPS_CANONICAL_ARCHITECTURE.md), and
  [how a deployment is made](docs/architecture.md#how-a-deployment-is-made), step by step.
- **Design documents:** [the engine](docs/superpowers/specs/2026-12-22-senior-engineer-planner-design.md) and
  [AWS](docs/superpowers/specs/2026-12-23-aws-design.md).
- **The longer descriptions** for presenting the project are at the root: the
  [master document](FORGEOPS_PROJECT_MASTER_DOCUMENT.md), the [system design](FORGEOPS_SYSTEM_DESIGN.md), the
  [technical specification](FORGEOPS_DEEP_ARCHITECTURE_SPEC.md), the [presentation](FORGEOPS_SYSTEM_PRESENTATION.md) and the
  [diagrams](ARCHITECTURE-DIAGRAMS.md). They describe the system of 2026-12-24, with the pages and counts of 2027-01-02.
- **How it was built, and what went wrong on the way:** the [learning journal](docs/LEARNING-JOURNAL.md), and the
  [engineering write-ups](https://github.com/parag8487/engineering-writeups) with a case study.

## Running on Linux / Ubuntu (1-Click Master Setup)

For Linux systems — especially **fresh installations such as college lab computers or cloud VMs** running
Ubuntu 22.04 LTS or 24.04 LTS (or Ubuntu 20.04 LTS with Python 3.10+ installed) that have **no Docker**,
missing build tools, or stopped services — use the master setup script. It installs everything the stack
needs, configures the environment, and then starts and verifies the entire platform.

### Step-by-Step: From Cloning to Running Platform

Open your Ubuntu terminal and execute the following commands:

```bash
# 1. Clone the repository
git clone https://github.com/parag8487/ForgeOps.git
cd ForgeOps

# 2. Grant execute permissions to the setup script
chmod +x setup.sh

# 3. Run the 1-click master setup
./setup.sh
```

That is the whole install. No manual installation of Docker, PostgreSQL, Redis, or Node.js is required.
Once the script completes, the services are healthy, and you can open your browser at **<http://localhost:13000>**.

On **Windows**, `setup.cmd` does the same: it installs what is missing with `winget` and starts everything in Docker Desktop.

Then three things are left, and the start page leads through them: add a model key (a free
[Google Gemini key](https://aistudio.google.com/) is enough to try it), [connect the agent](docs/connecting-an-agent.md) on
the computer where your project is, and create the project.

### Before you start

| Requirement          | Why                                                   | If it is missing                                                                      |
| :------------------- | :---------------------------------------------------- | :------------------------------------------------------------------------------------ |
| **Supported OS**     | Ubuntu 22.04 / 24.04 LTS (or 20.04 w/ Py 3.10+)       | Ubuntu 22.04+ includes Python >= 3.10 in base repos; 20.04 requires Python 3.10+ pkg  |
| **~10 GB free disk** | four images plus their base layers                    | the script stops with the measured free space rather than failing deep inside a build |
| **Internet access**  | Docker's repository, PyPI, base images, and the model | —                                                                                     |
| **sudo rights**      | Docker and system packages                            | —                                                                                     |
| **~4 GB RAM**        | Authentik alone wants about 1 GB                      | under 2.5 GB with no swap, a safe 2 GB swapfile is created if filesystem supports it  |

A first run takes roughly **10–20 minutes**, most of it pulling base images and building. Later
runs detect the existing images and finish in seconds.

### What `setup.sh` handles automatically

1. **Balances the package-manager lock.** A freshly booted Ubuntu is usually running
   `unattended-upgrades`, which holds the `dpkg` lock. The script configures `apt` to _wait_ for it
   (up to 5 minutes) instead of failing — so a normal first boot does not produce a spurious
   "could not install Docker".
2. **Docker Engine and Compose V2.** Adds Docker's official GPG keyring and repository
   (`download.docker.com/linux/ubuntu`) and installs `docker-ce`, `docker-ce-cli`,
   `containerd.io`, `docker-buildx-plugin` and `docker-compose-plugin`. If that repository is
   unreachable it falls back to the distribution packages, and if the Compose V2 plugin is still
   absent it downloads the plugin binary directly.
3. **Secure Docker group permissions.** Adds your user to the `docker` group (`usermod -aG docker`).
   It never weakens system security with insecure world-writable socket permissions (`chmod 666`).
   It activates group membership immediately in the launcher subshell via `sg docker` when available,
   or provides clear diagnostic instructions to activate it (`newgrp docker`).
   _(Note: membership in the docker group grants root-equivalent administrative privileges on the host)._
4. **Daemon startup on any init system.** `systemctl` where systemd is present, `service` otherwise
   — covering WSL2 and container hosts as well as a normal desktop.
5. **Python Compatibility.** Detects existing host Python (≥ 3.10) for host-side provisioning and
   launcher tasks (such as internal CA generation, port probing, and Authentik initialization).
   Ubuntu 22.04 LTS (Python 3.10) and Ubuntu 24.04 LTS (Python 3.12) are supported out of the box
   using official distribution packages without requiring third-party PPAs. Ubuntu 20.04 LTS (which
   ships Python 3.8 by default) requires manual installation of a Python 3.10+ package. The full
   backend runtime runs inside Docker pinned to Python 3.13.
6. **Low-memory and safe swap protection.** Under 2.5 GB available RAM with no swap, it verifies
   filesystem compatibility (safely skipping swapfile creation on Btrfs or ZFS to prevent filesystem
   corruption) and checks for at least 4 GB free disk before creating a 2 GB swapfile, preventing
   container builds from being OOM-killed.
7. **Free-capacity check.** Refuses to start a build that cannot fit, printing the actual available
   bytes and how to reclaim more, rather than failing partway through.
8. **Port collision avoidance.** Finds free host ports for PostgreSQL, Redis, Cerbos, OPA, Authentik,
   backend and frontend, and records them in `.env`. A machine already using 3000 or 8080 is fine.
9. **Secrets and certificates.** Generates cryptographically random values for the Authentik key, bootstrap
   token and admin password, the envelope pepper and the key that seals stored values, and a development
   internal CA, into `.env`. It never overwrites a secret that already exists. The PostgreSQL passwords stay
   those of `.env.example`; the database listens on this computer only.
10. **Full boot and verification.** Builds the images, starts the services in dependency order,
    provisions the Authentik identity provider, applies the database migrations, and then **proves**
    the result — reading `/health/ready`, confirming the identity provider is reachable from both the
    backend and a browser, and checking that sign-in actually starts. It does not report success just
    because containers started.

### Options

```bash
./setup.sh --fresh                    # rebuild from scratch, deleting the data volumes (asks first)
./setup.sh --fresh --force            # the same, without the confirmation prompt
./setup.sh --skip-install             # never install anything; fail if something is missing
./setup.sh --rebuild                  # force an image rebuild
./setup.sh --no-browser               # do not open a browser at the end
./setup.sh --no-reset                 # reuse existing containers instead of replacing them
```

### If something goes wrong

The script stops at the first real problem and prints what to do next. The two most common:

| Symptom                                                    | Cause and fix                                                                                                                    |
| :--------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------- |
| `Docker daemon did not answer after starting.`             | Inside WSL2 or a container, systemd is absent. Start Docker Desktop, or run `sudo service docker start` and re-run `./setup.sh`. |
| `only N GB free on the filesystem holding /var/lib/docker` | Free space, or reclaim what Docker is holding: `docker system prune -a --volumes`, then re-run.                                  |

To see why the stack itself is unhappy: `docker compose logs -f backend`.

### Verifying the setup script itself

The launcher's behaviour is covered by a harness that runs on real Ubuntu and mutates nothing:

```bash
docker run --rm -v "$PWD:/mnt" -w /mnt ubuntu:24.04 bash scripts/test-start-forgeops.sh
```

### Services and Default Credentials

Once `setup.sh` finishes, the stack is fully operational:

| Surface                     | Local URL                             | Notes                                         |
| :-------------------------- | :------------------------------------ | :-------------------------------------------- |
| **Frontend Web Dashboard**  | <http://localhost:13000>              | Main UI for codebase analysis and deployments |
| **Backend REST API & Docs** | <http://localhost:18000/api/v1/docs>  | Interactive Swagger documentation             |
| **Readiness Health Probe**  | <http://localhost:18000/health/ready> | Comprehensive microservice readiness status   |
| **Authentik Admin Portal**  | <http://localhost:19000/if/admin/>    | Identity provider administration              |

**Signing in:**

Setup creates three role accounts: `parag` (admin), `parag-developer` and `parag-viewer`. They
share one password, which is **generated randomly for your install**. It is printed in the
summary at the end of setup and stored in `.env` as `FORGEOPS_DEV_LOGIN_SECRET`, so re-running
setup keeps it.

Nobody else can sign in. Setup before 24 December 2026 also made `forgeops-e2e-admin`, an administrator for the browser
tests whose password is in this repository. Running setup again closes that account.

If a port was already taken on your machine, the script will have moved that service and printed
the new value. The URLs above are also written into `.env`, and the final summary repeats the
addresses actually in use.

**The services.** Eleven start by default:

1. `postgres`: PostgreSQL 17 with `pgvector`; everything that has to survive.
2. `redis`: Redis Stack 7.4; queues, rate limits, streams and caches.
3. `opa`: Open Policy Agent 1.4.2; decides whether a change is allowed, needs approval, or is refused.
4. `cerbos`: Cerbos 0.54.0; decides what a role may do with a resource.
5. `authentik-server`: Authentik 2026.5.6; signs people in (OIDC).
6. `authentik-worker`: its background tasks.
7. `backend`: the FastAPI application (Python 3.13).
8. `backend-agent`: the mTLS listener that agents connect to.
9. `worker`: runs Automatic mode in the background.
10. `frontend`: the Next.js 16 pages.
11. `inngest`: durable execution for release pipelines, used only with `TASK_DISPATCHER=inngest`.

Others start when they are asked for: `--profile local-models` (Ollama), `--profile vault` (Infisical), `--profile tools`
(`agent-dev`), and `--profile observability` (OpenTelemetry, Prometheus, Mimir, Loki, Tempo, Grafana).

---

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

## Alternative Start Methods (Make & Compose)

For systems with GNU Make and pre-installed toolchains:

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

**`v0.1.0`, `v0.1.2`, `v0.2.0`, `v0.2.1`, `v0.2.2` and `v0.2.3` have these. `v0.1.1` and `v0.1.3` do not**: files uploaded by hand stood in the way of the pipeline,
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
