// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Rocket } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { usePlaces } from "@/features/cloud/useCloud";
import { Confirm } from "@/features/engineer/Confirm";
import { EngineerFix } from "@/features/engineer/EngineerFix";
import { EngineerImprove } from "@/features/engineer/EngineerImprove";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { ago, onDay } from "@/lib/when";
import type { Deployment } from "./DeploymentDashboard";
import { DeploymentLogStream, Failure } from "./DeploymentResult";
import { Events, History, samePlace } from "./History";
import { Actions, Costs, InfrastructurePlan } from "./InfrastructurePlan";
import { LookAfter, RealCosts, TakeDown } from "./LookAfter";
import { NOT_ENDED, ON_ITS_WAY, stateOf, type InfrastructureReport } from "./states";
import { useDeliverAgain, type Started } from "./useDeliverAgain";

/** A deployment that stopped here has made some of what it was to make. */
const HALF_MADE = ["infrastructure apply", "infrastructure state", "start", "website"];

/** One deployment, for as long as it is of any interest: from its plan, through its life, to its end. */
export function DeploymentPage({
  projectId,
  projectName,
  deploymentId,
}: {
  projectId: string;
  projectName: string;
  deploymentId: string;
}) {
  const router = useRouter();
  const list = useQuery({
    queryKey: queryKeys.deployments.list(projectId),
    queryFn: () => api.get<{ deployments: Deployment[] }>(`/projects/${projectId}/deployments`),
    // Somebody who has just started one comes here with a list that does not have it yet.
    refetchOnMount: "always",
    refetchInterval: (query) =>
      (query.state.data?.deployments ?? []).some((one) => NOT_ENDED.includes(one.status))
        ? 2000
        : false,
  });
  const places = usePlaces(projectId);
  const again = useDeliverAgain(projectId);
  const open = (started: Started) => {
    if (started.deployment) {
      router.push(`/projects/${projectId}/deployments/${started.deployment.id}`);
    }
  };

  const deployment = list.data?.deployments.find((one) => one.id === deploymentId);
  if (list.isPending || (!deployment && list.isFetching)) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading…
      </p>
    );
  }
  if (list.error) return <Problem text={problemText(list.error)} />;
  if (!deployment) {
    return <Problem text="There is no such deployment in this project." />;
  }
  const place = places.data?.environments.find((one) => one.id === deployment.environment_id);
  const environment = place?.name ?? "";
  const report = (deployment.report ?? {}) as InfrastructureReport;
  const inAws = deployment.delivery?.cloud === "aws";
  const removes = Boolean(deployment.delivery?.destroy);
  // A run delivers to Vercel, so a new version of it is started where runs are.
  const onVercel = deployment.delivery?.kind === "vercel";
  const same = list.data.deployments.filter((one) => samePlace(one, deployment));
  const halfMade = (one: Deployment) =>
    one.status === "failed" &&
    HALF_MADE.includes(String((one.report as InfrastructureReport)?.phase));
  // The newest one that did something says what is there now, unless it has taken everything away.
  const last = same.find(
    (one) => one.status === "applied" || one.status === "degraded" || halfMade(one),
  );
  const current = last?.delivery?.destroy && last.status === "applied" ? undefined : last;
  const isCurrent = current?.id === deployment.id;
  const busy = same.some((one) => NOT_ENDED.includes(one.status));
  const state = stateOf(deployment.status, removes);
  const failed = deployment.status === "failed" || deployment.status === "degraded";
  const retry = () => again.mutate(deployment, { onSuccess: open });

  return (
    <div className="mx-auto w-full max-w-5xl space-y-8 pb-24" data-testid="deployment-page">
      <header className="space-y-4">
        <nav aria-label="Breadcrumb" className="flex gap-2 text-xs text-muted-foreground">
          <Link href="/deployments" className="underline-offset-4 hover:underline">
            Deployments
          </Link>
          <span aria-hidden>/</span>
          <Link href={`/projects/${projectId}`} className="underline-offset-4 hover:underline">
            {projectName}
          </Link>
        </nav>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <h1 className="flex flex-wrap items-center gap-3 text-2xl font-bold tracking-tight">
              {projectName} in {environment}
              <Badge variant={state.variant} data-testid="deployment-state">
                {state.label}
              </Badge>
            </h1>
            <p className="text-sm text-muted-foreground">
              {deployment.delivery?.title ?? deployment.manifests.join(", ")}
              {inAws && place?.region ? `, in ${place.region} of ${place.account_name}` : ""}.{" "}
              <span title={onDay(deployment.created_at)}>{ago(deployment.created_at)}</span>
            </p>
            {report.address && isCurrent ? (
              <a
                href={report.address}
                target="_blank"
                rel="noreferrer"
                data-testid="deployment-address"
                className="inline-flex items-center gap-1.5 text-sm font-medium underline underline-offset-4"
              >
                {report.address} <ExternalLink className="size-3.5" />
              </a>
            ) : null}
          </div>
          {isCurrent && onVercel ? (
            <Button asChild data-testid="deliver-again">
              <Link href={`/projects/${projectId}/deploy`}>
                <Rocket /> Deploy my changes
              </Link>
            </Button>
          ) : isCurrent ? (
            <Button
              data-testid="deliver-again"
              disabled={again.isPending || busy}
              onClick={retry}
              title="With your code and your values as they are now"
            >
              <Rocket /> {again.isPending ? "Starting…" : "Deploy my changes"}
            </Button>
          ) : null}
        </div>
        {!isCurrent && current && !NOT_ENDED.includes(deployment.status) ? (
          <p className="rounded-lg border border-border bg-muted/30 p-3 text-sm">
            This is an earlier one.{" "}
            <Link
              className="font-medium underline underline-offset-4"
              href={`/projects/${projectId}/deployments/${current.id}`}
            >
              Go to what runs there now
            </Link>
          </p>
        ) : null}
        {again.error ? <Problem text={problemText(again.error)} /> : null}
      </header>

      {deployment.status === "planned" ? (
        <InfrastructurePlan projectId={projectId} deployment={deployment} />
      ) : null}
      {deployment.status === "pending_approval" && deployment.change_set_id ? (
        <Confirm changeSetId={deployment.change_set_id} projectId={projectId} paid={inAws} />
      ) : null}
      {ON_ITS_WAY.includes(deployment.status) ? (
        <DeploymentLogStream
          // Working it out and carrying it out are two commands, and each is listened to on its own.
          key={deployment.status}
          projectId={projectId}
          deploymentId={deployment.id}
          deliverable
        />
      ) : null}
      {failed ? (
        <section aria-label="The failure" className="space-y-4">
          {halfMade(deployment) && !removes ? (
            <Problem text="Part of it was made before it stopped. That part exists, and costs, until it is corrected or taken down." />
          ) : null}
          <Failure report={report} />
          {onVercel ? null : (
            <EngineerFix
              projectId={projectId}
              source={{ deployment_id: deployment.id }}
              onRetry={retry}
            />
          )}
        </section>
      ) : null}

      {isCurrent && deployment.status !== "failed" ? (
        <LookAfter projectId={projectId} deployment={deployment} />
      ) : null}

      {inAws && report.estimate && !removes && deployment.status !== "planned" ? (
        <section aria-labelledby="costs" className="space-y-4">
          <h2 id="costs" className="text-base font-semibold">
            What it costs
          </h2>
          <Costs estimate={report.estimate} />
          {isCurrent ? <RealCosts projectId={projectId} deployment={deployment} /> : null}
        </section>
      ) : null}

      {isCurrent && deployment.status === "applied" && !onVercel ? (
        <section aria-labelledby="change" className="space-y-3">
          <h2 id="change" className="text-base font-semibold">
            Change it
          </h2>
          <EngineerImprove
            projectId={projectId}
            deploymentId={deployment.id}
            inAws={inAws}
            onDeploy={retry}
          />
        </section>
      ) : null}

      {(report.actions ?? []).length > 0 && deployment.status !== "planned" ? (
        <details>
          <summary className="cursor-pointer text-base font-semibold">What it changed</summary>
          <div className="mt-3 text-sm">
            <Actions actions={report.actions ?? []} />
          </div>
        </details>
      ) : null}

      <History
        projectId={projectId}
        shown={deployment}
        current={current}
        all={same}
        onStarted={open}
      />
      <Events projectId={projectId} deployment={deployment} />
      {isCurrent ? (
        <TakeDown
          projectId={projectId}
          deployment={deployment}
          environment={environment}
          inAws={inAws}
          kind={deployment.delivery?.kind}
          onStarted={open}
        />
      ) : null}
    </div>
  );
}
