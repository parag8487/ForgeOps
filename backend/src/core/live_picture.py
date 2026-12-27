# SPDX-License-Identifier: Apache-2.0
"""How everything of one organisation stands at this moment, small enough to be looked at every second.

Two parts of the product need it: the pages, which refresh what has changed, and the engineer, who has to know what is
going on without asking a model. Both compare two pictures, so nothing has to remember to announce what it does.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .project_source import CONNECTED_SECONDS

#: One part of a picture: the rows by their id.
Rows = Mapping[str, Mapping[str, Any]]

_OURS: Final = "p.tenant_id IS NOT DISTINCT FROM CAST(:tenant AS uuid)"
_QUERIES: Final[Mapping[str, str]] = {
    "projects": (
        "SELECT p.id::text AS id, p.id::text AS project_id, p.name, p.archived_at IS NOT NULL AS archived, "
        "p.settings ->> 'clone_state' AS clone_state, p.settings ->> 'reading_since' AS reading_since, "
        "p.settings -> 'last_read' ->> 'problem' AS problem, "
        "(SELECT count(*) FROM file_tree f WHERE f.project_id = p.id) AS files, "
        "p.settings -> 'last_read' ->> 'at' AS read_at, "
        "(SELECT count(*) FROM change_sets c WHERE c.project_id = p.id AND c.status = 'pending_approval') AS waiting, "
        "EXISTS (SELECT 1 FROM agent_devices a WHERE a.project_id = p.id AND a.status = 'active' "
        "AND a.last_seen > now() - make_interval(secs => :connected)) AS connected FROM projects p WHERE {ours}"
    ),
    "runs": (
        "SELECT DISTINCT ON (r.project_id) r.id::text AS id, r.project_id::text AS project_id, p.name AS project, r.status, "
        "r.current_stage, r.progress_pct, r.error_summary FROM autonomous_deployments r JOIN projects p ON p.id = r.project_id "
        "WHERE {ours} ORDER BY r.project_id, r.created_at DESC"
    ),
    "deployments": (
        "SELECT d.id::text AS id, d.project_id::text AS project_id, p.name AS project, d.status, d.healthy, "
        "d.delivery ->> 'title' AS title, d.delivery ->> 'kind' AS kind, (d.delivery ->> 'destroy')::boolean AS destroys, "
        "d.report ->> 'address' AS address, d.report ->> 'error' AS error, "
        "(d.report -> 'estimate' ->> 'monthly')::float AS monthly FROM deployments d JOIN projects p ON p.id = d.project_id "
        "WHERE {ours} AND (d.created_at > now() - interval '1 day' OR d.completed_at > now() - interval '1 day' "
        "OR d.status IN ('planning', 'planned', 'applying', 'pending_approval'))"
    ),
    "plans": (
        "SELECT DISTINCT ON (q.project_id) q.id::text AS id, q.project_id::text AS project_id, q.stage, q.working, q.problem, "
        "q.updated_at::text AS at FROM deployment_plans q JOIN projects p ON p.id = q.project_id "
        "WHERE {ours} ORDER BY q.project_id, q.created_at DESC"
    ),
    "values": (
        "SELECT p.id::text AS id, p.id::text AS project_id, "
        "(SELECT count(*) || coalesce(max(s.updated_at)::text, '') FROM secrets s WHERE s.project_id = p.id) AS vault, "
        "(SELECT count(*) || coalesce(max(v.created_at)::text, '') FROM environment_variables v "
        "JOIN environments e ON e.id = v.environment_id WHERE e.project_id = p.id) AS variables, "
        "(SELECT count(*) || coalesce(max(e.updated_at)::text, '') FROM environments e WHERE e.project_id = p.id) "
        "AS environments FROM projects p WHERE {ours}"
    ),
    "accounts": (
        "SELECT p.id::text AS id, NULL AS project_id, p.name, p.account IS NOT NULL AS connected, p.region, p.problem, "
        "coalesce(p.seen -> 'may_not', '[]'::jsonb)::text AS refused FROM cloud_accounts p WHERE {ours}"
    ),
}


@dataclass(frozen=True, slots=True)
class Said:
    """What a person is told about a change: one sentence, and where to go on."""

    kind: str
    text: str
    path: str = ""
    label: str = ""

    def as_json(self) -> dict[str, Any]:
        page = {"path": self.path, "label": self.label or "Open"} if self.path else None
        return {"kind": self.kind, "text": self.text, "because": "", "open": page}


@dataclass(frozen=True, slots=True)
class Change:
    #: Which part of the picture it is in, such as `runs`.
    topic: str
    id: str
    project_id: str | None = None
    gone: bool = False
    said: Said | None = None
    now: Mapping[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "id": self.id,
            "project_id": self.project_id,
            "gone": self.gone,
            "say": self.said.as_json() if self.said else None,
        }


async def take(session: AsyncSession, *, tenant_id: uuid.UUID | None) -> dict[str, Rows]:
    picture: dict[str, Rows] = {}
    for topic, query in _QUERIES.items():
        values = {"tenant": tenant_id} | ({"connected": CONNECTED_SECONDS} if ":connected" in query else {})
        rows = await session.execute(text(query.replace("{ours}", _OURS)), values)
        picture[topic] = {str(row["id"]): dict(row) for row in rows.mappings()}
    return picture


def compare(before: Mapping[str, Rows], after: Mapping[str, Rows]) -> list[Change]:
    """What is different, and what is worth a sentence. Nothing is said about how things were found at first."""
    found = []
    for topic, rows in after.items():
        known = before.get(topic, {})
        for key, row in rows.items():
            if known.get(key) != row:
                said = next(iter(_SAY[topic](known.get(key), row)), None) if topic in _SAY else None
                found.append(Change(topic, key, row.get("project_id"), said=said, now=row))
        found += [Change(topic, key, known[key].get("project_id"), gone=True) for key in known if key not in rows]
    return found


# ─── what is said ─────────────────────────────────────────────────────────────


def _project(was: Mapping[str, Any] | None, now: Mapping[str, Any]) -> Iterator[Said]:
    name, home = now["name"], f"/projects/{now['id']}"
    if was is None:
        if not now["connected"]:
            yield Said(
                "next_step",
                f"{name} is added. Connect your computer to it next, so that I can read the code.",
                f"/pairing?project={now['id']}",
                "Connect the computer",
            )
        return
    if now["files"] and not was["files"]:
        yield Said(
            "next_step",
            f"I have read {name}: {now['files']} files. The next step is to plan the deployment.",
            f"{home}/deploy",
            "Plan the deployment",
        )
    elif now["connected"] and not was["connected"]:
        more = (
            ""
            if now["files"]
            else (
                " I am fetching the code from GitHub now and read it afterwards."
                if now["clone_state"]
                else " I am reading the code now."
            )
        )
        yield Said("well_done", f"Your computer is connected to {name}.{more}", home, f"Open {name}")
    elif was["connected"] and not now["connected"]:
        yield Said(
            "warning",
            f"The agent for {name} is not connected any more. Start it again with `forgeops-agent run`; "
            "without it nothing can be built, delivered or looked at on your computer.",
            f"/pairing?project={now['id']}",
            "Pairing",
        )
    elif now["problem"] and now["problem"] != was["problem"]:
        yield Said("warning", f"Reading {name} did not work: {str(now['problem'])[:240]}", home, f"Open {name}")
    elif now["waiting"] > was["waiting"]:
        yield Said("next_step", f"A change to {name} waits for a decision.", "/approvals", "Decide")


def _run(was: Mapping[str, Any] | None, now: Mapping[str, Any]) -> Iterator[Said]:
    page, name = f"/projects/{now['project_id']}/autonomous-deploy/{now['id']}", now["project"]
    status = now["status"]
    if was is not None and was["status"] == status:
        return
    if status == "running":
        yield Said(
            "advice", f"The deployment of {name} has started. I watch it and repair what I can.", page, "Watch it"
        )
    elif was is None:
        return
    elif status == "succeeded":
        yield Said("well_done", f"{name} is deployed, and I checked that it runs.", "/deployments", "See what runs")
    elif status == "failed":
        reason = str(now["error_summary"] or "no reason was recorded").split("\n")[0][:260]
        yield Said("warning", f"The deployment of {name} failed: {reason}", page, "What to do about it")
    elif status == "cancelled":
        yield Said("advice", f"The deployment of {name} is stopped.", page, "Open it")


def _deployment(was: Mapping[str, Any] | None, now: Mapping[str, Any]) -> Iterator[Said]:
    page, status = f"/projects/{now['project_id']}/deployments/{now['id']}", now["status"]
    if was is not None and was["status"] == status:
        return
    if status == "planned":
        cost = f" It would cost about ${now['monthly']:.2f} a month." if now["monthly"] else ""
        yield Said(
            "next_step",
            f"The plan for {now['project']} waits for your yes. Nothing is made before that.{cost}",
            page,
            "Look at the plan",
        )
    elif was is None:
        return
    elif status == "applied" and now["destroys"]:
        yield Said(
            "well_done",
            f"{now['project']} is taken down. Nothing of it runs there any more.",
            "/deployments",
            "Deployments",
        )
    elif status == "applied":
        where = f" at {now['address']}" if now["address"] else ""
        yield Said("well_done", f"{now['title'] or now['project']}: it runs{where}.", page, "Look after it")
    elif status in {"failed", "degraded"}:
        yield Said(
            "warning",
            f"{now['title'] or now['project']} did not work: {str(now['error'] or 'no reason was given').split(chr(10))[0][:240]}",
            page,
            "What to do about it",
        )


def _account(was: Mapping[str, Any] | None, now: Mapping[str, Any]) -> Iterator[Said]:
    if now["connected"] and (was is None or not was["connected"]):
        yield Said(
            "well_done",
            f"{now['name']} is connected, region {now['region'] or 'not chosen yet'}.",
            "/settings/integrations",
            "Open the account",
        )
    elif now["problem"] and (was is None or was["problem"] != now["problem"]):
        yield Said(
            "warning", f"{now['name']}: {str(now['problem'])[:240]}", "/settings/integrations", "Open the account"
        )


_SAY: Final = {"projects": _project, "runs": _run, "deployments": _deployment, "accounts": _account}
