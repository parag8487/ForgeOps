# SPDX-License-Identifier: Apache-2.0
# ForgeOps backend multi-stage Dockerfile (design.md §7.7, §13.3).
# Installs ONLY requirements.lock with pip install --require-hashes.
# Runs as non-root. Exposes a `runtime` target.

# ---------- Stage 1: builder ----------
FROM python:3.13-slim AS builder

WORKDIR /app

# Install only the production lock with hash verification.
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# Copy source for the editable install
COPY pyproject.toml ./
COPY src/ ./src/
# `config/` holds model-tiers.yaml and mcp-servers.yaml. It was never copied into
# the image, and nothing noticed: `load_mcp_server_config` returns an EMPTY registry
# for a missing file — correct fail-closed behaviour for a gateway, and completely
# invisible, so every containerised `tools/list` returned nothing by design rather
# than by accident. Task 2.1 wired `load_tier_config` into the lifespan, which turned
# the same missing directory into a startup crash and surfaced it (design §0.5 D1).
COPY config/ ./config/
COPY alembic.ini ./
COPY alembic/ ./alembic/

RUN pip install --default-timeout=120 hatchling editables && pip install --no-build-isolation --no-deps -e .

# ---------- Stage 2: runtime ----------
FROM python:3.13-slim AS runtime

# The commit this image was built from, as an OCI standard label.
#
# WHY IT EXISTS. `start-forgeops.ps1` used to skip the image build whenever any forgeops image was
# present, so a developer who pulled new commits got yesterday's backend — and the script then ran
# `alembic upgrade head` from inside that stale image and reported "the schema is at head" while the
# database sat two revisions behind the migrations on disk. This label is what lets the script tell a
# CURRENT image from a merely PRESENT one.
#
# Declared AFTER the `FROM` because build arguments do not cross stage boundaries, and defaulted so a
# hand-run `docker compose build` still succeeds. `unknown` is treated as not-current by the caller,
# which is the fail-safe direction: an unnecessary rebuild rather than a silent stale run.
ARG GIT_COMMIT=unknown
LABEL org.opencontainers.image.revision="${GIT_COMMIT}"

# An automatic deployment of a project that is only at an address (a repository) fetches it here.
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

# Security: run as non-root
RUN groupadd -r forgeops && useradd --no-log-init -r -g forgeops forgeops

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=builder /usr/local/bin/uvicorn /usr/local/bin/uvicorn
COPY --from=builder /usr/local/bin/alembic /usr/local/bin/alembic

# Copy application source
COPY --from=builder /app/src ./src
COPY --from=builder /app/config ./config
COPY --from=builder /app/alembic.ini ./
COPY --from=builder /app/alembic ./alembic
COPY --from=builder /app/pyproject.toml ./

# Where a fetched repository goes. The rest of /app stays read-only for the process.
RUN mkdir .forgeops && chown forgeops:forgeops .forgeops

# Note: requirements-dev.lock is NOT copied into the runtime image.
# Only requirements.lock is installed in the builder stage.

USER forgeops

EXPOSE 8000

CMD ["uvicorn", "src.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
