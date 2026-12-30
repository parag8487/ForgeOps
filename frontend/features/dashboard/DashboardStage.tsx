// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useRef } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import {
  DeployLine,
  type ForgeLight,
  type LineNodeDef,
  type LineNodeState,
  type LineStatus,
} from "@/components/forge/DeployLine";
import { ForgeSurface, type ForgeSurfaceHandle } from "@/components/forge/ForgeSurface";
import {
  destinationKeyOf,
  destinationKeyOfKind,
  destinationLabelOf,
} from "@/components/forge/ProjectMap";
import { useRunSignalStore } from "@/components/forge/RunSignal";
import type { Place } from "@/features/deployments/Everywhere";
import { buildRunLineModel } from "@/features/deployments/run-line";
import { isActive, type AutonomousRunPublicResponse } from "@/features/deployments/run-types";
import { NOT_ENDED, stateOf } from "@/features/deployments/states";
import { isDiagnosis, type Plan } from "@/features/engineer/types";
import { useLiveRunsStore } from "@/features/live/live-runs-store";
import { ago } from "@/lib/when";

interface PlaceSummaryLine {
  steps: LineNodeDef[];
  places: LineNodeDef[];
  states: Record<string, LineNodeState>;
  active: boolean;
  headline: string;
  href: string;
}

/**
 * When no automatic run is known, render only what GET /deployments really reports:
 * the project node and its place node with its real state word. Never invents steps or percentages.
 */
function summaryLineForPlace(place: Place | null): PlaceSummaryLine {
  if (!place) {
    return {
      steps: [],
      places: [],
      states: {},
      active: false,
      headline: "No deployment has run yet.",
      href: "/deploy",
    };
  }
  const latest = place.newest ?? place.running;
  const status = latest?.status ?? "";
  const destKey = latest?.kind ? destinationKeyOfKind(latest.kind) : destinationKeyOf(place);
  const destName = destinationLabelOf(destKey);
  const active = NOT_ENDED.includes(status);
  const failed = status === "failed" || status === "degraded";
  const waiting = status === "planned" || status === "pending_approval";
  const done = status === "applied";

  const nodeState: LineStatus = done
    ? "done"
    : waiting
      ? "ask"
      : failed
        ? "bad"
        : active
          ? "run"
          : "wait";

  const label = stateOf(status, false).label;
  const href = latest
    ? `/projects/${place.project_id}/deployments/${latest.id}`
    : `/projects/${place.project_id}`;

  return {
    steps: [{ id: "project", name: place.project }],
    places: [{ id: destKey, name: destName }],
    states: {
      project: {
        st: done ? "done" : active ? "run" : waiting ? "ask" : failed ? "bad" : "wait",
        p: done ? 1 : 0,
      },
      [destKey]: { st: nodeState, p: done ? 1 : 0 },
    },
    active,
    headline: `${place.environment}: ${label}`,
    href,
  };
}

/**
 * Dashboard dark stage.
 * When `/live` has announced a real automatic run, loads that run and draws its exact stages,
 * places, loop, and progress using the same helper as RunView.
 * Otherwise draws only the project and place reported by GET /deployments, without invented steps.
 */
export function DashboardStage({
  featuredPlace,
  projectNames,
}: {
  featuredPlace: Place | null;
  projectNames: ReadonlyMap<string, string>;
}) {
  const lightsRef = useRef<() => ForgeLight[]>(() => []);
  const forgeRef = useRef<ForgeSurfaceHandle | null>(null);
  const setRunSignal = useRunSignalStore((s) => s.set);
  const clearRunSignal = useRunSignalStore((s) => s.clear);
  const liveRunRef = useLiveRunsStore((s) => s.latest);

  const liveRun = useQuery({
    queryKey: queryKeys.runs.one(liveRunRef?.projectId ?? "", liveRunRef?.runId ?? ""),
    queryFn: () =>
      api.get<AutonomousRunPublicResponse>(
        `/projects/${liveRunRef!.projectId}/autonomous-deploy/${liveRunRef!.runId}`,
      ),
    enabled: Boolean(liveRunRef),
    retry: false,
  });

  const planId = liveRun.data?.configuration?.plan_id;
  const livePlan = useQuery({
    queryKey: [...queryKeys.plans.all, "one", planId],
    queryFn: () => api.get<Plan>(`/plans/${planId}`),
    enabled: Boolean(planId),
    retry: false,
  });

  // A run that has ended makes room for whatever is on its way now.
  const elsewhere = NOT_ENDED.includes(featuredPlace?.newest?.status ?? "");
  const known = liveRun.data ?? null;
  const realRun = known && (isActive(known.status) || !elsewhere) ? known : null;
  const repairs = useMemo(() => {
    if (!realRun) return [];
    const found = (livePlan.data?.history ?? [])
      .filter(isDiagnosis)
      .filter((entry) => entry.source?.autonomous_run_id === realRun.id);
    const ended = realRun.status === "failed" && found.length > 0 && !found.at(-1)?.corrected_by;
    return ended ? found.slice(0, -1) : found;
  }, [realRun, livePlan.data?.history]);

  const runModel = useMemo(
    () => (realRun ? buildRunLineModel(realRun, repairs, 0, { compact: true }) : null),
    [realRun, repairs],
  );

  const fallback = useMemo(() => summaryLineForPlace(featuredPlace), [featuredPlace]);

  useEffect(() => {
    if (realRun) {
      const mood =
        realRun.status === "running"
          ? "hot"
          : realRun.status === "failed"
            ? "bad"
            : realRun.status === "succeeded"
              ? "done"
              : "idle";
      setRunSignal(mood, realRun.progress_pct);
      return;
    }
    if (!featuredPlace) {
      clearRunSignal();
      return;
    }
    const status = (featuredPlace.newest ?? featuredPlace.running)?.status ?? "";
    if (status === "planned" || status === "pending_approval") {
      setRunSignal("ask", 0);
    } else if (NOT_ENDED.includes(status)) {
      setRunSignal("hot", 0);
    } else if (status === "failed" || status === "degraded") {
      setRunSignal("bad", 0);
    } else if (status === "applied") {
      setRunSignal("done", 100);
    } else {
      clearRunSignal();
    }
  }, [realRun, featuredPlace, setRunSignal, clearRunSignal]);

  if (realRun && runModel) {
    const projectName = projectNames.get(realRun.project_id) ?? "Automatic run";
    const active = isActive(realRun.status);
    const when = realRun.completed_at ?? realRun.started_at ?? realRun.created_at;
    return (
      <section className="stage" data-testid="dashboard-stage" data-source="run">
        <ForgeSurface ref={forgeRef} lightsRef={lightsRef} active={active} />
        <div className="flex flex-wrap items-start justify-between gap-4 px-7 pt-6">
          <div className="min-w-0">
            <h2 className="text-[1.4rem] font-medium tracking-[-0.03em] text-stage-ink">
              <Link
                href={`/projects/${realRun.project_id}/autonomous-deploy/${realRun.id}`}
                className="no-underline after:absolute after:inset-0 after:z-[1] focus-visible:outline-none"
              >
                {projectName}
              </Link>
            </h2>
            <p className="mt-1 text-sm text-stage-ink-2">
              {active
                ? `Automatic run · ${realRun.progress_pct}%`
                : realRun.status === "succeeded"
                  ? "Deployed"
                  : realRun.status === "failed"
                    ? "Failed"
                    : realRun.status.replaceAll("_", " ")}
            </p>
          </div>
          {when ? <span className="fg-mono text-stage-ink-2">{ago(when)}</span> : null}
        </div>
        <div className="px-2 pb-2 pt-1">
          <DeployLine
            steps={runModel.trunkDefs}
            places={runModel.placeDefs}
            states={runModel.lineStates}
            loop={runModel.loopState}
            compact
            onLightsRef={lightsRef}
            ariaLabel={`Stages and places of ${projectName}`}
          />
        </div>
      </section>
    );
  }

  return (
    <section className="stage" data-testid="dashboard-stage" data-source="deployment">
      <ForgeSurface ref={forgeRef} lightsRef={lightsRef} active={fallback.active} />
      <div className="flex flex-wrap items-start justify-between gap-4 px-7 pt-6">
        <div className="min-w-0">
          <h2 className="text-[1.4rem] font-medium tracking-[-0.03em] text-stage-ink">
            <Link
              href={fallback.href}
              className="no-underline after:absolute after:inset-0 after:z-[1] focus-visible:outline-none"
            >
              {featuredPlace ? featuredPlace.project : "Ready to deploy"}
            </Link>
          </h2>
          <p className="mt-1 text-sm text-stage-ink-2">{fallback.headline}</p>
        </div>
        {featuredPlace?.newest?.created_at ? (
          <span className="fg-mono text-stage-ink-2">
            {ago(featuredPlace.newest.completed_at ?? featuredPlace.newest.created_at)}
          </span>
        ) : null}
      </div>
      {fallback.steps.length > 0 ? (
        <div className="px-2 pb-2 pt-1">
          <DeployLine
            steps={fallback.steps}
            places={fallback.places}
            states={fallback.states}
            compact
            onLightsRef={lightsRef}
            ariaLabel={
              featuredPlace ? `Status of ${featuredPlace.project}` : "Deployment destination"
            }
          />
        </div>
      ) : (
        <div className="px-7 pb-6 pt-3">
          <p className="text-sm text-stage-ink-2">
            Start a deployment and its stages appear here as it runs.
          </p>
        </div>
      )}
    </section>
  );
}
