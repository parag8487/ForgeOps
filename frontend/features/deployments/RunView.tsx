// SPDX-License-Identifier: Apache-2.0
"use client";

import { BackLink } from "@/components/ui/page";
import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, ExternalLink, RotateCcw, Wrench } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DeployLine, type ForgeLight } from "@/components/forge/DeployLine";
import { ForgeSurface, type ForgeSurfaceHandle } from "@/components/forge/ForgeSurface";
import { StageFooter, type StageDash } from "@/components/forge/StageFooter";
import { useRunSignalStore } from "@/components/forge/RunSignal";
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
import { buildRunLineModel, toLineStatus } from "./run-line";
import {
  formatElapsedTime,
  isActive,
  type RunLogLine,
  stageLinks,
  stageTitle,
  type AutonomousRunPublicResponse,
} from "./run-types";

const STATUS: Record<
  string,
  { label: string; variant: "outline" | "success" | "destructive" | "warning" | "hot" }
> = {
  pending: { label: "Waiting to start", variant: "outline" },
  running: { label: "Running", variant: "hot" },
  cancelling: { label: "Stopping", variant: "warning" },
  cancelled: { label: "Stopped by you", variant: "outline" },
  succeeded: { label: "Deployed", variant: "success" },
  failed: { label: "Failed", variant: "destructive" },
  rolled_back: { label: "Taken back", variant: "outline" },
};

/** One automatic deployment presented on the Hot Metal stage, with real stages, places, gates, and logs. */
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
  lost: boolean;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const lightsRef = useRef<() => ForgeLight[]>(() => []);
  const forgeRef = useRef<ForgeSurfaceHandle | null>(null);
  const setRunSignal = useRunSignalStore((s) => s.set);
  const clearRunSignal = useRunSignalStore((s) => s.clear);
  const prevStatusRef = useRef(run.status);

  const stages = useMemo(
    () => [...run.stages].sort((a, b) => a.position - b.position),
    [run.stages],
  );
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

  useEffect(() => {
    const mood =
      run.status === "running"
        ? "hot"
        : run.status === "failed"
          ? "bad"
          : run.status === "succeeded"
            ? "done"
            : "idle";
    setRunSignal(mood, run.progress_pct);
    if (prevStatusRef.current === "running" && run.status === "succeeded") {
      forgeRef.current?.finish();
    }
    prevStatusRef.current = run.status;
    return () => clearRunSignal();
  }, [run.status, run.progress_pct, setRunSignal, clearRunSignal]);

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

  // Build nodes, states, and optional repair loop from the shared honest run-line model.
  const { trunkDefs, placeDefs, lineStates, loopState } = useMemo(
    () => buildRunLineModel(run, repairs, now),
    [run, repairs, now],
  );

  const dashes: StageDash[] = stages.map((s) => ({
    id: s.stage_name,
    label: stageTitle(s.stage_name, steps),
    status: toLineStatus(s.status),
  }));

  const stepByDelta = (delta: -1 | 1) => {
    if (dashes.length === 0) return;
    const idx = picked ? dashes.findIndex((d) => d.id === picked) : -1;
    if (idx === -1) {
      setPicked(delta > 0 ? dashes[0].id : dashes[dashes.length - 1].id);
      return;
    }
    const next = Math.max(0, Math.min(dashes.length - 1, idx + delta));
    setPicked(dashes[next].id);
  };

  const triggerApprove = () => {
    const btn = document.querySelector<HTMLButtonElement>(
      "[data-testid='approve-change-set'], [data-testid='agree-to-plan']",
    );
    btn?.click();
  };

  // Arrow keys step through stages; A triggers the waiting approval/confirmation control.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (target && /INPUT|TEXTAREA|SELECT/.test(target.tagName)) return;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        stepByDelta(-1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        stepByDelta(1);
      } else if ((e.key === "a" || e.key === "A") && (unconfirmed || workedOut)) {
        e.preventDefault();
        triggerApprove();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const selectedStage = picked ? (stages.find((s) => s.stage_name === picked) ?? null) : null;

  return (
    <div data-testid="run-view">
      <div>
        <BackLink href={`/projects/${projectId}`} label={projectName} />
      </div>

      <section className="stage mb-10">
        <ForgeSurface ref={forgeRef} lightsRef={lightsRef} active={active} />
        <div className="flex flex-wrap items-start justify-between gap-4 px-7 pt-6">
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="fg-page-title text-stage-ink">Deploying {projectName}</h1>
              <Badge
                variant={status.variant}
                data-testid="run-status"
                className={
                  status.variant === "hot"
                    ? "border-hot/70 bg-hot/15 text-hot"
                    : status.variant === "destructive"
                      ? "border-stage-bad/70 bg-stage-bad/15 text-stage-bad"
                      : "border-steel-0 bg-stage-2 text-stage-ink"
                }
              >
                {status.label}
              </Badge>
              {run.attempt_number > 1 ? (
                <span className="text-xs text-stage-ink-2">Attempt {run.attempt_number}</span>
              ) : null}
            </div>
            {active && last ? (
              <p role="status" className="max-w-2xl truncate text-sm text-stage-ink-2">
                {last.message}
              </p>
            ) : null}
          </div>

          <div className="flex items-center gap-3">
            <span
              className="fg-mono text-lg text-stage-ink tabular-nums"
              title="How long it has been running"
            >
              {formatElapsedTime(run.started_at, run.completed_at, now)}
            </span>
            {run.status === "pending" ? (
              <Button
                size="sm"
                className="border-steel-0 bg-stage-2 text-stage-ink hover:bg-steel-0/40"
                disabled={act.isPending}
                onClick={() => act.mutate("start")}
              >
                Start
              </Button>
            ) : null}
            {run.status === "running" ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="cancel-run"
                className="border-steel-0 text-stage-ink hover:bg-stage-2"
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
                className="border-steel-0 text-stage-ink hover:bg-stage-2"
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
          className="sr-only"
        />

        <div className="px-2 pt-2">
          <DeployLine
            steps={trunkDefs}
            places={placeDefs}
            states={lineStates}
            loop={loopState}
            selectedId={picked}
            onPick={(id) => setPicked(picked === id ? null : id)}
            onLightsRef={lightsRef}
          />
        </div>

        <StageFooter
          dashes={dashes}
          selectedId={picked}
          onSelect={(id) => setPicked(picked === id ? null : id)}
          onStep={stepByDelta}
          canApprove={Boolean(unconfirmed || workedOut)}
          onApprove={unconfirmed || workedOut ? triggerApprove : undefined}
        />
      </section>

      {lost ? (
        <p role="status" className="text-sm text-ink-2">
          The connection was lost and is being restored. The deployment itself goes on.
        </p>
      ) : null}
      {act.error ? <Problem text={problemText(act.error)} /> : null}
      {retry.error ? <Problem text={problemText(retry.error)} /> : null}
      {active && run.agent_connected === false ? (
        <Problem text="The ForgeOps agent on your computer is not connected. Start it, and this goes on." />
      ) : null}

      {unconfirmed?.change_set_id ? (
        <Confirm
          changeSetId={unconfirmed.change_set_id}
          projectId={projectId}
          paid={unconfirmed.delivery?.kind === "opentofu"}
        />
      ) : null}

      {workedOut ? <InfrastructurePlan projectId={projectId} deployment={workedOut} /> : null}

      <div className="fg-split">
        <div className="min-w-0 space-y-10">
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
          {run.status === "failed" ? (
            <section aria-label="The failure" className="space-y-4">
              {ended ? null : (
                <Problem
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

          {repairs.length > 0 ? (
            <section aria-labelledby="repairs" className="space-y-3">
              <h2 id="repairs" className="fg-h2 flex items-center gap-2">
                <Wrench className="size-4" /> What went wrong, and what I did about it
              </h2>
              <ol className="space-y-4">
                {repairs.map((repair) => (
                  <li key={repair.at}>
                    <EngineerSays>
                      <p className="font-medium">{repair.what_happened}</p>
                      <p className="text-ink-2">{repair.cause}</p>
                      {repair.changes.length > 0 ? (
                        <p>
                          Corrected:{" "}
                          {repair.changes.map((change) => (
                            <code key={change.path} className="mr-2 fg-mono">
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

          {selectedStage ? (
            <div className="fg-reveal space-y-3 border-t border-rule pt-4">
              <div className="flex items-baseline justify-between gap-3">
                <h2 className="fg-h2">{stageTitle(selectedStage.stage_name, steps)}</h2>
                <button
                  type="button"
                  onClick={() => setPicked(null)}
                  className="text-xs text-ink-2 underline underline-offset-4 hover:text-ink"
                >
                  Show every step
                </button>
              </div>
              <p className="text-sm text-ink-2">
                Status: {selectedStage.status}
                {selectedStage.started_at
                  ? ` · ${formatElapsedTime(selectedStage.started_at, selectedStage.completed_at, now)}`
                  : ""}
              </p>
              {selectedStage.error_message ? (
                <p className="whitespace-pre-wrap break-words text-sm text-bad">
                  {selectedStage.error_message.slice(0, 1200)}
                </p>
              ) : null}
            </div>
          ) : null}

          <RunLog
            lines={log}
            titleOf={(stage) => stageTitle(stage, steps)}
            stage={picked}
            onStage={setPicked}
          />
        </div>

        <aside aria-label="The run at a glance" className="min-w-0 space-y-10">
          <WhereItIs places={run.places ?? []} />
          <section aria-labelledby="run-steps" className="space-y-3">
            <h2 id="run-steps" className="fg-h2">
              Steps
            </h2>
            <ol className="divide-y divide-rule border-t border-rule" data-testid="run-stages">
              {stages.map((stage) => {
                const links = stageLinks(stage);
                const title = stageTitle(stage.stage_name, steps);
                const isPicked = picked === stage.stage_name;
                const statusColor =
                  stage.status === "failed"
                    ? "bg-bad"
                    : stage.status === "running" || stage.status === "cancelling"
                      ? "bg-hot"
                      : stage.status === "succeeded"
                        ? "bg-ink"
                        : "bg-rule-2";
                return (
                  <li
                    key={stage.stage_name}
                    data-testid={`stage-${stage.stage_name}`}
                    data-status={stage.status}
                    className={isPicked ? "bg-sunk/60 px-3 -mx-3 rounded-lg" : undefined}
                  >
                    <div className="flex items-start gap-3 py-3.5">
                      <span
                        aria-hidden
                        className={`mt-1.5 size-2 shrink-0 rounded-full ${statusColor}`}
                      />
                      <div className="min-w-0 flex-1 space-y-1">
                        <button
                          type="button"
                          aria-pressed={isPicked}
                          title="Show only the log of this step"
                          onClick={() => setPicked(isPicked ? null : stage.stage_name)}
                          className={`text-left text-sm font-medium underline-offset-4 hover:underline ${
                            stage.status === "pending" ? "text-ink-2" : "text-ink"
                          }`}
                        >
                          {title}
                        </button>
                        {stage.status === "failed" && stage.error_message ? (
                          <p className="whitespace-pre-wrap break-words text-sm text-bad">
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
                      <span className="fg-mono shrink-0 text-ink-2 tabular-nums">
                        {stage.status === "pending"
                          ? ""
                          : formatElapsedTime(stage.started_at, stage.completed_at, now)}
                      </span>
                    </div>
                  </li>
                );
              })}
            </ol>

            {typeof before === "number" && typeof after === "number" && before !== after ? (
              <p className="text-sm" data-testid="run-readiness">
                Readiness went from <strong className="tabular-nums">{before}</strong> to{" "}
                <strong className="tabular-nums">{after}</strong>.
              </p>
            ) : null}
          </section>
          {(run.gates ?? []).length > 0 ? (
            <section aria-labelledby="run-gates-title" className="space-y-3">
              <h2 id="run-gates-title" className="fg-h2">
                Gates
              </h2>
              <Gates gates={run.gates ?? []} />
            </section>
          ) : null}
        </aside>
      </div>
    </div>
  );
}
