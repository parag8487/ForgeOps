// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Ban,
  Circle,
  CircleCheck,
  CircleX,
  ExternalLink,
  Loader2,
  RotateCcw,
  Wrench,
} from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Confirm } from "@/features/engineer/Confirm";
import { EngineerFix } from "@/features/engineer/EngineerFix";
import { EngineerSays, Problem } from "@/features/engineer/parts";
import { isDiagnosis, type Plan } from "@/features/engineer/types";
import { problemText } from "@/features/engineer/useEngineerStream";
import { Gates } from "./Gates";
import { RunLog } from "./RunLog";
import type { Deployment } from "./DeploymentDashboard";
import { InfrastructurePlan } from "./InfrastructurePlan";
import { WhereItIs } from "./WhereItIs";
import {
  formatElapsedTime,
  isActive,
  type RunLogLine,
  stageLinks,
  stageTitle,
  type AutonomousRunPublicResponse,
  type StagePublicResponse,
} from "./run-types";

const STATUS: Record<
  string,
  { label: string; variant: "outline" | "success" | "destructive" | "warning" }
> = {
  pending: { label: "Waiting to start", variant: "outline" },
  running: { label: "Running", variant: "outline" },
  cancelling: { label: "Stopping", variant: "warning" },
  cancelled: { label: "Stopped by you", variant: "warning" },
  succeeded: { label: "Deployed", variant: "success" },
  failed: { label: "Failed", variant: "destructive" },
  rolled_back: { label: "Taken back", variant: "warning" },
};

/** One automatic deployment, told as what it is: the steps of a plan, one after another, and what came of them. */
export function RunView({
  projectId,
  projectName,
  run,
  log,
  lost,
}: {
  projectId: string;
  projectName: string;
  run: AutonomousRunPublicResponse;
  log: RunLogLine[];
  /** The page does not hear from the server at the moment. */
  lost: boolean;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const stages = [...run.stages].sort((a, b) => a.position - b.position);
  const steps = run.configuration?.plan_steps ?? [];
  const planId = run.configuration?.plan_id;
  const active = isActive(run.status);
  const [picked, setPicked] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);

  const base = `/projects/${projectId}/autonomous-deploy/${run.id}`;
  const act = useMutation({
    mutationFn: (what: "start" | "cancel") =>
      api.post<AutonomousRunPublicResponse>(`${base}/${what}`),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.runs.one(projectId, run.id) }),
  });
  const retry = useMutation({
    mutationFn: async () => {
      const next = await api.post<AutonomousRunPublicResponse>(`${base}/retry`);
      await api.post(`/projects/${projectId}/autonomous-deploy/${next.id}/start`).catch(() => null);
      return next.id;
    },
    onSuccess: (id) => router.push(`/projects/${projectId}/autonomous-deploy/${id}`),
  });
  const plan = useQuery({
    queryKey: [...queryKeys.plans.all, "one", planId],
    queryFn: () => api.get<Plan>(`/plans/${planId}`),
    enabled: planId !== undefined,
    retry: false,
  });
  const waiting = useQuery({
    queryKey: queryKeys.deployments.list(projectId),
    queryFn: () => api.get<{ deployments: Deployment[] }>(`/projects/${projectId}/deployments`),
    enabled: run.status === "running",
    refetchInterval: 4000,
  });
  const mineNow = (waiting.data?.deployments ?? []).filter((d) => d.plan_id === planId);
  const unconfirmed = mineNow.find((d) => d.status === "pending_approval" && d.change_set_id);
  const workedOut = run.status === "running" && mineNow.find((d) => d.status === "planned");
  const found = (plan.data?.history ?? [])
    .filter(isDiagnosis)
    .filter((entry) => entry.source?.autonomous_run_id === run.id);
  // What ended the run is shown with what can be done about it, further down.
  const ended = run.status === "failed" && found.length > 0 && !found.at(-1)?.corrected_by;
  const repairs = ended ? found.slice(0, -1) : found;
  const last = log.at(-1);
  const there = (run.places ?? []).filter((one) => one.state === "online" || one.state === "sent");
  const partly = run.status === "failed" && there.length > 0;
  const status = partly
    ? { label: `${there.length} of ${run.places?.length} places done`, variant: "warning" as const }
    : (STATUS[run.status] ?? { label: run.status, variant: "outline" as const });
  const before = run.initial_readiness?.score;
  const after = run.post_generation_readiness?.score;
  const mine = steps.filter((step) => step.kind === "manual");

  return (
    <div className="mx-auto w-full max-w-5xl space-y-6 pb-24" data-testid="run-view">
      <header className="space-y-4">
        <nav aria-label="Breadcrumb" className="flex gap-2 text-xs text-muted-foreground">
          <Link href={`/projects/${projectId}`} className="underline-offset-4 hover:underline">
            {projectName}
          </Link>
          <span aria-hidden>/</span>
          <Link
            href={`/projects/${projectId}/deploy`}
            className="underline-offset-4 hover:underline"
          >
            Deploy
          </Link>
        </nav>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-2xl font-bold tracking-tight">Deploying {projectName}</h1>
            <Badge variant={status.variant} data-testid="run-status">
              {status.label}
            </Badge>
            {run.attempt_number > 1 ? (
              <span className="text-xs text-muted-foreground">Attempt {run.attempt_number}</span>
            ) : null}
          </div>
          <div className="flex items-center gap-3 text-sm text-muted-foreground">
            <span className="tabular-nums" title="How long it has been running">
              {formatElapsedTime(run.started_at, run.completed_at, now)}
            </span>
            {run.status === "pending" ? (
              <Button size="sm" disabled={act.isPending} onClick={() => act.mutate("start")}>
                Start
              </Button>
            ) : null}
            {run.status === "running" ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="cancel-run"
                disabled={act.isPending}
                onClick={() => act.mutate("cancel")}
              >
                <Ban /> Stop
              </Button>
            ) : null}
            {["failed", "cancelled", "rolled_back"].includes(run.status) ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="retry-run"
                disabled={retry.isPending}
                onClick={() => retry.mutate()}
              >
                <RotateCcw /> {partly ? "Try the rest again" : "Try again"}
              </Button>
            ) : null}
          </div>
        </div>
        <div
          role="progressbar"
          aria-label="Progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={run.progress_pct}
          className="h-1.5 overflow-hidden rounded-full bg-muted"
        >
          <div
            className={cn(
              "h-full rounded-full transition-[width] duration-500",
              run.status === "failed" ? "bg-rose-600" : "bg-emerald-600",
            )}
            style={{ width: `${Math.max(run.progress_pct, 2)}%` }}
          />
        </div>
        {active && last ? (
          <p role="status" className="truncate text-sm text-muted-foreground">
            {last.message}
          </p>
        ) : null}
        {lost ? (
          <p role="status" className="text-xs text-amber-700 dark:text-amber-400">
            The connection was lost and is being restored. The deployment itself goes on.
          </p>
        ) : null}
        {act.error ? <Problem text={problemText(act.error)} /> : null}
        {retry.error ? <Problem text={problemText(retry.error)} /> : null}
        {active && run.agent_connected === false ? (
          <Problem text="The ForgeOps agent on your computer is not connected. Start it, and this goes on." />
        ) : null}
      </header>

      <Gates gates={run.gates ?? []} />

      <WhereItIs places={run.places ?? []} />

      {unconfirmed?.change_set_id ? (
        <Confirm
          changeSetId={unconfirmed.change_set_id}
          projectId={projectId}
          paid={unconfirmed.delivery?.kind === "opentofu"}
        />
      ) : null}

      {workedOut ? <InfrastructurePlan projectId={projectId} deployment={workedOut} /> : null}

      <ol
        className="overflow-hidden rounded-xl border border-border bg-card"
        data-testid="run-stages"
      >
        {stages.map((stage) => (
          <StageRow
            key={stage.stage_name}
            stage={stage}
            title={stageTitle(stage.stage_name, steps)}
            now={now}
            picked={picked === stage.stage_name}
            onPick={() => setPicked(picked === stage.stage_name ? null : stage.stage_name)}
          />
        ))}
      </ol>

      {typeof before === "number" && typeof after === "number" && before !== after ? (
        <p className="text-sm" data-testid="run-readiness">
          Readiness went from <strong className="tabular-nums">{before}</strong> to{" "}
          <strong className="tabular-nums">{after}</strong>.
        </p>
      ) : null}

      {repairs.length > 0 ? (
        <section aria-labelledby="repairs" className="space-y-3">
          <h2 id="repairs" className="flex items-center gap-2 text-base font-semibold">
            <Wrench className="size-4" /> What went wrong, and what I did about it
          </h2>
          <ol className="space-y-4">
            {repairs.map((repair) => (
              <li key={repair.at}>
                <EngineerSays>
                  <p className="font-medium">{repair.what_happened}</p>
                  <p className="text-muted-foreground">{repair.cause}</p>
                  {repair.changes.length > 0 ? (
                    <p>
                      Corrected:{" "}
                      {repair.changes.map((change) => (
                        <code key={change.path} className="mr-2 text-xs">
                          {change.path}
                        </code>
                      ))}
                    </p>
                  ) : null}
                  {repair.user_must.length > 0 ? (
                    <ol className="list-decimal space-y-1 pl-5">
                      {repair.user_must.map((step) => (
                        <li key={step}>{step}</li>
                      ))}
                    </ol>
                  ) : null}
                </EngineerSays>
              </li>
            ))}
          </ol>
        </section>
      ) : null}

      {run.status === "failed" ? (
        <section aria-label="The failure" className="space-y-4">
          {ended ? null : (
            <Problem
              // With several places, what happened to each of them stands above.
              text={
                ((run.places ?? []).length > 1
                  ? run.error_summary?.split("\n")[0]
                  : run.error_summary) ?? "The deployment failed, and no reason was recorded."
              }
            />
          )}
          <EngineerFix
            projectId={projectId}
            source={{ autonomous_run_id: run.id }}
            onRetry={() => retry.mutate()}
          />
        </section>
      ) : null}

      {run.status === "succeeded" ? (
        <p className="text-sm">
          <Link href="/deployments" className="font-medium underline underline-offset-4">
            Everything that runs
          </Link>{" "}
          shows how it is doing from now on, and lets you change it, pause it or go back.
        </p>
      ) : null}
      {run.status === "succeeded" && mine.length > 0 ? (
        <EngineerSays>
          <p className="font-medium">Left for you:</p>
          <ul className="list-disc space-y-1 pl-5">
            {mine.map((step) => (
              <li key={step.title}>
                <span className="font-medium">{step.title}.</span> {step.what_happens}
              </li>
            ))}
          </ul>
        </EngineerSays>
      ) : null}

      <RunLog
        lines={log}
        titleOf={(stage) => stageTitle(stage, steps)}
        stage={picked}
        onStage={setPicked}
      />
    </div>
  );
}

function StageRow({
  stage,
  title,
  now,
  picked,
  onPick,
}: {
  stage: StagePublicResponse;
  title: string;
  now: number;
  picked: boolean;
  onPick: () => void;
}) {
  const links = stageLinks(stage);
  return (
    <li
      data-testid={`stage-${stage.stage_name}`}
      data-status={stage.status}
      className={cn("border-b border-border last:border-b-0", picked && "bg-muted/40")}
    >
      <div className="flex items-start gap-3 px-5 py-3.5">
        <StageIcon status={stage.status} />
        <div className="min-w-0 flex-1 space-y-1">
          <button
            type="button"
            aria-pressed={picked}
            title="Show only the log of this step"
            onClick={onPick}
            className={cn(
              "text-left text-sm font-medium underline-offset-4 hover:underline",
              stage.status === "pending" && "text-muted-foreground",
            )}
          >
            {title}
          </button>
          {stage.status === "failed" && stage.error_message ? (
            <p className="whitespace-pre-wrap break-words text-sm text-rose-700 dark:text-rose-400">
              {stage.error_message.slice(0, 1200)}
            </p>
          ) : null}
          {links.length > 0 ? (
            <p className="flex flex-wrap gap-4 text-sm">
              {links.map((link) => (
                <a
                  key={link.href}
                  href={link.href}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-medium underline underline-offset-4"
                >
                  {link.label} <ExternalLink className="size-3.5" />
                </a>
              ))}
            </p>
          ) : null}
        </div>
        <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
          {stage.status === "pending"
            ? ""
            : formatElapsedTime(stage.started_at, stage.completed_at, now)}
        </span>
      </div>
    </li>
  );
}

function StageIcon({ status }: { status: StagePublicResponse["status"] }) {
  const look = "mt-0.5 size-4 shrink-0";
  if (status === "succeeded") {
    return <CircleCheck className={cn(look, "text-emerald-600")} aria-label="Done" />;
  }
  if (status === "failed")
    return <CircleX className={cn(look, "text-rose-600")} aria-label="Failed" />;
  if (status === "running" || status === "cancelling") {
    return <Loader2 className={cn(look, "animate-spin text-sky-600")} aria-label="In progress" />;
  }
  if (status === "cancelled" || status === "skipped") {
    return <Ban className={cn(look, "text-muted-foreground")} aria-label="Not done" />;
  }
  return <Circle className={cn(look, "text-muted-foreground/50")} aria-label="Not started" />;
}
