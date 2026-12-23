# SPDX-License-Identifier: Apache-2.0
"""The readiness of a project at the moments of a run that matter, kept so a run can show what it changed.

The score is the readiness page's own (`capture_authoritative_readiness_checkpoint` asks for it); this module keeps it.
A checkpoint is written once for each run, type and version: a repeated write of the same values is not an error, and one
with other values is refused. The caller's own pending changes are neither flushed nor lost by it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from .autonomous_models import (
    ReadinessCheckpoint,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ReadinessCheckpointConflictError(Exception):
    """Raised when a concurrent insert conflict occurs and payloads differ."""

    def __init__(
        self,
        message: str,
        *,
        existing_checkpoint: ReadinessCheckpoint | None = None,
        run_id: uuid.UUID | None = None,
        checkpoint_type: str | None = None,
        assessment_version: int | None = None,
    ) -> None:
        super().__init__(message)
        self.existing_checkpoint = existing_checkpoint
        self.run_id = run_id
        self.checkpoint_type = checkpoint_type
        self.assessment_version = assessment_version


class ReadinessDirtyCacheConflictError(Exception):
    """Raised when caller session contains dirty/uncommitted modifications to the checkpoint."""

    def __init__(
        self,
        message: str,
        *,
        run_id: uuid.UUID | None = None,
        checkpoint_type: str | None = None,
        assessment_version: int | None = None,
    ) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.checkpoint_type = checkpoint_type
        self.assessment_version = assessment_version


class ReadinessVisibilityError(Exception):
    """Raised when winning checkpoint record is not visible after conflict rollback."""

    pass


# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------


@dataclass
class ReadinessCheckResult:
    """Standardized result of a readiness assessment."""

    checkpoint_type: str
    assessment_version: int
    status: str
    score: int | None
    max_score: int = 100
    score_delta: int | None = None
    selected_strategy: str = ""
    detected_stack: str = "generic"
    snapshot_identity: dict[str, Any] = field(default_factory=dict)
    dimension_scores: dict[str, int] = field(default_factory=dict)
    dimension_explanations: dict[str, str] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    artifacts_detected: list[str] = field(default_factory=list)
    resolved_blockers: list[str] = field(default_factory=list)
    new_blockers: list[str] = field(default_factory=list)
    explanation: str = ""
    assessment_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Driver Diagnostics and Equivalence Helpers
# ---------------------------------------------------------------------------


def is_uq_checkpoint_version_violation(exc: BaseException) -> bool:
    """Detects violations of uq_run_checkpoint_version using structured DB diagnostics.

    Returns True only if the failure was specifically caused by the unique constraint
    uq_run_checkpoint_version on deployment_readiness_checkpoints(run_id, checkpoint_type, assessment_version).
    """
    if not isinstance(exc, IntegrityError):
        return False

    orig = getattr(exc, "orig", None)
    if orig is not None:
        # PostgreSQL psycopg2 / psycopg diag
        diag = getattr(orig, "diag", None)
        if diag is not None:
            constraint_name = getattr(diag, "constraint_name", None)
            if constraint_name == "uq_run_checkpoint_version":
                return True

        # Asyncpg asyncpg.exceptions.UniqueViolationError
        constraint = getattr(orig, "constraint_name", None)
        if constraint == "uq_run_checkpoint_version":
            return True

        # Error code / message inspection on driver orig
        orig_msg = str(orig)
        if "uq_run_checkpoint_version" in orig_msg:
            return True
        if (
            "deployment_readiness_checkpoints.run_id" in orig_msg
            and "checkpoint_type" in orig_msg
            and "assessment_version" in orig_msg
        ):
            return True

    # Fallback to string representation of SQLAlchemy IntegrityError
    err_str = str(exc)
    if "uq_run_checkpoint_version" in err_str:
        return True
    if (
        "deployment_readiness_checkpoints.run_id" in err_str
        and "checkpoint_type" in err_str
        and "assessment_version" in err_str
    ):
        return True
    return False


def is_payload_semantically_equivalent(
    attempted: dict[str, Any],
    existing: dict[str, Any],
) -> bool:
    """Compares two checkpoint payloads for semantic equivalence, ignoring primary key and timestamps."""
    keys_to_compare = [
        "checkpoint_type",
        "assessment_version",
        "status",
        "score",
        "max_score",
        "score_delta",
        "selected_strategy",
        "detected_stack",
        "snapshot_identity",
        "dimension_scores",
        "dimension_explanations",
        "blockers",
        "warnings",
        "artifacts_detected",
        "resolved_blockers",
        "new_blockers",
        "explanation",
        "assessment_error",
    ]

    for key in keys_to_compare:
        att_val = attempted.get(key)
        ext_val = existing.get(key)

        # Normalize None vs missing
        if att_val is None and ext_val is None:
            continue

        # Normalize JSON collections for comparison
        if isinstance(att_val, dict | list) or isinstance(ext_val, dict | list):
            if json.dumps(att_val, sort_keys=True) != json.dumps(ext_val, sort_keys=True):
                return False
        elif att_val != ext_val:
            return False

    return True


# ---------------------------------------------------------------------------
# Readiness Analyzer
# ---------------------------------------------------------------------------


def normalize_checkpoint_type(chk_type: str) -> str:
    """Normalizes checkpoint type aliases to canonical schema values."""
    norm = chk_type.strip().lower()
    if norm in ("initial_readiness", "initial", "r0", "initial_r0"):
        return "initial_r0"
    if norm in ("post_generation_readiness", "post_generation", "r1", "post_generation_r1"):
        return "post_generation_r1"
    if norm in ("recovery_recheck", "recovery", "r_rec", "r_recn"):
        return "recovery_recheck"
    return chk_type


def resolve_workspace_path(workspace_path_val: str | Path | None) -> Path:
    r"""Resolves workspace path across host OS and container mount boundaries.

    If given a Windows path (e.g. C:\Users\... or C:/Users/...) inside a Linux container,
    maps to the mounted /c/Users/... path. If path exists directly, returns it.
    """
    if not workspace_path_val:
        return Path(".")
    p = Path(workspace_path_val)
    if p.exists():
        return p
    s = str(workspace_path_val).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        drive = s[0].lower()
        rest = s[2:].lstrip("/")
        alt = Path(f"/{drive}/{rest}")
        if alt.exists():
            return alt
        alt_root = Path(f"/{rest}")
        if alt_root.exists():
            return alt_root
        if os.name != "nt" and Path(f"/{drive}").is_dir():
            return alt
    return p


# ---------------------------------------------------------------------------
# Atomic Persistence Protocol (Connection-Level Savepoint)
# ---------------------------------------------------------------------------


def _extract_checkpoint_payload(
    run_id: uuid.UUID,
    data: ReadinessCheckResult | ReadinessCheckpoint | dict[str, Any],
) -> dict[str, Any]:
    """Normalizes input checkpoint result or object into insertable dictionary."""
    if isinstance(data, ReadinessCheckResult):
        raw = data.to_dict()
    elif isinstance(data, ReadinessCheckpoint):
        raw = {
            "checkpoint_type": data.checkpoint_type,
            "assessment_version": data.assessment_version,
            "status": data.status,
            "score": data.score,
            "max_score": data.max_score,
            "score_delta": data.score_delta,
            "selected_strategy": data.selected_strategy,
            "detected_stack": data.detected_stack,
            "snapshot_identity": data.snapshot_identity,
            "dimension_scores": data.dimension_scores,
            "dimension_explanations": data.dimension_explanations,
            "blockers": data.blockers,
            "warnings": data.warnings,
            "artifacts_detected": data.artifacts_detected,
            "resolved_blockers": data.resolved_blockers,
            "new_blockers": data.new_blockers,
            "explanation": data.explanation,
            "assessment_error": data.assessment_error,
        }
    elif isinstance(data, dict):
        raw = dict(data)
    else:
        raise TypeError(f"Unsupported checkpoint payload type: {type(data)}")

    raw["run_id"] = run_id
    if "id" not in raw or raw["id"] is None:
        raw["id"] = uuid.uuid4()
    if "assessment_version" not in raw or raw["assessment_version"] is None:
        raw["assessment_version"] = 1
    if "max_score" not in raw or raw["max_score"] is None:
        raw["max_score"] = 100

    raw["checkpoint_type"] = normalize_checkpoint_type(str(raw.get("checkpoint_type", "initial_r0")))

    # Normalize status for database constraint check (CHECK (status IN ('completed', 'failed')))
    raw_status = str(raw.get("status", "completed")).lower()
    if raw_status in ("failed", "assessment_failed") or raw.get("assessment_error"):
        raw["status"] = "failed"
    else:
        raw["status"] = "completed"

    return raw


async def save_readiness_checkpoint(
    session: AsyncSession,
    run_id: uuid.UUID,
    checkpoint: ReadinessCheckResult | ReadinessCheckpoint | dict[str, Any],
) -> ReadinessCheckpoint:
    """Persists readiness checkpoint with connection-level savepoint, atomic idempotency, and cache protection.

    Guarantees:
    1. Preserves caller-owned pending state (session.new, session.dirty, session.deleted)
       by executing savepoint and insert at connection level rather than session.begin_nested().
    2. Protects cached ORM state: raises ReadinessDirtyCacheConflictError if a dirty checkpoint
       with identical (run_id, checkpoint_type, assessment_version) exists in session.dirty.
    3. Detects uq_run_checkpoint_version constraint violations using driver diagnostics.
    4. On conflict: rolls back savepoint, queries winning record, and returns winning record if semantically
       equivalent, or raises ReadinessCheckpointConflictError if payloads differ.
    5. Re-raises unrelated database integrity errors or non-integrity exceptions.
    """
    payload = _extract_checkpoint_payload(run_id, checkpoint)
    chk_type = payload["checkpoint_type"]
    chk_ver = payload["assessment_version"]

    # Step 1: Guard cached ORM state against dirty modifications
    for dirty_obj in session.dirty:
        if isinstance(dirty_obj, ReadinessCheckpoint):
            if (
                dirty_obj.run_id == run_id
                and dirty_obj.checkpoint_type == chk_type
                and dirty_obj.assessment_version == chk_ver
            ):
                raise ReadinessDirtyCacheConflictError(
                    f"Session contains dirty/unflushed modifications to checkpoint "
                    f"for run {run_id}, type {chk_type}, version {chk_ver}.",
                    run_id=run_id,
                    checkpoint_type=chk_type,
                    assessment_version=chk_ver,
                )

    # Step 2: Establish connection-level savepoint to bypass SQLAlchemy's pre-savepoint flush
    conn = await session.connection()
    savepoint = await conn.begin_nested()

    insert_stmt = insert(ReadinessCheckpoint.__table__).values(
        id=payload["id"],
        run_id=payload["run_id"],
        checkpoint_type=payload["checkpoint_type"],
        assessment_version=payload["assessment_version"],
        status=payload["status"],
        score=payload["score"],
        max_score=payload["max_score"],
        score_delta=payload.get("score_delta"),
        selected_strategy=payload["selected_strategy"],
        detected_stack=payload["detected_stack"],
        snapshot_identity=payload["snapshot_identity"],
        dimension_scores=payload["dimension_scores"],
        dimension_explanations=payload["dimension_explanations"],
        blockers=payload["blockers"],
        warnings=payload["warnings"],
        artifacts_detected=payload["artifacts_detected"],
        resolved_blockers=payload["resolved_blockers"],
        new_blockers=payload["new_blockers"],
        explanation=payload["explanation"],
        assessment_error=payload.get("assessment_error"),
    )

    try:
        await conn.execute(insert_stmt)
        await savepoint.commit()
    except IntegrityError as exc:
        # Determine if this integrity error is our targeted uniqueness constraint
        if not is_uq_checkpoint_version_violation(exc):
            # Unrelated integrity error (foreign key, check constraint, etc.)
            with contextlib.suppress(Exception):
                await savepoint.rollback()
            raise exc

        # Roll back the savepoint cleanly, retaining any rollback errors
        try:
            await savepoint.rollback()
        except Exception as rb_exc:
            raise rb_exc from exc

        # Reload the winning record without flushing outer session state
        with session.no_autoflush:
            stmt = select(ReadinessCheckpoint).where(
                ReadinessCheckpoint.run_id == run_id,
                ReadinessCheckpoint.checkpoint_type == chk_type,
                ReadinessCheckpoint.assessment_version == chk_ver,
            )
            result = await session.execute(stmt)
            winning_record = result.scalars().first()

        if winning_record is None:
            raise ReadinessVisibilityError(
                f"Concurrent checkpoint conflict occurred on (run_id={run_id}, "
                f"type={chk_type}, version={chk_ver}), but winning record is not visible."
            ) from exc

        # Compare payloads for semantic equivalence
        winning_dict = {
            "checkpoint_type": winning_record.checkpoint_type,
            "assessment_version": winning_record.assessment_version,
            "status": winning_record.status,
            "score": winning_record.score,
            "max_score": winning_record.max_score,
            "score_delta": winning_record.score_delta,
            "selected_strategy": winning_record.selected_strategy,
            "detected_stack": winning_record.detected_stack,
            "snapshot_identity": winning_record.snapshot_identity,
            "dimension_scores": winning_record.dimension_scores,
            "dimension_explanations": winning_record.dimension_explanations,
            "blockers": winning_record.blockers,
            "warnings": winning_record.warnings,
            "artifacts_detected": winning_record.artifacts_detected,
            "resolved_blockers": winning_record.resolved_blockers,
            "new_blockers": winning_record.new_blockers,
            "explanation": winning_record.explanation,
            "assessment_error": winning_record.assessment_error,
        }

        if is_payload_semantically_equivalent(payload, winning_dict):
            # Idempotent match: return winning record safely
            return winning_record

        raise ReadinessCheckpointConflictError(
            f"Concurrent checkpoint conflict on run {run_id}, type {chk_type}, "
            f"version {chk_ver}: attempted payload differs from stored checkpoint.",
            existing_checkpoint=winning_record,
            run_id=run_id,
            checkpoint_type=chk_type,
            assessment_version=chk_ver,
        ) from exc
    except Exception as exc:
        with contextlib.suppress(Exception):
            await savepoint.rollback()
        raise exc

    # Step 3: Load or populate the ORM object in caller's session without autoflush
    with session.no_autoflush:
        orm_obj = await session.get(ReadinessCheckpoint, payload["id"])
        if orm_obj is None:
            stmt = select(ReadinessCheckpoint).where(ReadinessCheckpoint.id == payload["id"])
            res = await session.execute(stmt)
            orm_obj = res.scalars().first()

    if orm_obj is None:
        raise RuntimeError(f"Inserted checkpoint {payload['id']} could not be loaded into ORM session.")

    return orm_obj


def save_readiness_checkpoint_sync(
    session: Session,
    run_id: uuid.UUID,
    checkpoint: ReadinessCheckResult | ReadinessCheckpoint | dict[str, Any],
) -> ReadinessCheckpoint:
    """Synchronous version of save_readiness_checkpoint for sync Session environments."""
    payload = _extract_checkpoint_payload(run_id, checkpoint)
    chk_type = payload["checkpoint_type"]
    chk_ver = payload["assessment_version"]

    for dirty_obj in session.dirty:
        if isinstance(dirty_obj, ReadinessCheckpoint):
            if (
                dirty_obj.run_id == run_id
                and dirty_obj.checkpoint_type == chk_type
                and dirty_obj.assessment_version == chk_ver
            ):
                raise ReadinessDirtyCacheConflictError(
                    f"Session contains dirty/unflushed modifications to checkpoint "
                    f"for run {run_id}, type {chk_type}, version {chk_ver}.",
                    run_id=run_id,
                    checkpoint_type=chk_type,
                    assessment_version=chk_ver,
                )

    conn = session.connection()
    savepoint = conn.begin_nested()

    insert_stmt = insert(ReadinessCheckpoint.__table__).values(
        id=payload["id"],
        run_id=payload["run_id"],
        checkpoint_type=payload["checkpoint_type"],
        assessment_version=payload["assessment_version"],
        status=payload["status"],
        score=payload["score"],
        max_score=payload["max_score"],
        score_delta=payload.get("score_delta"),
        selected_strategy=payload["selected_strategy"],
        detected_stack=payload["detected_stack"],
        snapshot_identity=payload["snapshot_identity"],
        dimension_scores=payload["dimension_scores"],
        dimension_explanations=payload["dimension_explanations"],
        blockers=payload["blockers"],
        warnings=payload["warnings"],
        artifacts_detected=payload["artifacts_detected"],
        resolved_blockers=payload["resolved_blockers"],
        new_blockers=payload["new_blockers"],
        explanation=payload["explanation"],
        assessment_error=payload.get("assessment_error"),
    )

    try:
        conn.execute(insert_stmt)
        savepoint.commit()
    except IntegrityError as exc:
        if not is_uq_checkpoint_version_violation(exc):
            with contextlib.suppress(Exception):
                savepoint.rollback()
            raise exc

        try:
            savepoint.rollback()
        except Exception as rb_exc:
            raise rb_exc from exc

        with session.no_autoflush:
            stmt = select(ReadinessCheckpoint).where(
                ReadinessCheckpoint.run_id == run_id,
                ReadinessCheckpoint.checkpoint_type == chk_type,
                ReadinessCheckpoint.assessment_version == chk_ver,
            )
            result = session.execute(stmt)
            winning_record = result.scalars().first()

        if winning_record is None:
            raise ReadinessVisibilityError(
                f"Concurrent checkpoint conflict occurred on (run_id={run_id}, "
                f"type={chk_type}, version={chk_ver}), but winning record is not visible."
            ) from exc

        winning_dict = {
            "checkpoint_type": winning_record.checkpoint_type,
            "assessment_version": winning_record.assessment_version,
            "status": winning_record.status,
            "score": winning_record.score,
            "max_score": winning_record.max_score,
            "score_delta": winning_record.score_delta,
            "selected_strategy": winning_record.selected_strategy,
            "detected_stack": winning_record.detected_stack,
            "snapshot_identity": winning_record.snapshot_identity,
            "dimension_scores": winning_record.dimension_scores,
            "dimension_explanations": winning_record.dimension_explanations,
            "blockers": winning_record.blockers,
            "warnings": winning_record.warnings,
            "artifacts_detected": winning_record.artifacts_detected,
            "resolved_blockers": winning_record.resolved_blockers,
            "new_blockers": winning_record.new_blockers,
            "explanation": winning_record.explanation,
            "assessment_error": winning_record.assessment_error,
        }

        if is_payload_semantically_equivalent(payload, winning_dict):
            return winning_record

        raise ReadinessCheckpointConflictError(
            f"Concurrent checkpoint conflict on run {run_id}, type {chk_type}, "
            f"version {chk_ver}: attempted payload differs from stored checkpoint.",
            existing_checkpoint=winning_record,
            run_id=run_id,
            checkpoint_type=chk_type,
            assessment_version=chk_ver,
        ) from exc
    except Exception as exc:
        with contextlib.suppress(Exception):
            savepoint.rollback()
        raise exc

    with session.no_autoflush:
        orm_obj = session.get(ReadinessCheckpoint, payload["id"])
        if orm_obj is None:
            stmt = select(ReadinessCheckpoint).where(ReadinessCheckpoint.id == payload["id"])
            res = session.execute(stmt)
            orm_obj = res.scalars().first()

    if orm_obj is None:
        raise RuntimeError(f"Inserted checkpoint {payload['id']} could not be loaded into ORM session.")

    return orm_obj
