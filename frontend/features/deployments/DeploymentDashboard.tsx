// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * §2.2's deployment dashboard, and §2.3's timeline read from the same rows.
 */

import { Button } from "@/components/ui/button";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import {
  DeploymentLogStream,
  DeploymentResult,
  type DeploymentReport,
} from "@/features/deployments/DeploymentResult";
import { Confirm } from "@/features/engineer/Confirm";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { Badge } from "@/components/ui/badge";
import { api, queryKeys } from "@/lib/api";
import { ago, onDay } from "@/lib/when";
import { InfrastructurePlan } from "./InfrastructurePlan";
import { NOT_ENDED, ON_ITS_WAY, stateOf } from "./states";
import { useDeliverAgain } from "./useDeliverAgain";

export type Deployment = {
  id: string;
  environment_id: string;
  change_set_id: string | null;
  status: string;
  healthy: boolean | null;
  stable: boolean;
  manifests: string[];
  manifest_digest: string;
  cluster_context: string | null;
  namespace: string | null;
  report: Record<string, unknown> | null;
  /** The plan it carried out a step of, and that step. Absent for one that was started from bare files. */
  plan_id?: string | null;
  delivery?: {
    kind?: string;
    title?: string;
    step?: number;
    /** `aws` when it goes there. */
    cloud?: string;
    /** It takes down what was deployed. */
    destroy?: boolean;
    /** The earlier deployment whose version it runs again. */
    went_back_to?: string;
  } | null;
  created_at: string | null;
  completed_at: string | null;
};

type DeploymentList = { deployments: Deployment[] };

type RollbackTarget = { target: Deployment | null; reason: string };

/** The three-state health sentence. Never a tick, never a cross alone. */
export function healthSentence(deployment: Deployment): string {
  if (deployment.status === "failed") {
    return "It failed, so there is nothing that could run";
  }
  if (deployment.delivery?.destroy && deployment.status === "applied") {
    return "It was taken down";
  }
  if (deployment.healthy === null) {
    return "Nobody has looked yet whether it runs";
  }
  if (deployment.healthy) {
    return "It was looked at, and it runs";
  }
  return "It was delivered, and part of it does not run";
}

export function DeploymentDashboard({ projectId }: { projectId: string }) {
  const again = useDeliverAgain(projectId);
  const deployments = useQuery<DeploymentList>({
    queryKey: queryKeys.deployments.list(projectId),
    queryFn: () => api.get<DeploymentList>(`/projects/${projectId}/deployments`),
    refetchInterval: (query) => {
      const list = query.state.data?.deployments ?? [];
      return list.some((d) => NOT_ENDED.includes(d.status)) ? 2500 : 10_000;
    },
  });

  const list = deployments.data?.deployments ?? [];
  return (
    <div className="space-y-5">
      {again.error ? (
        <div data-testid="deployment-problem">
          <Problem text={problemText(again.error)} />
        </div>
      ) : null}
      {deployments.isError ? (
        <p
          role="alert"
          data-testid="deployments-error"
          className="border-l-2 border-bad pl-4 text-sm text-bad"
        >
          The history could not be loaded. That does not mean that nothing was deployed.
        </p>
      ) : deployments.isPending ? (
        <p data-testid="deployments-loading" className="text-sm text-ink-2">
          Loading…
        </p>
      ) : list.length === 0 ? (
        <div className="space-y-4">
          <p data-testid="deployments-empty" className="text-ink-2">
            Nothing has been deployed for this project yet.
          </p>
          <Button asChild>
            <Link href={`/projects/${projectId}/deploy`}>Deploy this project</Link>
          </Button>
        </div>
      ) : (
        <ol data-testid="deployment-history" className="fg-versions">
          {list.map((deployment, index) => (
            <Version
              key={deployment.id}
              projectId={projectId}
              deployment={deployment}
              // The newest one, and whatever is on its way or waits for somebody.
              startOpen={index === 0 || NOT_ENDED.includes(deployment.status)}
            >
              {deployment.status === "planned" ? (
                <InfrastructurePlan projectId={projectId} deployment={deployment} />
              ) : NOT_ENDED.includes(deployment.status) ||
                deployment.status === "discarded" ? null : (
                <p
                  data-testid={`deployment-health-${deployment.id}`}
                  className="text-sm text-muted-foreground"
                >
                  {healthSentence(deployment)}
                </p>
              )}
              {deployment.status === "pending_approval" && deployment.change_set_id ? (
                <Confirm
                  changeSetId={deployment.change_set_id}
                  projectId={projectId}
                  paid={deployment.delivery?.kind === "opentofu"}
                />
              ) : null}
              {["planning", "planned", "discarded"].includes(deployment.status) ? null : (
                <DeploymentResult
                  report={deployment.report as DeploymentReport | null}
                  status={deployment.status}
                  projectId={projectId}
                  deploymentId={deployment.id}
                  onRetryDeploy={() => again.mutate(deployment)}
                />
              )}
              {ON_ITS_WAY.includes(deployment.status) ? (
                <DeploymentLogStream
                  key={deployment.status}
                  projectId={projectId}
                  deploymentId={deployment.id}
                  deliverable={
                    deployment.status === "planning" || deployment.change_set_id !== null
                  }
                />
              ) : null}
            </Version>
          ))}
        </ol>
      )}
    </div>
  );
}

/** One of the deployments: what it was and how it stands, and the rest when somebody opens it. */
function Version({
  projectId,
  deployment,
  startOpen,
  children,
}: {
  projectId: string;
  deployment: Deployment;
  startOpen: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(startOpen);
  const state = stateOf(deployment.status, deployment.delivery?.destroy);
  const mood = NOT_ENDED.includes(deployment.status)
    ? "hot"
    : deployment.status === "failed" || deployment.status === "degraded"
      ? "bad"
      : deployment.status === "applied" && !deployment.delivery?.destroy
        ? "live"
        : "past";
  const title = deployment.delivery?.title ?? deployment.manifests.join(", ");
  return (
    <li data-testid={`deployment-${deployment.id}`} data-mood={mood} data-open={open}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="fg-versions-head"
      >
        <span className="min-w-0">
          <b>{title}</b>{" "}
          <Badge
            variant={state.variant}
            className="ml-1"
            data-testid={`deployment-status-${deployment.id}`}
          >
            {state.label}
          </Badge>
        </span>
        {deployment.created_at ? (
          <time
            dateTime={deployment.created_at}
            title={onDay(deployment.created_at)}
            className="shrink-0 text-ink-2"
          >
            {ago(deployment.created_at)}
          </time>
        ) : null}
      </button>
      <div className="fg-fold">
        <div>
          <div className="space-y-3 pb-2 pt-3">
            {children}
            <div className="flex flex-wrap items-center gap-3">
              <Link
                href={`/projects/${projectId}/deployments/${deployment.id}`}
                data-testid={`open-deployment-${deployment.id}`}
                aria-label={`Open ${title}`}
                className="font-medium underline underline-offset-4"
              >
                Open it
              </Link>
              {deployment.stable ? (
                <Badge variant="outline" data-testid={`deployment-stable-${deployment.id}`}>
                  a rollback can return to this
                </Badge>
              ) : null}
            </div>
          </div>
        </div>
      </div>
    </li>
  );
}

/** What a rollback would restore, read from the server rather than inferred from the list. */
export function RollbackTargetPanel({
  projectId,
  environmentId,
}: {
  projectId: string;
  environmentId: string;
}) {
  const target = useQuery<RollbackTarget>({
    queryKey: queryKeys.deployments.rollbackTarget(environmentId),
    queryFn: () =>
      api.get<RollbackTarget>(
        `/projects/${projectId}/deployments/rollback-target?environment_id=${environmentId}`,
      ),
  });

  if (target.isPending) {
    return (
      <div className="fg-note">
        <p data-testid="rollback-loading">Looking for a stable state…</p>
      </div>
    );
  }
  if (target.isError) {
    return (
      <div className="fg-note is-bad">
        <p role="alert" data-testid="rollback-error">
          The rollback target could not be read, so no rollback is offered. Nothing has been
          changed.
        </p>
      </div>
    );
  }

  const data = target.data;
  if (!data?.target) {
    return (
      <div className="fg-note">
        <p data-testid="rollback-none">
          {data?.reason || "No stable state recorded to roll back to."}
        </p>
      </div>
    );
  }

  return (
    <div data-testid="rollback-target" className="fg-note flex items-center justify-between">
      <div>
        <span className="font-semibold">{data.target.status}</span>
        <span className="ml-2 text-muted-foreground">
          {data.target.manifests.length} manifest(s)
        </span>
      </div>
      <Badge variant="outline">{data.target.cluster_context ?? "no context"}</Badge>
    </div>
  );
}
