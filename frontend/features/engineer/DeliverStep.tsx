// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleX, ExternalLink, Loader2 } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  defaultGitHub,
  GitHubDestination,
  gitHubProblem,
  slugOf,
  VercelDestination,
  type GitHubConfig,
  type VercelConfig,
} from "@/features/integrations/Destinations";
import {
  DeploymentLogStream,
  Failure,
  type DeploymentReport,
} from "@/features/deployments/DeploymentResult";
import type { Deployment } from "@/features/deployments/DeploymentDashboard";
import { InfrastructurePlan } from "@/features/deployments/InfrastructurePlan";
import { NOT_ENDED, ON_ITS_WAY } from "@/features/deployments/states";
import { AwsPlace, useAwsPlace } from "@/features/cloud/AwsPlace";
import { Confirm } from "./Confirm";
import { EngineerFix } from "./EngineerFix";
import { Obstacles } from "./Obstacles";
import { EngineerSays, Problem, Section } from "./parts";
import type { DeliveryStep, Plan } from "./types";
import { problemText } from "./useEngineerStream";
import { EnvironmentChoice, useEnvironments, useValues, ValuesNeeded } from "./Values";

const BY_AGENT = ["docker", "compose", "kubernetes", "helm", "opentofu", "cloudflare"];

export interface ProjectBrief {
  id: string;
  name: string;
  repo_url?: string | null;
}

/** What a delivery needs besides the plan: where it goes, and the values nobody else can know. */
function useDestination(project: ProjectBrief, plan: Plan) {
  const [environmentId, setEnvironmentId] = useState("");
  const [github, setGithub] = useState<GitHubConfig>(() =>
    defaultGitHub(project.name, project.repo_url),
  );
  const [vercel, setVercel] = useState<VercelConfig>({
    project_name: slugOf(project.name),
    production_deploy: false,
  });
  const environments = useEnvironments(project.id);
  const environment = environments.data?.environments.find((e) => e.id === environmentId);
  const runnable = plan.delivery.filter((step) => step.missing.length === 0);
  const names = [...new Set(runnable.flatMap((step) => step.settings.environment ?? []))];
  const has = (kind: DeliveryStep["kind"]) => runnable.some((step) => step.kind === kind);
  const aws = useAwsPlace(project.id, environment, runnable.some(goesToAws));
  return {
    environmentId,
    setEnvironmentId,
    environment,
    github,
    setGithub,
    vercel,
    setVercel,
    values: useValues(project.id, environment, names),
    needsGitHub: has("github"),
    needsVercel: has("vercel"),
    aws,
  };
}

const goesToAws = (step: DeliveryStep) => step.settings.cloud === "aws";

type Destination = ReturnType<typeof useDestination>;

function Preparation({
  project,
  plan,
  to,
  onPlan,
}: {
  project: ProjectBrief;
  plan: Plan;
  to: Destination;
  onPlan: (plan: Plan) => void;
}) {
  return (
    <div className="space-y-5">
      <EnvironmentChoice
        projectId={project.id}
        value={to.environmentId}
        onChange={to.setEnvironmentId}
      />
      <Obstacles planId={plan.id} environmentId={to.environmentId} />
      <AwsPlace projectId={project.id} environment={to.environment} at={to.aws} />
      <ValuesNeeded
        projectId={project.id}
        planId={plan.id}
        environment={to.environment}
        values={to.values}
        onPlan={onPlan}
      />
      {to.needsGitHub ? (
        <div className="space-y-3">
          <h3 className="text-sm font-semibold">On GitHub</h3>
          <GitHubDestination value={to.github} onChange={to.setGithub} />
        </div>
      ) : null}
      {to.needsVercel ? (
        <div className="space-y-3">
          <h3 className="text-sm font-semibold">On Vercel</h3>
          <VercelDestination value={to.vercel} onChange={to.setVercel} />
        </div>
      ) : null}
    </div>
  );
}

async function startRun(
  project: ProjectBrief,
  plan: Plan,
  to: Destination,
  step?: number,
): Promise<string> {
  const run = await api.post<{ id: string }>(`/projects/${project.id}/autonomous-deploy`, {
    strategy: "plan",
    plan_id: plan.id,
    environment_id: to.environmentId || null,
    ...(step === undefined ? {} : { step }),
    ...(to.needsGitHub ? { github_config: to.github } : {}),
    ...(to.needsVercel ? { vercel_config: to.vercel } : {}),
  });
  await api.post(`/projects/${project.id}/autonomous-deploy/${run.id}/start`);
  return run.id;
}

/** The whole plan at once. From here on nobody has to watch, and a failure is repaired without being asked. */
export function AutomaticStep({
  project,
  plan,
  open,
  onPlan,
}: {
  project: ProjectBrief;
  plan: Plan;
  open: boolean;
  onPlan: (plan: Plan) => void;
}) {
  const router = useRouter();
  const to = useDestination(project, plan);
  const start = useMutation({
    mutationFn: () => startRun(project, plan, to),
    onSuccess: (id) => router.push(`/projects/${project.id}/autonomous-deploy/${id}`),
  });
  const manual = plan.delivery.filter((step) => step.kind === "manual");
  const cloud = plan.delivery.some((step) => step.kind === "opentofu" && step.missing.length === 0);
  const wrong = to.needsGitHub ? gitHubProblem(to.github, null) : null;
  return (
    <Section number={5} title="Deploy it" state={open ? "open" : "waiting"}>
      <EngineerSays>
        <p>
          I write the files, put them into your project, deliver them step by step and look at
          whether it really runs. If a step fails I read the error, correct the file that caused it
          and try again. You can close this page.
        </p>
        {cloud ? (
          <p>
            I will stop once, show you everything I would make in your cloud account and what it
            costs, and go on when you say yes. Later versions go through by themselves as long as
            they make nothing new and cost no more.
          </p>
        ) : null}
        {manual.length > 0 ? (
          <p>
            {manual.map((step) => step.title).join(", ")}: that is yours to do, and I will write
            down how at the end.
          </p>
        ) : null}
      </EngineerSays>
      <Preparation project={project} plan={plan} to={to} onPlan={onPlan} />
      {start.error ? <Problem text={problemText(start.error)} /> : null}
      <div className="border-t border-border pt-5">
        <Button
          data-testid="start-automatic"
          disabled={
            start.isPending ||
            to.environmentId === "" ||
            !to.aws.ready ||
            wrong !== null ||
            to.values.lacks(to.values.names)
          }
          onClick={() => start.mutate()}
        >
          {start.isPending ? "Starting…" : "Start the deployment"}
        </Button>
      </div>
    </Section>
  );
}

/** The same steps, each started by the user. */
export function ManualStep({
  project,
  plan,
  open,
  onPlan,
}: {
  project: ProjectBrief;
  plan: Plan;
  open: boolean;
  onPlan: (plan: Plan) => void;
}) {
  const to = useDestination(project, plan);
  const deployments = useQuery({
    queryKey: queryKeys.deployments.list(project.id),
    queryFn: () => api.get<{ deployments: Deployment[] }>(`/projects/${project.id}/deployments`),
    enabled: open,
    refetchInterval: (query) =>
      (query.state.data?.deployments ?? []).some((d) => NOT_ENDED.includes(d.status))
        ? 1500
        : false,
  });
  const last = (step: DeliveryStep) =>
    (deployments.data?.deployments ?? []).find(
      (d) =>
        d.plan_id === plan.id &&
        d.delivery?.title === step.title &&
        d.environment_id === to.environmentId,
    ) ?? null;
  return (
    <Section number={6} title="Deliver it" state={open ? "open" : "waiting"}>
      <Preparation project={project} plan={plan} to={to} onPlan={onPlan} />
      <ol className="space-y-4">
        {plan.delivery.map((step, index) => (
          <li key={`${index}-${step.title}`}>
            <StepCard
              project={project}
              plan={plan}
              step={step}
              index={index}
              to={to}
              deployment={last(step)}
              onPlan={onPlan}
            />
          </li>
        ))}
      </ol>
    </Section>
  );
}

function StepCard({
  project,
  plan,
  step,
  index,
  to,
  deployment,
  onPlan,
}: {
  project: ProjectBrief;
  plan: Plan;
  step: DeliveryStep;
  index: number;
  to: Destination;
  deployment: Deployment | null;
  onPlan: (plan: Plan) => void;
}) {
  const queryClient = useQueryClient();
  const byAgent = BY_AGENT.includes(step.kind);
  const start = useMutation({
    mutationFn: async () => {
      if (!byAgent) return { run: await startRun(project, plan, to, index) };
      await api.post(`/projects/${project.id}/deployments`, {
        environment_id: to.environmentId,
        plan_id: plan.id,
        step: index,
        // Pressing the button is the decision. An environment that asks for a confirmation still asks.
        auto_approve: true,
      });
      return { run: null };
    },
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.deployments.list(project.id) }),
  });
  const running = deployment !== null && NOT_ENDED.includes(deployment.status);
  const failed = deployment !== null && ["failed", "degraded"].includes(deployment.status);
  const report = (deployment?.report ?? {}) as DeploymentReport;
  const address = report.address ?? "";
  const blocked = step.missing.length > 0;
  const waiting =
    to.values.lacks(step.settings.environment ?? []) || (goesToAws(step) && !to.aws.ready);
  const go = () => start.mutate();
  return (
    <article
      className="space-y-3 rounded-lg border border-border p-4"
      data-testid={`deliver-${index}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            {deployment?.healthy === true ? (
              <CircleCheck className="size-4 text-emerald-600" aria-label="Running" />
            ) : failed ? (
              <CircleX className="size-4 text-rose-600" aria-label="Failed" />
            ) : running ? (
              <Loader2 className="size-4 animate-spin" aria-label="In progress" />
            ) : null}
            {index + 1}. {step.title}
          </h3>
          {step.what_happens ? (
            <p className="text-sm text-muted-foreground">{step.what_happens}</p>
          ) : null}
        </div>
        {step.kind !== "manual" && !running ? (
          <Button
            size="sm"
            variant={deployment ? "outline" : "default"}
            data-testid={`run-step-${index}`}
            disabled={start.isPending || blocked || to.environmentId === "" || waiting}
            onClick={go}
          >
            {start.isPending
              ? "Starting…"
              : deployment && deployment.status !== "discarded"
                ? "Run it again"
                : goesToAws(step)
                  ? "Work out what it makes and costs"
                  : "Run this step"}
          </Button>
        ) : null}
      </div>

      {step.needs.length > 0 && !deployment ? (
        <ul className="list-disc space-y-0.5 pl-5 text-sm text-muted-foreground">
          {step.needs.map((need) => (
            <li key={need}>{need}</li>
          ))}
        </ul>
      ) : null}
      {blocked ? (
        <p className="text-sm text-amber-700 dark:text-amber-400">
          It needs {step.missing.join(", ")}, which you switched off.
        </p>
      ) : null}
      {start.error ? <Problem text={problemText(start.error)} /> : null}
      {start.data?.run ? (
        <Link
          className="inline-flex items-center gap-1.5 text-sm font-medium underline underline-offset-4"
          href={`/projects/${project.id}/autonomous-deploy/${start.data.run}`}
        >
          Watch it <ExternalLink className="size-3.5" />
        </Link>
      ) : null}

      {deployment?.status === "pending_approval" && deployment.change_set_id ? (
        <Confirm
          changeSetId={deployment.change_set_id}
          projectId={project.id}
          paid={step.kind === "opentofu"}
        />
      ) : null}
      {deployment?.status === "planned" ? (
        <InfrastructurePlan projectId={project.id} deployment={deployment} onAgain={go} />
      ) : null}
      {deployment && ON_ITS_WAY.includes(deployment.status) ? (
        <DeploymentLogStream
          // Working it out and carrying it out are two commands, and each is listened to on its own.
          key={deployment.status}
          projectId={project.id}
          deploymentId={deployment.id}
          deliverable
        />
      ) : null}
      {deployment?.healthy === true ? (
        <p className="text-sm" data-testid={`runs-${index}`}>
          It runs
          {address ? (
            <>
              {" at "}
              <a
                className="font-medium underline underline-offset-4"
                href={address}
                target="_blank"
                rel="noreferrer"
              >
                {address}
              </a>
            </>
          ) : null}
          .{" "}
          <Link
            className="text-muted-foreground underline underline-offset-4"
            href={`/projects/${project.id}/deployments/${deployment.id}`}
          >
            Look after it
          </Link>
        </p>
      ) : null}
      {failed && deployment ? (
        <div className="space-y-3">
          <Failure report={report} />
          <EngineerFix
            key={deployment.id}
            projectId={project.id}
            source={{ deployment_id: deployment.id }}
            onRetry={go}
            onPlan={onPlan}
          />
        </div>
      ) : null}
    </article>
  );
}
