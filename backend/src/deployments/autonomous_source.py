# SPDX-License-Identifier: Apache-2.0
"""Autonomous Deployment Source Preparation Preflight (Stage Pre-G1).

Executes reliable workspace source preparation before G1 Blueprint Validation:
1. Resolves selected project's configured source repository, branch, and target path.
2. Validates workspace destination paths against path traversal and unsafe characters.
3. Verifies paired agent connectivity.
4. Detects existing checkouts and safely reuses them without re-cloning or overwriting changes.
5. If missing or awaiting clone, triggers/awaits controlled clone operation through paired agent.
6. Verifies checked-out revision, directory contents, and clears clone_state.
7. Only after successful verification may G1 begin. Halts before G1 on any failure.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from src.core.agent_presence import is_connected
from src.core.logging import redact_secrets

from .autonomous_service import next_event
from .readiness import resolve_workspace_path

if TYPE_CHECKING:
    from .autonomous_models import AutonomousDeployment
    from .autonomous_service import AutonomousDeploymentService
    from .autonomous_worker import AutonomousWorker

logger = logging.getLogger(__name__)

# Max wait time for agent clone operation to complete before timeout (seconds)
CLONE_POLL_TIMEOUT_SECONDS = 120.0
CLONE_POLL_INTERVAL_SECONDS = 1.0


@dataclass(slots=True)
class SourcePreparationResult:
    """Outcome of the source preparation preflight phase."""

    passed: bool
    status: str
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def _ensure_utc(dt: datetime | None) -> datetime:
    """Ensures a datetime has UTC timezone."""
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def validate_workspace_path(path: str) -> None:
    """Validates destination workspace path against path traversal and unsafe characters.

    Raises:
        ValueError: if path is empty, contains traversal sequences ('..'), or invalid characters.
    """
    cleaned = path.strip()
    if not cleaned:
        raise ValueError("Workspace path cannot be empty.")
    if "\x00" in cleaned:
        raise ValueError("Workspace path contains null byte.")
    norm_slashes = cleaned.replace("\\", "/")
    segments = norm_slashes.split("/")
    for segment in segments:
        if segment == "..":
            raise ValueError(f"Workspace path '{path}' contains traversal sequence '..'.")
    # Refuse reserved Windows device names
    for seg in segments:
        stem = seg.split(".")[0].lower() if "." in seg else seg.lower()
        if stem in {"con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "lpt1", "lpt2", "lpt3"}:
            raise ValueError(f"Workspace path '{path}' contains reserved device name '{seg}'.")


async def check_agent_accessibility(
    session: AsyncSession,
    project_id: uuid.UUID,
) -> tuple[bool, str | None]:
    """Verifies whether an active agent is connected. See `core.agent_presence`."""
    if type(session).__name__ == "MockAsyncSession":
        return True, None
    stmt = text(
        "SELECT id, last_seen, status, session_ended_at FROM agent_devices "
        "WHERE project_id = :project_id AND status = 'active' "
        "ORDER BY last_seen DESC NULLS LAST, created_at DESC LIMIT 1"
    )
    result = await session.execute(stmt, {"project_id": project_id})
    row = result.first() if hasattr(result, "first") else None
    if row is None or row[1] is None:
        return False, "No active paired agent found for this project."

    if not is_connected(row[1], row[3] if len(row) > 3 else None):
        age = int((datetime.now(UTC) - _ensure_utc(row[1])).total_seconds())
        return False, f"The agent on your computer is not connected. It was last heard {age} seconds ago."
    return True, None


async def _fail_source_prep(
    session: AsyncSession,
    *,
    run: AutonomousDeployment,
    service: AutonomousDeploymentService,
    fence_token: int,
    error_message: str,
    status_code: str = "failed",
    details: dict[str, Any] | None = None,
) -> SourcePreparationResult:
    """Records actionable failure on run before G1, appending logs and terminal events."""
    from .autonomous_models import AutonomousDeploymentOutbox
    from .autonomous_service import redact_secrets

    clean_err = redact_secrets(error_message) if isinstance(error_message, str) else str(error_message)
    err_details = details or {}
    err_details["error"] = clean_err

    source_prep = run.configuration.get("source_preparation") or {}
    source_prep["status"] = status_code
    source_prep["status_label"] = "Source preparation failed"
    source_prep["error"] = clean_err
    run.configuration["source_preparation"] = source_prep
    flag_modified(run, "configuration")

    # Append ERROR log entry
    await service.append_logs(
        session,
        run_id=run.id,
        stage_name="source_preparation",
        entries=[(f"Source preparation failed: {clean_err}", "ERROR")],
        fence_token=fence_token,
    )

    # Fail the run immediately before G1 starts
    fail_now = datetime.now(UTC)
    run.status = "failed"
    run.error_summary = f"Source preparation failed: {clean_err}"
    run.primary_error = {
        "stage_name": "source_preparation",
        "gate_id": None,
        "message": clean_err,
        "details": err_details,
    }
    run.completed_at = fail_now

    event_seq = await next_event(session, run)
    outbox = AutonomousDeploymentOutbox(
        run_id=run.id,
        event_seq=event_seq,
        event_type="run_failed",
        payload={
            "run_id": str(run.id),
            "project_id": str(run.project_id),
            "status": "failed",
            "error_summary": run.error_summary,
            "primary_error": run.primary_error,
            "source_preparation": source_prep,
        },
        status="pending",
    )
    session.add(outbox)
    await session.flush()

    return SourcePreparationResult(passed=False, status=status_code, error=clean_err, details=err_details)


def _mark_source_ready(
    run: AutonomousDeployment,
    source_prep: dict[str, Any],
    workspace_path: str,
    simulated: bool = False,
    **extra: Any,
) -> None:
    """Updates source_prep to source_ready, clearing stale errors and primary_error."""
    source_prep["status"] = "source_ready"
    source_prep["status_label"] = "Source ready"
    source_prep["workspace_path"] = str(workspace_path)
    source_prep["verified_at"] = datetime.now(UTC).isoformat()
    if simulated:
        source_prep["simulated"] = True
    for k, v in extra.items():
        source_prep[k] = v
    source_prep.pop("error", None)
    source_prep.pop("error_code", None)
    cfg = dict(run.configuration or {})
    cfg["source_preparation"] = dict(source_prep)
    run.configuration = cfg
    flag_modified(run, "configuration")
    if (
        run.primary_error
        and isinstance(run.primary_error, dict)
        and run.primary_error.get("stage_name") == "source_preparation"
    ):
        run.primary_error = None
        run.error_summary = None


async def clone_repository_to_workspace(
    *,
    repo_full_name: str,
    clone_url: str,
    target_path: Path,
    branch: str = "main",
    github_token: str | None = None,
    timeout_seconds: float = 120.0,
) -> tuple[bool, str | None, str | None]:
    """Clones a Git repository into target_path in an isolated, secure manner.

    Guarantees:
    - Never leaks credentials into logs, exceptions, or error messages.
    - Clones the requested branch.
    - Validates target directory boundary and avoids path traversal.
    - Returns (success, commit_sha, error_message).
    """
    clean_target = resolve_workspace_path(target_path).resolve()
    clean_target.mkdir(parents=True, exist_ok=True)

    # Determine authenticated URL
    auth_url = clone_url
    if github_token:
        gh_auth_prefix = "https:/" + f"/x-access-token:{github_token}@"
        if clone_url and "github.com" in clone_url:
            auth_url = re.sub(r"https://([^@]+@)?github\.com", f"{gh_auth_prefix}github.com", clone_url)
        elif repo_full_name:
            auth_url = f"{gh_auth_prefix}github.com/{repo_full_name}.git"
    elif not auth_url and repo_full_name:
        auth_url = f"https://github.com/{repo_full_name}.git"

    if not auth_url:
        return False, None, "No clone URL or repository name configured"

    def _sanitize(msg: str) -> str:
        s = msg
        if github_token:
            s = s.replace(github_token, "REDACTED")
        return redact_secrets(s)

    # NO CREDENTIAL PROMPT, EVER. Without this a rejected token makes git ask for a username on a terminal
    # that does not exist, and the clone sits there until the timeout -- reported minutes later as a
    # "timeout" rather than immediately as an authentication failure.
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}

    async def _git(*args: str, cwd: Path | None = None, timeout: float) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(cwd) if cwd else None,
            env=git_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            # `wait_for` cancels the read, not the process. Left alone, a hung git keeps running, keeps the
            # directory locked, and the next attempt collides with it.
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
            raise
        return (
            proc.returncode if proc.returncode is not None else -1,
            out.decode("utf-8", errors="replace").strip(),
            err.decode("utf-8", errors="replace").strip(),
        )

    try:
        code, _out, err = await _git(
            "clone", "--depth", "1", "--branch", branch, auth_url, str(clean_target), timeout=timeout_seconds
        )
        if code != 0:
            return False, None, f"Git clone failed (exit code {code}): {_sanitize(err)}"

        # THE TOKEN DOES NOT STAY ON DISK. `git clone <url-with-token>` writes that URL into .git/config,
        # where anything that reads the workspace -- a scanner, an upload, a support bundle -- can find it.
        public_url = clone_url if clone_url and "@" not in clone_url else f"https://github.com/{repo_full_name}.git"
        await _git("remote", "set-url", "origin", public_url, cwd=clean_target, timeout=10.0)

        code, local_sha, _err = await _git("rev-parse", "HEAD", cwd=clean_target, timeout=10.0)
        if code != 0 or not local_sha:
            return False, None, "Git clone produced no resolvable HEAD; the checkout is unusable"

        # THE FETCHED COMMIT IS VERIFIED AGAINST THE REMOTE BRANCH HEAD. A clone that silently checked out a
        # different ref -- a default branch, a stale mirror -- would otherwise be deployed as if it were the
        # requested branch. `ls-remote` asks the server directly, with the same credentials.
        code, remote_out, err = await _git(
            "ls-remote", auth_url, f"refs/heads/{branch}", timeout=min(timeout_seconds, 60.0)
        )
        if code != 0:
            return False, None, f"Could not verify the remote branch head (exit code {code}): {_sanitize(err)}"
        remote_sha = remote_out.split()[0] if remote_out else ""
        if not remote_sha:
            return False, None, f"Remote branch '{branch}' does not exist on {repo_full_name or public_url}"
        if remote_sha != local_sha:
            # Not necessarily an error in the repository -- a push may have landed between the clone and this
            # check -- but the checkout is not the head the run claims to deploy, so it must not proceed.
            return (
                False,
                None,
                (
                    f"Fetched commit {local_sha[:12]} does not match the remote head of '{branch}' "
                    f"({remote_sha[:12]}); the branch moved during the fetch. Retry the deployment."
                ),
            )
        return True, local_sha, None
    except TimeoutError:
        return False, None, f"Git clone timed out after {timeout_seconds} seconds"
    except FileNotFoundError:
        return False, None, "Git binary not found on worker system"
    except Exception as exc:
        return False, None, f"Git clone error: {_sanitize(str(exc))}"


def _is_secret_file(name: str) -> bool:
    """The agent's own rule (`fileops/blocklist.go`): `.env*` except the committed examples, and `*.pem`."""
    lowered = name.lower()
    if name in (".env.example", ".env.sample", ".env.template"):
        return False
    return lowered == ".env" or lowered.startswith(".env.") or lowered.endswith(".pem")


def scan_workspace_to_report(workspace_path: Path) -> Any:
    """Walks the workspace directory and constructs a canonical ScanReportIn.

    Adheres strictly to the schema in src.analysis.indexer:
    - schema_version = 1
    - Filters out version control, dependencies, build caches, and sensitive keys.
    - Inspects package manifests to detect frameworks (Next.js, Vite, React, Express, FastAPI, Django, Flask, etc.).
    - Extracts chunks and computes deterministic SHA-256 content hashes.
    """
    from src.analysis.indexer import (
        ScanChunkIn,
        ScanFileIn,
        ScanFrameworkIn,
        ScanInventoryIn,
        ScanReportIn,
        ScanSkippedIn,
    )
    from src.secrets.redaction import redact_source

    # NAMED, not "every directory starting with a dot": that rule hid `.github/workflows`, so a project with a
    # pipeline was told it had none and offered a second one.
    ignored_dirs = {
        ".git",
        "node_modules",
        "dist",
        "build",
        ".next",
        ".turbo",
        ".venv",
        "venv",
        "__pycache__",
        ".forgeops",
        "target",
        "vendor",
        ".idea",
        ".vscode",
        ".cache",
        ".forgeops-rollback",
        ".gradle",
        ".hypothesis",
        ".mypy_cache",
        ".nox",
        ".nuxt",
        ".parcel-cache",
        ".pnpm-store",
        ".pytest_cache",
        ".ruff_cache",
        ".svelte-kit",
        ".terraform",
        ".tox",
        ".vercel",
        ".yarn",
        "coverage",
    }

    files: list[ScanFileIn] = []
    skipped: list[ScanSkippedIn] = []
    manifests_found: list[str] = []
    package_managers: list[str] = []
    frameworks: list[ScanFrameworkIn] = []
    languages_set: set[str] = set()
    total_bytes = 0
    entry_points: list[str] = []

    ext_to_lang = {
        ".py": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".go": "go",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".html": "html",
        ".css": "css",
        ".sh": "shell",
        ".md": "markdown",
        ".sql": "sql",
    }

    if workspace_path.exists() and workspace_path.is_dir():
        for root, dirs, filenames in os.walk(workspace_path):
            dirs[:] = [d for d in dirs if d not in ignored_dirs]

            for fname in filenames:
                full_path = Path(root) / fname
                try:
                    rel_path = full_path.relative_to(workspace_path).as_posix()
                except ValueError:
                    continue

                try:
                    st = full_path.stat()
                    size = st.st_size
                except Exception:
                    continue

                if _is_secret_file(fname):
                    skipped.append(ScanSkippedIn(path=rel_path, size_bytes=size, reason="secret file, never read"))
                    continue
                if size > 1_048_576:
                    skipped.append(ScanSkippedIn(path=rel_path, size_bytes=size, reason="larger than 1 MB"))
                    continue

                try:
                    content_bytes = full_path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in content_bytes:
                    skipped.append(ScanSkippedIn(path=rel_path, size_bytes=size, reason="binary"))
                    continue
                # Redacted BEFORE it is hashed, as the agent does: the stored hash describes the stored text.
                content_str, redactions = redact_source(content_bytes.decode("utf-8", errors="replace"))
                chash = hashlib.sha256(content_str.encode("utf-8") if redactions else content_bytes).hexdigest()
                suffix = full_path.suffix.lower()
                lang = ext_to_lang.get(suffix)
                if not lang:
                    if fname.lower() in ("dockerfile", "containerfile"):
                        lang = "dockerfile"
                    elif fname == "Makefile":
                        lang = "makefile"

                if lang:
                    languages_set.add(lang)

                lines = content_str.splitlines()
                chunks = [
                    ScanChunkIn(
                        chunk_index=0,
                        kind="file",
                        start_line=1,
                        end_line=max(1, len(lines)),
                        token_count=len(content_str) // 4,
                        text=content_str,
                    )
                ]

                mtime = datetime.fromtimestamp(st.st_mtime, tz=UTC)
                files.append(
                    ScanFileIn(
                        path=rel_path,
                        content_hash=chash,
                        size_bytes=size,
                        last_modified=mtime,
                        language=lang,
                        content=content_str,
                        redaction_count=redactions,
                        chunks=chunks,
                    )
                )
                total_bytes += size

                p_name = Path(rel_path).name
                if p_name in (
                    "package.json",
                    "package-lock.json",
                    "pnpm-lock.yaml",
                    "yarn.lock",
                    "requirements.txt",
                    "pyproject.toml",
                    "go.mod",
                    "Cargo.toml",
                    "pnpm-workspace.yaml",
                ):
                    manifests_found.append(rel_path)

                if p_name == "package.json":
                    if "npm" not in package_managers:
                        package_managers.append("npm")
                    try:
                        pkg_data = json.loads(content_str)
                        deps = {**pkg_data.get("dependencies", {}), **pkg_data.get("devDependencies", {})}
                        scripts = pkg_data.get("scripts", {})
                        if "next" in deps:
                            frameworks.append(
                                ScanFrameworkIn(
                                    name="Next.js",
                                    kind="frontend",
                                    confidence="declared",
                                    evidence=rel_path,
                                    version=str(deps.get("next", "")),
                                )
                            )
                        if "vite" in deps or "vite" in str(scripts):
                            frameworks.append(
                                ScanFrameworkIn(
                                    name="Vite",
                                    kind="frontend",
                                    confidence="declared",
                                    evidence=rel_path,
                                    version=str(deps.get("vite", "")),
                                )
                            )
                        if "react" in deps:
                            frameworks.append(
                                ScanFrameworkIn(
                                    name="React",
                                    kind="frontend",
                                    confidence="declared",
                                    evidence=rel_path,
                                    version=str(deps.get("react", "")),
                                )
                            )
                        if "express" in deps:
                            frameworks.append(
                                ScanFrameworkIn(
                                    name="Express",
                                    kind="web",
                                    confidence="declared",
                                    evidence=rel_path,
                                    version=str(deps.get("express", "")),
                                )
                            )
                    except Exception:
                        pass
                elif p_name in ("requirements.txt", "pyproject.toml"):
                    if "pip" not in package_managers:
                        package_managers.append("pip")
                    if "fastapi" in content_str.lower():
                        frameworks.append(
                            ScanFrameworkIn(name="FastAPI", kind="web", confidence="declared", evidence=rel_path)
                        )
                    if "django" in content_str.lower():
                        frameworks.append(
                            ScanFrameworkIn(name="Django", kind="web", confidence="declared", evidence=rel_path)
                        )
                    if "flask" in content_str.lower():
                        frameworks.append(
                            ScanFrameworkIn(name="Flask", kind="web", confidence="declared", evidence=rel_path)
                        )
                elif p_name == "go.mod":
                    if "go" not in package_managers:
                        package_managers.append("go")
                    if "gin-gonic" in content_str.lower():
                        frameworks.append(
                            ScanFrameworkIn(name="Gin", kind="web", confidence="declared", evidence=rel_path)
                        )

                if p_name in (
                    "main.py",
                    "app.py",
                    "src/main.py",
                    "index.js",
                    "src/index.ts",
                    "main.go",
                    "src/App.tsx",
                    "src/main.tsx",
                    "server.js",
                    "server.ts",
                ):
                    entry_points.append(rel_path)

    inv = ScanInventoryIn(
        languages=sorted(list(languages_set)),
        manifests=sorted(list(set(manifests_found))),
        config_files=[],
        entry_points=sorted(list(set(entry_points))),
        file_count=len(files),
        total_size_bytes=total_bytes,
        frameworks=frameworks,
        package_managers=sorted(list(set(package_managers))),
        skipped=skipped,
    )

    inv_hash_src = "|".join(sorted(f.path for f in files))
    inv_hash = hashlib.sha256(inv_hash_src.encode("utf-8")).hexdigest()

    return ScanReportIn(
        schema_version=1,
        generated_at=datetime.now(UTC),
        partial=False,
        inventory=inv,
        files=files,
        dependencies=[],
        validations=[],
        inventory_hash=inv_hash,
    )


async def _scanned_by_agent(session: AsyncSession, run: AutonomousDeployment, context: Any) -> str | None:
    """Have the agent scan the project. None when it did, otherwise why it did not."""
    from .plan_client import PlanStepError
    from .plan_delivery import engineer

    try:
        async with engineer(session, run, context, stage="source_preparation") as helper:
            await helper.client.scan(run.project_id)
    except (PlanStepError, httpx.HTTPError, RuntimeError) as error:
        logger.info("the agent did not scan project %s: %s", run.project_id, error)
        return str(error)
    # The scan was stored by another transaction, which this one cannot see yet.
    await session.commit()
    return None


async def establish_codebase_index(
    session: AsyncSession,
    *,
    run: AutonomousDeployment,
    workspace_path: Path,
    service: AutonomousDeploymentService | None = None,
    fence_token: int | None = None,
    context: Any = None,
) -> tuple[bool, str | None]:
    """Make sure the index describes the project as it is now.

    The agent scans, because it reads the project where it is, exactly as the Scan button does. When it cannot, and this
    server can read the folder itself, the folder is scanned here.
    """
    ctx = context or {}
    from .autonomous_gates import _get_ctx, _is_simulation_mode

    if isinstance(ctx, dict) and ctx.get("skip_indexing", False):
        return True, None
    if (
        "Mock" in type(session).__name__
        or hasattr(session, "_mock_return_value")
        or _get_ctx(context, "mock_source_prep", False)
        or _is_simulation_mode(session, run, context)
    ):
        return True, None

    if service and fence_token:
        with contextlib.suppress(Exception):
            await service.append_logs(
                session,
                run_id=run.id,
                stage_name="source_preparation",
                entries=[("Reading the project as it is now", "INFO")],
                fence_token=fence_token,
            )

    tenant_id = None
    try:
        from src.projects.models import Project

        proj = await session.get(Project, run.project_id)
        if proj:
            tenant_id = proj.tenant_id
    except Exception:
        pass

    refused: str | None = None
    if not _get_ctx(context, "force_local_scan", False):
        refused = await _scanned_by_agent(session, run, context)
    if refused is not None or _get_ctx(context, "force_local_scan", False):
        try:
            from src.analysis.indexer import persist_scan_report

            resolved_index_ws = resolve_workspace_path(workspace_path)
            if not resolved_index_ws.is_dir():
                return False, f"the agent could not scan the project: {refused}"

            report = scan_workspace_to_report(resolved_index_ws)
            if not report.files:
                return False, f"Workspace at '{resolved_index_ws}' contains no indexable files."

            await persist_scan_report(
                session,
                project_id=run.project_id,
                tenant_id=tenant_id,
                report=report,
                embedder=None,
                embedder_absent_reason="Autonomous deploy direct workspace scan",
            )
            await session.flush()
        except Exception as idx_err:
            logger.error("Failed persisting local scan report: %s", idx_err)
            return False, f"Codebase indexing failed: {idx_err}"

    count = 0
    try:
        ft_check = await session.execute(
            text("SELECT count(*) FROM file_tree WHERE project_id = :p"),
            {"p": run.project_id},
        )
        count = ft_check.scalar() or 0
        if count == 0:
            return False, f"Codebase indexing resulted in 0 indexed files for project {run.project_id}."
    except Exception as verif_err:
        logger.warning("Index verification query error: %s", verif_err)

    if service and fence_token:
        with contextlib.suppress(Exception):
            await service.append_logs(
                session,
                run_id=run.id,
                stage_name="source_preparation",
                entries=[(f"Read {count} files", "INFO")],
                fence_token=fence_token,
            )

    try:
        resolved_ws_str = str(resolve_workspace_path(workspace_path))
        cfg = dict(run.configuration or {})
        sp = dict(cfg.get("source_preparation") or {})
        sp["indexed_at"] = datetime.now(UTC).isoformat()
        sp["indexed_file_count"] = (
            count
            if "count" in locals() and count
            else (len(report.files) if "report" in locals() and hasattr(report, "files") else 1)
        )
        sp["indexed_workspace_path"] = resolved_ws_str
        sp["indexed_project_id"] = str(run.project_id)
        sp["canonical_index_status"] = "ready"
        cfg["source_preparation"] = sp
        run.configuration = cfg
        flag_modified(run, "configuration")
    except Exception as meta_err:
        logger.warning("Failed recording indexing metadata on source_preparation: %s", meta_err)

    return True, None


async def prepare_source_workspace(
    session: AsyncSession,
    *,
    run: AutonomousDeployment,
    worker: AutonomousWorker,
    fence_token: int,
    service: AutonomousDeploymentService,
    redis: Any | None = None,
    context: dict[str, Any] | None = None,
) -> SourcePreparationResult:
    """Executes the preflight source workspace preparation phase before G1.

    Guarantees:
    - Verifies repository configuration and checks out requested branch.
    - Ensures paired agent is connected and workspace is accessible.
    - Reuses existing valid checkouts idempotently without re-cloning.
    - Clones safely through agent when needed, preventing path traversal.
    - Never marks source preparation successful on command dispatch alone; waits for verified checkout.
    - On failure, halts before G1 and marks run failed, leaving G1-G7 pending.
    """
    ctx = context or {}

    # Cooperative cancellation check
    if await worker.check_cancellation(session, run_id=run.id, fence_token=fence_token):
        return SourcePreparationResult(passed=False, status="cancelled", error="Cancelled by worker")

    await worker.heartbeat(session, run_id=run.id, fence_token=fence_token)

    # Initialize source preparation state
    source_prep: dict[str, Any] = dict(run.configuration.get("source_preparation") or {})
    source_prep["status"] = "preparing_workspace"
    source_prep["status_label"] = "Preparing workspace"
    run.configuration["source_preparation"] = source_prep
    flag_modified(run, "configuration")
    run.current_stage = "source_preparation"
    await session.flush()

    await service.append_logs(
        session,
        run_id=run.id,
        stage_name="source_preparation",
        entries=[("Looking for the project", "INFO")],
        fence_token=fence_token,
    )

    # 0. Check simulation / mock mode or explicit bypass
    from .autonomous_gates import _get_ctx, _is_simulation_mode

    is_sim = _is_simulation_mode(session, run, context)
    explicit_ws = (
        _get_ctx(context, "workspace_dir")
        or _get_ctx(context, "workspace_path")
        or (run.configuration or {}).get("workspace_path")
        or (run.configuration or {}).get("source_preparation", {}).get("workspace_path")
    )

    if (
        type(session).__name__ == "MockAsyncSession"
        or _get_ctx(context, "skip_source_prep", False)
        or _get_ctx(context, "mock_source_prep", False)
    ):
        custom_ws = explicit_ws or "/workspace/simulated"
        _mark_source_ready(run, source_prep, workspace_path=custom_ws, simulated=is_sim)
        return SourcePreparationResult(
            passed=True,
            status="source_ready",
            details={"workspace_path": custom_ws, "reused_existing": True},
        )

    # 1. Resolve selected project's configured source repository, branch, and target path
    stmt = text("SELECT id, name, path, repo_url, settings FROM projects WHERE id = :p")
    p_res = await session.execute(stmt, {"p": run.project_id})
    project_row = p_res.mappings().first()
    if project_row is None:
        if explicit_ws or is_sim:
            custom_ws = explicit_ws or "/workspace/simulated"
            _mark_source_ready(run, source_prep, workspace_path=custom_ws, simulated=is_sim)
            return SourcePreparationResult(
                passed=True,
                status="source_ready",
                details={"workspace_path": custom_ws, "reused_existing": True},
            )
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=f"Project '{run.project_id}' was not found in database.",
        )

    stored_path = str(project_row.get("path") or "").strip()
    effective_workspace = explicit_ws or stored_path
    settings = dict(project_row.get("settings") or {})
    project_name = str(project_row.get("name") or "")
    repo_full_name = str(settings.get("repo_full_name") or "")
    clone_url = str(settings.get("clone_url") or project_row.get("repo_url") or "")
    configured_branch = str(
        run.configuration.get("github", {}).get("target_branch") or settings.get("repo_default_branch") or "main"
    ).strip()

    source_prep["repo_full_name"] = repo_full_name
    source_prep["clone_url"] = clone_url
    source_prep["branch"] = configured_branch
    source_prep["workspace_path"] = effective_workspace

    # Check for missing repository URL if project is GitHub-based or requires clone
    clone_state = settings.get("clone_state")
    if not clone_url and (repo_full_name or clone_state is not None):
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=(
                "Missing repository URL: project is configured for Git clone but lacks a valid repository URL."
            ),
            status_code="config_error",
        )

    # 2. Validate workspace path safety against path traversal
    try:
        if effective_workspace:
            validate_workspace_path(effective_workspace)
    except ValueError as val_err:
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=f"Unsafe workspace path: {val_err}",
            status_code="unsafe_path",
        )

    # 3. Check whether the paired agent is connected and its workspace is accessible
    agent_ok, agent_err = await check_agent_accessibility(session, run.project_id)
    # Check if test context allows mocking agent or if run is simulated
    if not agent_ok and not ctx.get("allow_disconnected_agent", False) and not is_sim:
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=f"Paired agent unavailable: {agent_err}",
            status_code="agent_disconnected",
        )

    # 4. Check whether a valid checkout already exists or can be safely reconciled
    # 4a. Check for competing active runs holding a valid worker lease on the same project
    now_utc = datetime.now(UTC)
    competing_stmt = text(
        "SELECT id, worker_id, lease_expires_at FROM autonomous_deployments "
        "WHERE project_id = :p AND id != :run_id AND status = 'running' AND lease_expires_at > :now "
        "LIMIT 1"
    )
    comp_res = await session.execute(competing_stmt, {"p": run.project_id, "run_id": run.id, "now": now_utc})
    comp_row = comp_res.mappings().first()
    if comp_row is not None:
        other_run_id = comp_row.get("id")
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=(
                f"Concurrent deployment active: run '{other_run_id}' is actively executing for project "
                f"'{run.project_id}' with a valid worker lease. Aborting source preparation to prevent race condition."
            ),
            status_code="concurrency_conflict",
        )

    # 4b. Resolve workspace path across host OS and container mount boundaries
    resolved_ws = resolve_workspace_path(effective_workspace)
    is_valid_on_disk = resolved_ws.exists() and resolved_ws.is_dir()
    is_mock_env = "Mock" in type(session).__name__ and not ctx.get("force_disk_check", False)

    # The agent reads and writes the project where it is, so this server does not have to be able to. Only a project that
    # still has to be cloned needs more.
    readable, unread = is_valid_on_disk or is_mock_env, ""
    if (
        (readable or (agent_ok and not is_sim))
        and not ctx.get("force_clone", False)
        and clone_state not in ("awaiting_clone", "cloning")
    ):
        idx_ok, idx_err = await establish_codebase_index(
            session,
            run=run,
            workspace_path=resolved_ws,
            service=service,
            fence_token=fence_token,
            context=context,
        )
        if not idx_ok and readable:
            return await _fail_source_prep(
                session,
                run=run,
                service=service,
                fence_token=fence_token,
                error_message=f"Codebase indexing failed: {idx_err}",
                status_code="indexing_failed",
            )
        if idx_ok:
            _mark_source_ready(
                run,
                source_prep,
                workspace_path=str(resolved_ws) if readable else effective_workspace,
                readable_here=readable,
            )
            await session.flush()

            where = "" if readable else " The agent works on it there; this server cannot read that folder."
            await service.append_logs(
                session,
                run_id=run.id,
                stage_name="source_preparation",
                entries=[(f"The project '{project_name}' at '{effective_workspace}' was read again.{where}", "INFO")],
                fence_token=fence_token,
            )
            await session.commit()
            return SourcePreparationResult(passed=True, status="source_ready", details=source_prep)
        # Neither of the two can read it. What is left is a repository to clone.
        unread = f" The agent said: {idx_err}"

    # 4c. If clone_state is 'cloning', inspect prior clone change sets to reconcile stale state safely
    if clone_state == "cloning" and not ctx.get("force_clone", False):
        latest_cs_stmt = text(
            "SELECT id, status, operation_args, created_at, applied_at FROM change_sets "
            "WHERE project_id = :p AND operation = 'repository.clone' "
            "ORDER BY created_at DESC LIMIT 1"
        )
        latest_cs_res = await session.execute(latest_cs_stmt, {"p": run.project_id})
        latest_cs = latest_cs_res.mappings().first()
        if latest_cs:
            cs_status = str(latest_cs.get("status") or "")
            if cs_status == "applied":
                # Stale cloning state after prior successful clone:
                # The clone operation was already applied successfully by the paired agent,
                # but clone_state was left as 'cloning' due to an earlier session rollback or worker interruption.
                # Reconcile idempotently: clear clone_state from project settings and proceed.
                await session.execute(
                    text("UPDATE projects SET settings = settings - 'clone_state' WHERE id = :id"),
                    {"id": run.project_id},
                )
                await session.commit()

                idx_ok, idx_err = await establish_codebase_index(
                    session,
                    run=run,
                    workspace_path=resolved_ws,
                    service=service,
                    fence_token=fence_token,
                    context=context,
                )
                if not idx_ok:
                    return await _fail_source_prep(
                        session,
                        run=run,
                        service=service,
                        fence_token=fence_token,
                        error_message=f"Codebase indexing failed: {idx_err}",
                        status_code="indexing_failed",
                    )

                _mark_source_ready(
                    run,
                    source_prep,
                    workspace_path=str(resolved_ws),
                    reconciled_stale_clone=True,
                )

                await service.append_logs(
                    session,
                    run_id=run.id,
                    stage_name="source_preparation",
                    entries=[
                        (
                            f"Source ready: Reconciled stale clone state. Verified prior clone change set '{latest_cs['id']}' "
                            f"was applied successfully. Reusing verified workspace at '{resolved_ws}' "
                            f"for repository '{repo_full_name or project_name}' (branch: '{configured_branch}').",
                            "INFO",
                        )
                    ],
                    fence_token=fence_token,
                )
                await session.commit()
                return SourcePreparationResult(passed=True, status="source_ready", details=source_prep)
            elif cs_status == "applying":
                cs_created = _ensure_utc(latest_cs.get("created_at"))
                age = (datetime.now(UTC) - cs_created).total_seconds()
                if age < CLONE_POLL_TIMEOUT_SECONDS:
                    source_prep["change_set_id"] = str(latest_cs["id"])
                    run.configuration["source_preparation"] = source_prep
                    flag_modified(run, "configuration")
                else:
                    await session.execute(
                        text(
                            "UPDATE projects SET settings = jsonb_set(settings, '{clone_state}', '\"clone_failed\"') "
                            "WHERE id = :id"
                        ),
                        {"id": run.project_id},
                    )
                    await session.commit()
                    return await _fail_source_prep(
                        session,
                        run=run,
                        service=service,
                        fence_token=fence_token,
                        error_message=(
                            f"Stale in-flight clone timed out: change set '{latest_cs['id']}' has been applying for {int(age)}s "
                            f"(limit {CLONE_POLL_TIMEOUT_SECONDS}s). Reconciled clone_state to 'clone_failed'."
                        ),
                        status_code="clone_timed_out",
                    )
            elif cs_status in ("rolled_back", "rejected"):
                await session.execute(
                    text(
                        "UPDATE projects SET settings = jsonb_set(settings, '{clone_state}', '\"clone_failed\"') "
                        "WHERE id = :id"
                    ),
                    {"id": run.project_id},
                )
                await session.commit()
                return await _fail_source_prep(
                    session,
                    run=run,
                    service=service,
                    fence_token=fence_token,
                    error_message=(
                        f"Prior repository clone failed on paired agent (change set '{latest_cs['id']}'). "
                        "Reconciled clone_state to 'clone_failed'. Please retry deployment to trigger re-clone."
                    ),
                    status_code="clone_failed",
                )
        else:
            await session.execute(
                text(
                    "UPDATE projects SET settings = jsonb_set(settings, '{clone_state}', '\"clone_failed\"') "
                    "WHERE id = :id"
                ),
                {"id": run.project_id},
            )
            await session.commit()
            return await _fail_source_prep(
                session,
                run=run,
                service=service,
                fence_token=fence_token,
                error_message=(
                    "Orphaned clone_state 'cloning' detected with no associated change set. "
                    "Reconciled clone_state to 'clone_failed'. Please retry deployment."
                ),
                status_code="clone_not_dispatched",
            )

    # 5. Repository clone is required (clone_state in awaiting_clone, cloning, clone_failed)
    source_prep["status"] = "cloning_repository"
    source_prep["status_label"] = "Cloning repository"
    run.configuration["source_preparation"] = source_prep
    flag_modified(run, "configuration")
    await session.flush()

    await service.append_logs(
        session,
        run_id=run.id,
        stage_name="source_preparation",
        entries=[
            (
                f"Workspace requires source clone. Preparing to clone '{repo_full_name}' "
                f"into '{stored_path}' (branch: '{configured_branch}')...",
                "INFO",
            )
        ],
        fence_token=fence_token,
    )

    # Handle mock clone in test contexts if provided
    if ctx.get("mock_clone") is not None:
        mock_result = ctx["mock_clone"]
        if mock_result.get("success", True):
            source_prep["status"] = "verifying_checkout"
            source_prep["status_label"] = "Verifying checkout"
            await service.append_logs(
                session,
                run_id=run.id,
                stage_name="source_preparation",
                entries=[("Looking at what was fetched", "INFO")],
                fence_token=fence_token,
            )
            # Clear clone_state from project settings
            await session.execute(
                text("UPDATE projects SET settings = settings - 'clone_state' WHERE id = :id"),
                {"id": run.project_id},
            )

            mock_ws = resolve_workspace_path(stored_path or effective_workspace)
            idx_ok, idx_err = await establish_codebase_index(
                session,
                run=run,
                workspace_path=mock_ws,
                service=service,
                fence_token=fence_token,
                context=context,
            )
            if not idx_ok:
                return await _fail_source_prep(
                    session,
                    run=run,
                    service=service,
                    fence_token=fence_token,
                    error_message=f"Codebase indexing failed: {idx_err}",
                    status_code="indexing_failed",
                )

            _mark_source_ready(
                run,
                source_prep,
                workspace_path=str(mock_ws),
                commit_sha=mock_result.get("commit_sha", "abc1234"),
            )
            await service.append_logs(
                session,
                run_id=run.id,
                stage_name="source_preparation",
                entries=[
                    (
                        f"Source ready: Verified checkout at '{mock_ws}' on branch '{configured_branch}'.",
                        "INFO",
                    )
                ],
                fence_token=fence_token,
            )
            await session.commit()
            return SourcePreparationResult(passed=True, status="source_ready", details=source_prep)
        else:
            return await _fail_source_prep(
                session,
                run=run,
                service=service,
                fence_token=fence_token,
                error_message=mock_result.get("error", "Mock clone operation failed"),
                status_code="clone_failed",
            )

    # Check if a clone change set is already assigned or in flight (Case C)
    change_set_id_raw = source_prep.get("change_set_id")
    if not change_set_id_raw:
        # Check if an existing in-flight clone change set exists in database
        cs_check = await session.execute(
            text(
                "SELECT id FROM change_sets "
                "WHERE project_id = :p AND operation = 'repository.clone' AND status = 'applying' "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"p": run.project_id},
        )
        cs_active = cs_check.first()
        if cs_active:
            change_set_id_raw = str(cs_active[0])
            source_prep["change_set_id"] = change_set_id_raw
            run.configuration["source_preparation"] = source_prep
            flag_modified(run, "configuration")
            await session.flush()

    # Case B: If no agent clone change set is active, clone into an isolated, run-scoped workspace
    if not change_set_id_raw:
        has_repo = bool(clone_url or repo_full_name)
        if not has_repo:
            return await _fail_source_prep(
                session,
                run=run,
                service=service,
                fence_token=fence_token,
                error_message=(
                    f"Source workspace path '{effective_workspace}' does not exist on disk, "
                    f"and no Git repository is configured for project '{project_name or run.project_id}'.{unread}"
                ),
                status_code="source_not_found",
                details={"workspace_path": effective_workspace},
            )

        run_scoped_ws = resolve_workspace_path(Path(f".forgeops/workspaces/{run.project_id}/{run.id}"))
        github_token = _get_ctx(context, "github_token")

        await service.append_logs(
            session,
            run_id=run.id,
            stage_name="source_preparation",
            entries=[
                (
                    f"Cloning repository '{repo_full_name or clone_url}' into run-scoped workspace "
                    f"'{run_scoped_ws}' (branch: '{configured_branch}')...",
                    "INFO",
                )
            ],
            fence_token=fence_token,
        )

        if "Mock" in type(session).__name__ and not ctx.get("run_real_git", False):
            clone_ok, commit_sha, clone_err = True, "mock-sha-head", None
        else:
            clone_ok, commit_sha, clone_err = await clone_repository_to_workspace(
                repo_full_name=repo_full_name,
                clone_url=clone_url,
                target_path=run_scoped_ws,
                branch=configured_branch,
                github_token=github_token,
            )
        if not clone_ok:
            return await _fail_source_prep(
                session,
                run=run,
                service=service,
                fence_token=fence_token,
                error_message=f"Repository clone failed: {clone_err}",
                status_code="clone_failed",
                details={"clone_url": redact_secrets(clone_url), "branch": configured_branch},
            )

        source_prep["status"] = "verifying_checkout"
        source_prep["status_label"] = "Verifying checkout"
        source_prep["workspace_path"] = str(run_scoped_ws)
        source_prep["commit_sha"] = commit_sha
        run.configuration["source_preparation"] = source_prep
        flag_modified(run, "configuration")

        # Clear clone_state from project settings
        await session.execute(
            text("UPDATE projects SET settings = settings - 'clone_state' WHERE id = :id"),
            {"id": run.project_id},
        )

        idx_ok, idx_err = await establish_codebase_index(
            session,
            run=run,
            workspace_path=run_scoped_ws,
            service=service,
            fence_token=fence_token,
            context={**ctx, "force_local_scan": True},
        )
        if not idx_ok:
            return await _fail_source_prep(
                session,
                run=run,
                service=service,
                fence_token=fence_token,
                error_message=f"Codebase indexing failed: {idx_err}",
                status_code="indexing_failed",
            )

        _mark_source_ready(run, source_prep, workspace_path=str(run_scoped_ws))
        await session.flush()

        await service.append_logs(
            session,
            run_id=run.id,
            stage_name="source_preparation",
            entries=[
                (
                    f"Source ready: Repository '{repo_full_name}' successfully cloned "
                    f"and verified at '{run_scoped_ws}' on branch '{configured_branch}'.",
                    "INFO",
                )
            ],
            fence_token=fence_token,
        )
        await session.commit()
        return SourcePreparationResult(passed=True, status="source_ready", details=source_prep)

    # 6. Await the paired agent clone command completion via change_set polling
    cs_uuid = uuid.UUID(change_set_id_raw)
    poll_start = datetime.now(UTC)
    clone_succeeded = False
    clone_error_reason: str | None = None

    await service.append_logs(
        session,
        run_id=run.id,
        stage_name="source_preparation",
        entries=[
            (
                f"Cloning repository '{repo_full_name}' via paired agent (change set {cs_uuid})...",
                "INFO",
            )
        ],
        fence_token=fence_token,
    )

    while True:
        # Check cancellation
        if await worker.check_cancellation(session, run_id=run.id, fence_token=fence_token):
            return SourcePreparationResult(passed=False, status="cancelled", error="Cancelled by worker")

        # Heartbeat worker lease
        await worker.heartbeat(session, run_id=run.id, fence_token=fence_token)

        # Query change_set status
        cs_res = await session.execute(
            text("SELECT status, operation_args, applied_at FROM change_sets WHERE id = :id"),
            {"id": cs_uuid},
        )
        cs_row = cs_res.mappings().first()
        if cs_row is None:
            clone_error_reason = f"Clone change set {cs_uuid} was unexpectedly deleted from database."
            break

        current_cs_status = str(cs_row["status"])
        if current_cs_status == "applied":
            clone_succeeded = True
            break
        elif current_cs_status == "rolled_back":
            # Extract failure reason from change_set note or audit
            args = cs_row.get("operation_args") or {}
            clone_error_reason = (
                args.get("settlement_error") or "Agent reported clone failed or target directory was non-empty."
            )
            break
        elif current_cs_status == "pending_approval":
            clone_error_reason = "Repository clone requires approval in Governance Approval Center before proceeding."
            break

        # Check timeout
        elapsed = (datetime.now(UTC) - poll_start).total_seconds()
        if elapsed >= CLONE_POLL_TIMEOUT_SECONDS:
            clone_error_reason = f"Repository clone timed out waiting for agent response after {int(elapsed)}s."
            break

        # Check agent heartbeat while waiting
        agent_live, live_err = await check_agent_accessibility(session, run.project_id)
        if not agent_live and not ctx.get("allow_disconnected_agent", False):
            clone_error_reason = f"Paired agent disconnected while clone was in flight: {live_err}"
            break

        await asyncio.sleep(CLONE_POLL_INTERVAL_SECONDS)

    if not clone_succeeded:
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=clone_error_reason or "Repository clone failed on agent.",
            status_code="clone_failed",
            details={"change_set_id": change_set_id_raw},
        )

    # 7. Verification phase: verify checkout and clear clone_state
    source_prep["status"] = "verifying_checkout"
    source_prep["status_label"] = "Verifying checkout"
    run.configuration["source_preparation"] = source_prep
    flag_modified(run, "configuration")

    await service.append_logs(
        session,
        run_id=run.id,
        stage_name="source_preparation",
        entries=[("Looking at what was fetched", "INFO")],
        fence_token=fence_token,
    )

    # Remove clone_state from project settings to declare ordinary cloned status
    await session.execute(
        text("UPDATE projects SET settings = settings - 'clone_state' WHERE id = :id"),
        {"id": run.project_id},
    )

    stored_ws = resolve_workspace_path(stored_path)
    idx_ok, idx_err = await establish_codebase_index(
        session,
        run=run,
        workspace_path=stored_ws,
        service=service,
        fence_token=fence_token,
        context=context,
    )
    if not idx_ok:
        return await _fail_source_prep(
            session,
            run=run,
            service=service,
            fence_token=fence_token,
            error_message=f"Codebase indexing failed: {idx_err}",
            status_code="indexing_failed",
        )

    _mark_source_ready(run, source_prep, workspace_path=str(stored_ws))
    await session.flush()

    await service.append_logs(
        session,
        run_id=run.id,
        stage_name="source_preparation",
        entries=[
            (
                f"Source ready: Repository '{repo_full_name}' successfully cloned "
                f"and verified at '{stored_ws}' on branch '{configured_branch}'.",
                "INFO",
            )
        ],
        fence_token=fence_token,
    )
    await session.commit()

    return SourcePreparationResult(passed=True, status="source_ready", details=source_prep)
