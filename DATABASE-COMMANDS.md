# Database Reference — Commands for Inspecting ForgeOps Data

A copy-paste reference for showing the data the platform actually stores. Every table and column
named below exists in the migrations up to revision `0043`, compared on 2026-12-23. The queries were
not run again after that comparison.

> **Container names are fixed.** Compose derives them from the project name in `docker-compose.yml`,
> so they are `forgeops-postgres-1` and `forgeops-redis-1` whatever the folder is called and
> regardless of which host ports are in use.

---

## Quick start — the two commands most likely to be asked for

```bash
# Every table in the database, with its size
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c "\dt+"

# Every key in Redis
docker exec forgeops-redis-1 redis-cli KEYS '*'
```

---

## 1. Entering the databases interactively

### PostgreSQL

```bash
docker exec -it forgeops-postgres-1 psql -U forgeops -d forgeops
```

You land at a `forgeops=#` prompt. Useful meta-commands once inside:

| Command           | What it does                                         |
| :---------------- | :--------------------------------------------------- |
| `\dt`             | list all tables                                      |
| `\dt+`            | list tables with size and description                |
| `\d users`        | describe the `users` table — columns, types, indexes |
| `\d+ change_sets` | the same, with storage details                       |
| `\l`              | list all databases                                   |
| `\du`             | list database roles                                  |
| `\x`              | toggle expanded output (readable for wide rows)      |
| `\q`              | quit                                                 |

### Redis

```bash
docker exec -it forgeops-redis-1 redis-cli
```

You land at `127.0.0.1:6379>`. Useful commands:

| Command            | What it does                                     |
| :----------------- | :----------------------------------------------- |
| `KEYS *`           | every key — fine here, but see the warning below |
| `SCAN 0 COUNT 100` | paginated key listing, safe on a large keyspace  |
| `DBSIZE`           | number of keys                                   |
| `TYPE <key>`       | the data type of a key                           |
| `GET <key>`        | read a string value                              |
| `TTL <key>`        | seconds until expiry, `-1` if none               |
| `INFO keyspace`    | per-database key counts                          |
| `QUIT`             | leave                                            |

---

## 2. PostgreSQL — tables in this platform

The database holds **52 tables**, and `alembic_version` beside them. The ones worth showing:

| Table                                    | What it holds                                                                                                                |
| :--------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------- |
| `users`                                  | accounts synced from the identity provider, with their role                                                                  |
| `sessions`                               | live login sessions, one row per authenticated browser                                                                       |
| `projects`                               | imported repositories and folders                                                                                            |
| `file_tree`                              | every indexed path in a project                                                                                              |
| `file_contents`                          | the content of each indexed file, with secrets replaced (what the AI is grounded on)                                         |
| `embeddings` / `embeddings_local`        | vectors per file chunk, 1536 numbers from Voyage or 1024 from a local model; empty by default, and nothing searches them yet |
| `analysis_reports`                       | readiness scores, their six categories and what was found in the project                                                     |
| `deployment_plans`                       | the engineer's plans: questions, answers, files, steps, the prompt, and what the AI used                                     |
| `generation_runs`                        | each time files were written: model, attempts, tokens, outcome                                                               |
| `change_sets`                            | a proposed change, awaiting or past approval; since `0042` also what the agent answered                                      |
| `change_items`                           | the individual file operations inside a change set                                                                           |
| `approvals`                              | who approved or rejected which change set, and when                                                                          |
| `audit_events`                           | the hash-linked, tamper-evident audit chain                                                                                  |
| `agent_devices`                          | paired agents, their status and last heartbeat                                                                               |
| `environments` / `environment_variables` | deployment targets, their AWS account and region, and their values (secret ones sealed)                                      |
| `deployments`                            | what was deployed: the step of the plan, the agent's report, whether it is healthy                                           |
| `autonomous_deployments`                 | automatic runs, with their stages, logs and events in three more tables                                                      |
| `cloud_accounts`                         | connected AWS accounts: how to sign in, the region, the state bucket                                                         |
| `incidents`                              | failures and what broke while it ran; analyses, fixes and healing have tables of their own                                   |
| `policies` / `policy_bundles`            | rules of your own, and the published bundles of ForgeOps' own rules                                                          |
| `provider_credentials`                   | the sealed keys of AI providers                                                                                              |
| `secrets`                                | the vault: sealed values, or the folder in Infisical (never plaintext)                                                       |
| `alembic_version`                        | the applied migration revision                                                                                               |

### List every table

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c "\dt"
```

### Row count for every table at once (the good demo)

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c "
SELECT relname AS table, n_live_tup AS rows
FROM pg_stat_user_tables
ORDER BY n_live_tup DESC, relname;"
```

### Row count from exact counts, not statistics

`n_live_tup` above is an estimate maintained by autovacuum. For exact numbers:

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c "
SELECT 'users' AS table, count(*) FROM users
UNION ALL SELECT 'projects', count(*) FROM projects
UNION ALL SELECT 'file_tree', count(*) FROM file_tree
UNION ALL SELECT 'file_contents', count(*) FROM file_contents
UNION ALL SELECT 'embeddings', count(*) FROM embeddings
UNION ALL SELECT 'analysis_reports', count(*) FROM analysis_reports
UNION ALL SELECT 'deployment_plans', count(*) FROM deployment_plans
UNION ALL SELECT 'generation_runs', count(*) FROM generation_runs
UNION ALL SELECT 'change_sets', count(*) FROM change_sets
UNION ALL SELECT 'approvals', count(*) FROM approvals
UNION ALL SELECT 'audit_events', count(*) FROM audit_events
UNION ALL SELECT 'agent_devices', count(*) FROM agent_devices
UNION ALL SELECT 'deployments', count(*) FROM deployments
UNION ALL SELECT 'cloud_accounts', count(*) FROM cloud_accounts
UNION ALL SELECT 'incidents', count(*) FROM incidents
ORDER BY 2 DESC;"
```

### Structure of a single table

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c "\d change_sets"
```

### Sample rows — the tables that show something meaningful

```bash
# Users and their roles
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, email, role, is_active, created_at FROM users ORDER BY created_at LIMIT 10;"

# Projects, with the path each was imported from
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, name, path, created_at FROM projects ORDER BY created_at DESC LIMIT 10;"

# Indexed file tree
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT path FROM file_tree ORDER BY path LIMIT 30;"

# Readiness reports with their scores
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, project_id, score, created_at FROM analysis_reports ORDER BY created_at DESC LIMIT 5;"

# The engineer's plans: how far each one is, and what stopped it
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, mode, stage, working, problem, created_at
     FROM deployment_plans ORDER BY created_at DESC LIMIT 5;"

# Generation runs: the model that answered, how many tokens, whether a provider or the cache served it
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, status, endpoint_id, served_from, iterations_used, prompt_tokens, completion_tokens, created_at
     FROM generation_runs ORDER BY created_at DESC LIMIT 5;"

# Change sets, with the blast-radius verdict that gates them
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, operation, status, blast_radius_score, blast_radius_verdict, created_at
     FROM change_sets ORDER BY created_at DESC LIMIT 5;"

# The individual file operations inside change sets
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT change_set_id, file_path, action, ordinal FROM change_items ORDER BY file_path LIMIT 20;"

# Who approved what, and when
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT change_set_id, approver_id, status, created_at
     FROM approvals ORDER BY created_at DESC LIMIT 10;"

# The audit chain, most recent first
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT seq, actor_kind, action, resource_kind, outcome, created_at
     FROM audit_events ORDER BY seq DESC LIMIT 5;"

# The audit chain's hash links — each row commits to the one before it
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT seq, encode(prev_hash,'hex') AS prev, encode(hash,'hex') AS hash
     FROM audit_events ORDER BY seq DESC LIMIT 3;"

# Paired agents and whether they are live
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, status, agent_version, last_seen FROM agent_devices ORDER BY created_at DESC LIMIT 5;"

# Deployments: where to, what kind, and whether they work
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT d.id, e.name AS environment, d.delivery->>'kind' AS kind, d.status, d.healthy, d.created_at
     FROM deployments d JOIN environments e ON e.id = d.environment_id
     ORDER BY d.created_at DESC LIMIT 5;"

# Automatic runs, and the stage each one reached
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT id, strategy, status, current_stage, progress_pct, created_at
     FROM autonomous_deployments ORDER BY created_at DESC LIMIT 5;"

# Connected AWS accounts, without the sealed key
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT name, kind, account, region, state_bucket, problem FROM cloud_accounts ORDER BY created_at DESC LIMIT 5;"

# Open incidents, the most frequent first
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT severity, source, title, occurrences, last_seen_at
     FROM incidents WHERE resolved_at IS NULL ORDER BY occurrences DESC LIMIT 10;"

# Vectors stored (0 as long as EMBEDDING_BACKEND is none, which is the default)
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT (SELECT count(*) FROM embeddings) AS voyage, (SELECT count(*) FROM embeddings_local) AS local;"
```

If a column is ever renamed, `\d <table>` is the authority. Check it rather than trusting this list.

### Wide rows are easier to read vertically

Add `-x` to any `-c` command to print one column per line:

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -x -c \
  "SELECT * FROM generation_runs ORDER BY created_at DESC LIMIT 1;"
```

### Which migration is applied

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT version_num FROM alembic_version;"
```

The newest revision in this repository is `0043`.

### Database roles

The platform knows three, so that the application cannot alter its own schema or rewrite the audit log:

```bash
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c "\du"
```

| Role                | Used by                                     |
| :------------------ | :------------------------------------------ |
| `forgeops`          | the container's superuser (`POSTGRES_USER`) |
| `forgeops_app`      | the running backend — data access only      |
| `forgeops_migrator` | Alembic migrations — owns the schema        |

The two smaller roles get their passwords from `FORGEOPS_APP_DB_PASSWORD` and `FORGEOPS_MIGRATOR_DB_PASSWORD` when the
database is made, and the backend signs in with them through `DATABASE_URL` and `ALEMBIC_DATABASE_URL`.
`python scripts/check-db-roles.py` says whether that arrangement is in effect.

---

## 3. Redis — keys in this platform

Redis holds ephemeral state: caches, rate-limit buckets, the queue of the worker, and the in-flight envelope
bookkeeping. **Nothing here is the system of record.** Losing it costs caches, sign-ins that are under way and work that
was queued at that moment, and nothing that has happened.

| Prefix                                        | Holds                                                                      |
| :-------------------------------------------- | :------------------------------------------------------------------------- |
| `ai:cache:l1:`                                | answers of models, by the exact request                                    |
| `ai:cache:l2:`                                | the same by meaning, only with a model for embeddings                      |
| `ai:ratelimit:`                               | the buckets that limit the calls to a model                                |
| `forgeops:agentcmd:`                          | the stream of commands for one agent                                       |
| `forgeops:agentsession:`                      | which backend process holds an agent's session                             |
| `forgeops:cmdchangeset:`                      | the change set a delivered command belongs to                              |
| `forgeops:cmddevice:`                         | the agent a command was sent to                                            |
| `forgeops:nonce:`                             | envelope nonces, so a replayed command is refused                          |
| `forgeops:envseq:`                            | per-device envelope sequence numbers, so `seq` cannot go backwards         |
| `forgeops:devtok:revoked`                     | the revoked agents, asked before every message of one                      |
| `pair:`                                       | pairing codes that wait to be used, by their HMAC                          |
| `forgeops:pair:ip:` / `forgeops:pair:global:` | the limits on trying pairing codes                                         |
| `forgeops:oidc:state:` / `githublink:state:`  | sign-ins that are under way, at the identity provider and at GitHub        |
| `forgeops:engineer:`                          | what the engineer has already said to somebody, so that it is not repeated |
| `forgeops:watch:`                             | the round of the watchman, and what it found out of order once             |
| `mcp:tools:` / `mcp:task:`                    | the MCP gateway's tool lists and tasks                                     |
| `forgeops` / `arq:job:` / `arq:result:`       | the worker's queue, its jobs and their results                             |
| `forgeops:health-check`                       | the worker's own sign of life                                              |

> The prefixes come from the code, searched on 2026-12-23, and not from a running stack. If the code adds a namespace,
> this table is what goes stale: check with the command below rather than trusting it. Two names that look like keys are
> channels and never show up in a listing: `forgeops:cmdresult:` and `forgeops:sse:command:`.

### Every key

```bash
docker exec forgeops-redis-1 redis-cli KEYS '*'
```

> **`KEYS` blocks the server while it scans.** It is fine on a development keyspace of this
> size (tens to hundreds of keys). On anything large, use `SCAN 0 COUNT 100` and follow the
> returned cursor instead.

### Keys by prefix, with counts

```bash
docker exec forgeops-redis-1 redis-cli --scan --pattern 'ai:cache:l1:*' | wc -l
docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:agentcmd:*' | wc -l
docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:nonce:*' | wc -l
docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:envseq:*' | wc -l

# Every namespace in use, without knowing them in advance
docker exec forgeops-redis-1 redis-cli --scan | awk -F: '{print $1":"$2}' | sort | uniq -c
```

### Total keys and memory

```bash
docker exec forgeops-redis-1 redis-cli DBSIZE
docker exec forgeops-redis-1 redis-cli INFO keyspace
docker exec forgeops-redis-1 redis-cli INFO memory | grep -E 'used_memory_human|maxmemory_human'
```

### Inspect one key

```bash
# The first key of each kind, so these work without knowing today's ids
ENVSEQ=$(docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:envseq:*' | head -1)
NONCE=$(docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:nonce:*' | head -1)

# What type is it?
docker exec forgeops-redis-1 redis-cli TYPE "$ENVSEQ"

# Read it (strings)
docker exec forgeops-redis-1 redis-cli GET "$ENVSEQ"

# How long until it expires?
docker exec forgeops-redis-1 redis-cli TTL "$NONCE"
```

Substitute a literal key if you prefer — the ids are per-device and per-command, so any
example written down here would be expired by the time it is read:

```bash
docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:envseq:*' | head -1
```

### Vector index used by the semantic cache

Redis Stack exposes RediSearch. ForgeOps does not use it: the cache keeps its vectors in ordinary hashes, one per
model, so this list is empty and that is expected. The command is here for the case where an index is added:

```bash
docker exec forgeops-redis-1 redis-cli FT._LIST
```

---

## 4. Find the live ports before connecting from the host

The setup script moves services off a port that is already taken, so the numbers are not guaranteed. Read them from
`.env` at the repository root (only the lines named here, because the file also holds secrets):

```bash
grep -E '^(POSTGRES_PORT|REDIS_PORT|BACKEND_PORT|FRONTEND_PORT|AUTHENTIK_PORT)=' .env
```

What they start from:

| Service     | Setup script | `docker compose up` without a `.env` |
| :---------- | :----------- | :----------------------------------- |
| PostgreSQL  | 15432        | 5432                                 |
| Redis       | 16379        | 6379                                 |
| Backend API | 18000        | 8000                                 |
| Frontend    | 13000        | 3000                                 |
| Authentik   | 19000        | 9000                                 |

To connect from the host rather than `docker exec`, use the host port:

```bash
psql -h 127.0.0.1 -p 15432 -U forgeops -d forgeops
redis-cli -h 127.0.0.1 -p 16379
```

Both are bound to `127.0.0.1` only, so neither is reachable from another machine. That is
deliberate, and it is also why `docker exec` is the simpler route when demonstrating on a lab
machine.

The password is `POSTGRES_PASSWORD` in `.env`. Where `PGPASSWORD` is set, `psql` in the
container does not need it, because the container authenticates locally as the superuser.

---

## 5. Container names, if `docker exec` says "No such container"

```bash
docker compose ps --format '{{.Service}}  {{.Name}}  {{.State}}'
```

The names are stable, because the project name is written into `docker-compose.yml`, but confirm rather than assume:

```bash
docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'postgres|redis'
```

---

## 6. A one-command summary to show at a glance

```bash
echo "=== PostgreSQL ==="
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT count(*) AS tables FROM pg_tables WHERE schemaname='public';"
docker exec forgeops-postgres-1 psql -U forgeops -d forgeops -c \
  "SELECT relname AS table, n_live_tup AS rows FROM pg_stat_user_tables
    WHERE n_live_tup > 0 ORDER BY n_live_tup DESC LIMIT 12;"
echo
echo "=== Redis ==="
docker exec forgeops-redis-1 redis-cli DBSIZE
docker exec forgeops-redis-1 redis-cli --scan --pattern 'ai:cache:*' | wc -l
docker exec forgeops-redis-1 redis-cli --scan --pattern 'forgeops:*' | wc -l
```

---

## Notes

- **Read-only.** Every command here is a query. None of them modifies, drops or truncates
  anything, and none of them needs the stack to be stopped.
- **`docker exec` needs the container running.** If a service is down, `docker compose up -d`
  first, or read the host-port table above and connect from the host instead.
- **The PostgreSQL password is the one from `.env.example`** unless you changed it before the database was made. The setup
  script generates other secrets, not this one. It is reachable only from this computer; choose your own before anything
  else changes that.
