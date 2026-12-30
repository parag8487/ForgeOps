// SPDX-License-Identifier: Apache-2.0
"use client";

import { canAsk } from "@/features/answers/answers";
import { AnswerChart } from "@/features/answers/AnswerChart";
import { ProjectStageCard } from "@/components/forge/ProjectStageCard";
import { BackLink, Section } from "@/components/ui/page";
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

const ON_STAGE = "border-steel-0 bg-stage-ink text-stage hover:bg-stage-ink/90";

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
    <div className="fg-page" data-testid="deployment-page">
      <BackLink href="/deployments" label="All deployments" />
      <ProjectStageCard
        title={
          <>
            <Link
              href={`/projects/${projectId}`}
              className="underline-offset-[6px] hover:underline"
            >
              {projectName}
            </Link>{" "}
            in {environment}
          </>
        }
        summary={
          <>
            <Badge
              variant={state.variant}
              data-testid="deployment-state"
              className="mr-2 border-steel-0 bg-stage-2 text-stage-ink"
            >
              {state.label}
            </Badge>
            {deployment.delivery?.title ?? deployment.manifests.join(", ")}
            {inAws && place?.region ? `, in ${place.region} of ${place.account_name}` : ""}.{" "}
            <span title={onDay(deployment.created_at)}>{ago(deployment.created_at)}</span>
            {report.address && isCurrent ? (
              <a
                href={report.address}
                target="_blank"
                rel="noreferrer"
                data-testid="deployment-address"
                className="mt-2 flex w-fit items-center gap-1.5 font-medium underline underline-offset-4"
              >
                {report.address} <ExternalLink className="size-3.5" />
              </a>
            ) : null}
          </>
        }
        lanes={[
          {
            id: deployment.id,
            name: deployment.delivery?.title ?? environment,
            address: isCurrent ? (report.address ?? null) : null,
            status: deployment.status,
            removes,
            live: isCurrent && deployment.status === "applied",
          },
        ]}
        actions={
          isCurrent && onVercel ? (
            <Button asChild size="sm" className={ON_STAGE} data-testid="deliver-again">
              <Link href={`/projects/${projectId}/deploy`}>
                <Rocket /> Deploy my changes
              </Link>
            </Button>
          ) : isCurrent ? (
            <Button
              size="sm"
              className={ON_STAGE}
              data-testid="deliver-again"
              disabled={again.isPending || busy}
              onClick={retry}
              title="With your code and your values as they are now"
            >
              <Rocket /> {again.isPending ? "Starting…" : "Deploy my changes"}
            </Button>
          ) : null
        }
      />
      <div className="mb-8 mt-10 space-y-4">
        {!isCurrent && current && !NOT_ENDED.includes(deployment.status) ? (
          <p className="border-l-2 border-rule-2 pl-4 text-sm text-ink-2">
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
      </div>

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
        <section aria-label="The failure" className="mb-10 space-y-4">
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

      {isCurrent && deployment.status === "applied" && canAsk(report.address) ? (
        <Section title="How fast it answers" about="Measured by your browser while you look.">
          <AnswerChart address={report.address} name={environment} />
        </Section>
      ) : null}

      {isCurrent && deployment.status !== "failed" ? (
        <LookAfter projectId={projectId} deployment={deployment} />
      ) : null}

      {inAws && report.estimate && !removes && deployment.status !== "planned" ? (
        <Section title="What it costs">
          <div className="space-y-4">
            <Costs estimate={report.estimate} />
            {isCurrent ? <RealCosts projectId={projectId} deployment={deployment} /> : null}
          </div>
        </Section>
      ) : null}

      {isCurrent && deployment.status === "applied" && !onVercel ? (
        <Section
          title="Change it"
          about="Say what should be different, and the engineer works out how."
        >
          <EngineerImprove
            projectId={projectId}
            deploymentId={deployment.id}
            inAws={inAws}
            onDeploy={retry}
          />
        </Section>
      ) : null}

      {(report.actions ?? []).length > 0 && deployment.status !== "planned" ? (
        <Section title="What it changed">
          <Actions actions={report.actions ?? []} />
        </Section>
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
        <Section title="Take it down" about="Ends it. Your project and its files stay as they are.">
          <TakeDown
            projectId={projectId}
            deployment={deployment}
            environment={environment}
            inAws={inAws}
            kind={deployment.delivery?.kind}
            onStarted={open}
          />
        </Section>
      ) : null}
    </div>
  );
}
