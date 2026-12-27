# Running ForgeOps

**Warning: the `docker-compose.yml` of this repository is for local development on a trusted machine only. It must never be
exposed to a network.** Every port listens on `127.0.0.1`, nothing in front of it speaks TLS, and the database password is the
one in the example file until you change it.

> Phase 0 had no general user authentication at all. Since Phase 1 people sign in with OpenID Connect, every change is asked
> about by role, organisations are kept apart, and agents have certificates. What is still missing for running it anywhere
> else is in [the last section](#before-any-non-local-deployment).
>
> This page is about running ForgeOps itself. How it deploys your projects is in
> [How a deployment is made](architecture.md#how-a-deployment-is-made).

## What the local topology publishes

The Compose project is named `forgeops`. These services start by default:

| Service            | Local binding     | Notes                                                           |
| :----------------- | :---------------- | :-------------------------------------------------------------- |
| `frontend`         | `127.0.0.1:3000`  | Next.js 16 (React 19) App Router web shell                      |
| `backend`          | `127.0.0.1:8000`  | FastAPI modular monolith; liveness health check only            |
| `backend-agent`    | `127.0.0.1:18443` | The agents' own listener, which demands a client certificate    |
| `worker`           | — (no port)       | Runs automatic deployments in the background (ARQ)              |
| `postgres`         | `127.0.0.1:5432`  | PostgreSQL 17 + pgvector                                        |
| `redis`            | `127.0.0.1:6379`  | Redis Stack 7.4 (caches, queue, limits, delivery to the agents) |
| `opa`              | `127.0.0.1:8181`  | The rules: ForgeOps' own, those of the MCP gateway, and yours   |
| `cerbos`           | `127.0.0.1:3592`  | What a role may do                                              |
| `authentik-server` | `127.0.0.1:9000`  | Authentik 2026.5.6, where people sign in                        |
| `authentik-worker` | — (no port)       | Authentik's background tasks                                    |
| `inngest`          | `127.0.0.1:8288`  | Durable execution, used only with `TASK_DISPATCHER=inngest`     |

These are the ports without a `.env`. `make init-env` and the setup script write others into it: the agents' port is 8443
after the first, and the second counts from 13000 (pages), 18000 (API), 18443, 15432, 16379, 18182, 13592 and 19000.

Every published port binds to `127.0.0.1` in the committed file rather than `0.0.0.0`, so a
laptop on an untrusted network is not serving a database. `CORS_ALLOW_ORIGINS` defaults to
exactly `http://localhost:3000` with no wildcard, so a hostile page cannot drive the API
from the developer's browser.

Optional profiles are never part of the default startup and are exercised separately:

- `docker compose --profile local-models up -d --wait` for AI models on your own computer (Ollama, about 6 GB to download). Nothing uses them unless `GENERATION_DEFAULT_ENDPOINTS` is empty; see `.env.example`.
- `docker compose --profile vault up -d --wait` for Infisical secret management.
- `docker compose --profile tools up -d --wait` for the `agent-dev` container carrying OpenTofu 1.12.5.
- `docker compose --profile observability up -d --wait` for the OTel monitoring tier (`otel-agent`, `otel-gateway`, `prometheus`, `mimir`, `loki`, `tempo`, `grafana`).

The host agent binary connects to `backend-agent` over mTLS via outbound-only WebSockets.

## 1-Click Automated Setup on Linux / Ubuntu (`./setup.sh`)

For fresh Linux installations—particularly Ubuntu 22.04 LTS or 24.04 LTS (or Ubuntu 20.04 LTS with Python 3.10+) on lab or development workstations lacking Docker or build tools:

```bash
chmod +x setup.sh
./setup.sh
```

### Prerequisites

- **Operating System**: Ubuntu 22.04 LTS or 24.04 LTS (Ubuntu 20.04 LTS requires Python 3.10+ package).
- **Disk Space**: At least ~10 GB free space for the Docker images. Models on your own computer need about 6 GB more.
- **Memory**: ~4 GB RAM minimum (a 2 GB safe swapfile is created automatically on low-RAM machines if filesystem allows).
- **Privileges**: sudo rights for initial package and Docker group configuration (`usermod -aG docker`).
- **Network**: Internet access for initial Docker repository setup and base image pulls.

`setup.sh` handles package manager locks (`unattended-upgrades`), installs Docker CE and Compose V2 plugin, sets up non-root docker group permissions, detects free ports, generates cryptographic keys and internal CA certificates, creates the accounts for signing in, runs migrations, boots the services, and validates the entire stack against `/health/ready`. `setup.cmd` is its counterpart on Windows, with `winget` and Docker Desktop.

## The AI key

ForgeOps thinks with a hosted model. Sign in as an administrator, open **AI models**, and add a Google Gemini key. It is
sealed and used at once; nothing has to be restarted. `LLM_KEY_GOOGLE` in `.env` works too.

- A free key answers a small number of requests a day for each model, which is enough to try a project or two. The next
  model in the list answers when one is used up.
- With a free key, Google may use what is sent to improve its products, and people there may read it. For private code, use
  a key whose project has billing turned on ([terms](https://ai.google.dev/gemini-api/terms)).

## Deploying to AWS

Connect the account under **Integrations**, or when a plan first needs it. The agent has to be paired and running on the
computer where the project is.

| Way                           | What it needs                                                                                |
| :---------------------------- | :------------------------------------------------------------------------------------------- |
| Sign in with the browser      | AWS CLI 2.32 or newer on the agent's computer (`aws --version`)                              |
| A login that is already there | a profile that works in a terminal, for example `aws sts get-caller-identity --profile work` |
| Access key                    | the key of an IAM user made for this. Not the root user's                                    |

- **What the login may do** decides what can be deployed. For a first try, `PowerUserAccess` together with
  `IAMFullAccess` is enough, because most projects need roles of their own. The account's page names what is refused.
- **Costs** are shown before anything is made, per resource and per month, from AWS's own price list. Every plan that costs
  more than what runs now waits for a yes. What is left running costs money: take it down on the deployment's page.
- **OpenTofu** is installed by ForgeOps with one button, and **Docker** has to run when an image is built.
- To see the real bill, ForgeOps asks Cost Explorer, which costs one cent for each question. It never does so by itself.

## Starting and stopping (Make & Compose)

```sh
make up      # init-env, then docker compose up -d --wait, then poll /health/ready
make logs    # docker compose logs -f --tail=100
make down    # unprofiled docker compose down
```

`make up` depends on `make init-env`, which creates `.env` from the committed
`.env.example` only when `.env` is absent and never overwrites an existing file, and on `make init-ca`, which puts
a development CA for the agents into it. Direct `docker compose up -d --wait` on a fresh clone starts everything
but `backend-agent`, which has no CA then and says so.

Neither creates the accounts for signing in. The setup script does, and
[development.md](development.md#signing-in-without-the-setup-script) says how to do it by hand.

Database schema: `make migrate` runs `alembic upgrade head` inside the backend container.
The schema spans migrations `0001_initial` through `0045_sites_on_vercel`.

## Health versus readiness when operating the stack

These two probes answer different questions, and conflating them is the most common
operational mistake here.

| Probe                | Question                                 | Dependency I/O                                                     | During an outage of a dependency                                  |
| :------------------- | :--------------------------------------- | :----------------------------------------------------------------- | :---------------------------------------------------------------- |
| `GET /health`        | Is the process alive and accepting work? | none                                                               | still `200` — do not restart the container on a dependency outage |
| `GET /health/ready`  | Can the process serve dependent traffic? | PostgreSQL `SELECT 1`, Redis `PING`, Cerbos, OPA, 2 s timeout each | RFC 9457 `503` naming each failed or timed-out dependency         |
| `GET /api/v1/health` | Versioned informational liveness echo    | none                                                               | still `200`                                                       |

The Compose backend container health check uses `/health` only, deliberately: a transient
data-plane outage must not make Docker mark the backend unhealthy and restart it.
`scripts/dev-up.sh` polls `/health/ready` separately after startup, with a bounded timeout
and named failure output. The backend also starts successfully when PostgreSQL and Redis are
unreachable — startup fails fast only on invalid local configuration — and readiness
recovers on its own once the dependencies return, without restarting the process.

## Configuration

Configuration is 12-factor environment variables, validated at startup. `.env.example` is
the committed baseline inventory and contains placeholder secret values only; never commit a
real secret. Compose interpolation in port and build-argument expressions does not read
`env_file`, so every such expression carries an explicit safe local default.

Frontend public variables (`NEXT_PUBLIC_API_BASE_URL`, `NEXT_PUBLIC_APP_NAME`) are inlined
at build time. They are passed as Docker `ARG`/`ENV` values in the builder stage before
`pnpm build`; supplying them only at runtime has no effect. They are shipped to the browser
and must never hold a secret or a server-internal Compose hostname.

## Release artifacts

The agent is released through GoReleaser for six `CGO_ENABLED=0` targets, with Syft
CycloneDX SBOMs, Cosign keyless signatures, and SLSA provenance. `make sbom`,
`make release-snapshot`, and `make verify-release` cover generation, unpublished validation,
and verification of a published artifact. An artifact that cannot be verified is not a
release. Keyless signing needs network access to Sigstore at release time. Pushing the tag is the whole release: files that
somebody uploads by hand under the same tag are replaced. `v0.1.1` and `v0.1.3` are from before that. The files uploaded by
hand stood in the way of the workflow, so these two have checksums only.

Each artifact is published alongside `.sig` and `.pem` (Cosign keyless signature and Fulcio
certificate), `.sbom.json` (CycloneDX), `.intoto.jsonl` (the signed DSSE envelope carrying
an in-toto SLSA v1 provenance statement), and `.att.sigstore.json` (a Sigstore bundle with
the same attestation plus its Rekor inclusion proof).

Provenance comes from `cosign attest-blob`, not from GitHub's artifact attestation API,
because that API is unavailable for private repositories outside GitHub Enterprise Cloud
(decision D-20 in `PROGRESS.md`). Two consequences are worth knowing:

- `gh attestation verify` will **not** find these attestations. Verify them with cosign.
- Verifying from the bundle needs no access to Rekor, because the inclusion proof is
  embedded, so it works behind a network that blocks or intercepts `rekor.sigstore.dev`:

```sh
cosign verify-blob-attestation \
  --bundle  <artifact>.att.sigstore.json \
  --new-bundle-format --type slsaprovenance1 --check-claims=true \
  --certificate-identity-regexp '^https://github.com/parag8487/ForgeOps/.github/workflows/release.yml@refs/tags/v.*$' \
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \
  <artifact>
```

The native GitHub attestation step is retained in `release.yml` and gated on
`github.event.repository.private == false`. It reports `skipped` while the repository is
private and starts producing attestations by itself if the repository is made public.

## Before any non-local deployment

Nobody has run ForgeOps on a server for several people yet, so treat this as a list of what has to be done and not as a
supported way. The committed compose file is not made for it:

- **TLS** in front of the pages, the API and the sign-in, with one public name each. `OIDC_PUBLIC_BASE_URL` and
  `CORS_ALLOW_ORIGINS` have to name them.
- **`APP_ENV=production`**, which refuses to start while a secret is empty.
- **Passwords of your own** for PostgreSQL. `setup.sh` makes the other secrets, and not the database passwords.
- **No account of the tests.** An installation from before 24 December 2026 has `forgeops-e2e-admin`, an administrator whose
  password is in the repository. Running `setup.sh` again closes it. Look in Authentik that it is inactive.
- **A client secret of your own** between ForgeOps and Authentik. Setup makes one for each installation. One from before
  26 December 2026 has a constant that is in the repository; running `setup.sh` again replaces it on both sides.
- **A backup** of the PostgreSQL volume, and apart from it of `LOCAL_SECRET_SEAL_KEY` and `ENVELOPE_PEPPER`. Without those two
  nobody can open the values in the backup, and every agent has to be paired again.
- **The agents' port.** They connect out to `backend-agent` with a client certificate (`AGENT_CONNECT_HOST`). It is the only
  port that has to be reachable from where the projects are.
- **People.** Accounts are made in Authentik. Its groups decide who is a viewer, a developer or an administrator.
