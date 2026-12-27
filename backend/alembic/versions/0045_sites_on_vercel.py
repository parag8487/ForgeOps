# SPDX-License-Identifier: Apache-2.0
"""What was deployed to Vercel before is a deployment like every other.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-27

Only a run knew about a website on Vercel, so the list of deployments did not show it and nobody could take it down. Each
site that a run has put online gets its row here, with the address it had. No table changes and nothing is overwritten.
"""

from __future__ import annotations

from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | None = None
depends_on: str | None = None

_MARK = '{"from_run": true}'


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO deployments (id, project_id, environment_id, tenant_id, status, healthy, stable, manifests,
                                 manifest_digest, requested_by, plan_id, delivery, report, created_at, completed_at)
        SELECT gen_random_uuid(), r.project_id, e.id, p.tenant_id, 'applied', true, true,
               jsonb_build_array(s.metadata ->> 'project_name'),
               'sha256:' || encode(sha256(convert_to(s.metadata ->> 'project_name', 'UTF8')), 'hex'),
               (SELECT u.id FROM users u WHERE u.id = r.created_by),
               (SELECT q.id FROM deployment_plans q WHERE q.id::text = r.configuration ->> 'plan_id'),
               jsonb_build_object('kind', 'vercel', 'title', 'Deploy it to Vercel', 'step', 0,
                                  'site', s.metadata ->> 'project_name') || '{_MARK}'::jsonb,
               jsonb_strip_nulls(jsonb_build_object(
                   'kind', 'vercel',
                   'address', coalesce(s.metadata ->> 'verified_url', 'https://' || (s.metadata ->> 'alias'),
                                       s.metadata ->> 'deployment_url'),
                   'site', s.metadata ->> 'project_name',
                   'vercel_deployment', s.metadata ->> 'deployment_id',
                   'build_log', s.metadata ->> 'inspector_url',
                   'workloads', jsonb_build_array(jsonb_build_object(
                       'kind', 'website', 'name', s.metadata ->> 'project_name', 'ready', true, 'detail', 'READY')))),
               coalesce(s.started_at, r.created_at), coalesce(s.completed_at, r.completed_at)
        FROM autonomous_deployment_stages s
        JOIN autonomous_deployments r ON r.id = s.run_id
        JOIN projects p ON p.id = r.project_id
        JOIN LATERAL (
            SELECT id FROM environments x WHERE x.project_id = r.project_id
            ORDER BY (x.id::text = r.configuration ->> 'environment_id') DESC NULLS LAST, x.position LIMIT 1
        ) e ON true
        WHERE s.stage_name = 'vercel_deploy' AND s.status = 'succeeded'
          AND s.metadata ->> 'live' = 'true' AND s.metadata ->> 'deployment_id' LIKE 'dpl\\_%'
          AND s.metadata ->> 'project_name' IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM deployments WHERE delivery ->> 'from_run' = 'true'")
