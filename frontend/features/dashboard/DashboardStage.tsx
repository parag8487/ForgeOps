// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import {
  DeployLine,
  type ForgeLight,
  type LineLoopState,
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
import { useForgeMoments } from "@/components/forge/use-forge-moments";
import type { Place } from "@/features/deployments/Everywhere";
import { buildRunLineModel } from "@/features/deployments/run-line";
import {
  formatElapsedTime,
  isActive,
  stageTitle,
  type AutonomousRunPublicResponse,
} from "@/features/deployments/run-types";
import { NOT_ENDED, stateOf } from "@/features/deployments/states";
import { isDiagnosis, type Plan } from "@/features/engineer/types";
import { useCurrentRun } from "@/features/live/useCurrentRun";
import { useRunSignalOf } from "@/features/live/useRunSignalOf";
import { api, queryKeys } from "@/lib/api";
import { ago } from "@/lib/when";

interface Shown {
  /** What it is about: another one is another drawing. */
  about: string;
  source: "run" | "deployment";
  name: string;
  words: string;
  href: string;
  steps: LineNodeDef[];
  places: LineNodeDef[];
  after?: LineNodeDef[];
  states: Record<string, LineNodeState>;
  loop: LineLoopState | null;
  active: boolean;
  finished: boolean;
  since: string | null;
  until: string | null;
}

/**
 * A deployment that somebody started by hand. Its steps are the states the server keeps of it, in the order it goes
 * through them: worked out (only in a cloud account), allowed, delivered. Nothing says how far a step is, so no figure
 * is shown. Of one that failed it is not known at which of them, so it gets no steps at all.
 */
export function lineOfPlace(place: Place): Pick<Shown, "steps" | "places" | "states"> {
  const newest = place.newest ?? place.running;
  const status = newest?.status ?? "";
  const kind = newest?.kind ?? "";
  const target = kind ? destinationKeyOfKind(kind) : destinationKeyOf(place);
  const places = [{ id: target, name: destinationLabelOf(target) }];
  const order = [
    ...(target === "aws" ? [{ id: "plan", name: "Plan" }] : []),
    { id: "allowed", name: "Allowed" },
    { id: "deliver", name: "Deliver" },
  ];
  const at: Record<string, { id: string; st: LineStatus }> = {
    planning: { id: "plan", st: "run" },
    planned: { id: "allowed", st: "ask" },
    pending_approval: { id: "allowed", st: "ask" },
    applying: { id: "deliver", st: "run" },
  };
  const here = at[status];
  const index = here ? order.findIndex((one) => one.id === here.id) : -1;
  if (status === "applied" || index >= 0) {
    const states: Record<string, LineNodeState> = {};
    order.forEach((one, i) => {
      const done = status === "applied" || i < index;
      states[one.id] = done ? { st: "done", p: 1 } : { st: i === index ? here.st : "wait", p: 0 };
    });
    states[target] = status === "applied" ? { st: "done", p: 1 } : { st: "wait", p: 0 };
    return { steps: order, places, states };
  }
  const bad: LineNodeState = { st: "bad", p: 0 };
  const failed = status === "failed" || status === "degraded";
  return {
    steps: [{ id: "project", name: place.project }],
    places,
    states: { project: { st: "wait", p: 0 }, [target]: failed ? bad : { st: "wait", p: 0 } },
  };
}

function wordsOfRun(run: AutonomousRunPublicResponse): string {
  if (!isActive(run.status)) {
    return run.status === "succeeded"
      ? "Deployed"
      : run.status === "failed"
        ? "Failed"
        : run.status.replaceAll("_", " ");
  }
  const steps = run.configuration?.plan_steps ?? [];
  const now = run.stages.find((one) => one.status === "running")?.stage_name ?? run.current_stage;
  return `${now ? stageTitle(now, steps) : "Automatic run"} · ${run.progress_pct}%`;
}

/** Once in a visit the light goes over the stage, as when a lamp is switched on. */
let lit = false;

/**
 * What is being deployed now, on every visit and not only when a message about it arrives. An automatic run is drawn with
 * the stages, places and figures it really has; anything else with the states the server keeps.
 */
export function DashboardStage({ onlyWhileActive = false }: { onlyWhileActive?: boolean }) {
  const stageRef = useRef<HTMLElement | null>(null);
  const lightsRef = useRef<() => ForgeLight[]>(() => []);
  const forgeRef = useRef<ForgeSurfaceHandle | null>(null);
  const { run, place, overview } = useCurrentRun();
  const seen = overview.data;
  const projectName = run
    ? [...(seen?.runs ?? []), ...(seen?.places ?? [])].find(
        (one) => one.project_id === run.project_id,
      )?.project
    : undefined;
  useRunSignalOf(run, place);

  const planId = run?.configuration?.plan_id;
  const plan = useQuery({
    queryKey: [...queryKeys.plans.all, "one", planId],
    queryFn: () => api.get<Plan>(`/plans/${planId}`),
    enabled: Boolean(planId),
    retry: false,
  });
  const history = plan.data?.history;

  const shown = useMemo<Shown | null>(() => {
    if (run) {
      const found = (history ?? [])
        .filter(isDiagnosis)
        .filter((entry) => entry.source?.autonomous_run_id === run.id);
      const ended = run.status === "failed" && found.length > 0 && !found.at(-1)?.corrected_by;
      const model = buildRunLineModel(run, ended ? found.slice(0, -1) : found, 0, {
        compact: true,
      });
      return {
        about: run.id,
        source: "run",
        name: projectName ?? "Automatic run",
        words: wordsOfRun(run),
        href: `/projects/${run.project_id}/autonomous-deploy/${run.id}`,
        steps: model.trunkDefs,
        places: model.placeDefs,
        after: model.afterDefs,
        states: model.lineStates,
        loop: model.loopState,
        active: isActive(run.status),
        finished: run.status === "succeeded",
        since: run.started_at ?? run.created_at ?? null,
        until: run.completed_at ?? null,
      };
    }
    if (!place) return null;
    const newest = place.newest ?? place.running;
    const status = newest?.status ?? "";
    return {
      about: newest?.id ?? place.project_id,
      source: "deployment",
      name: place.project,
      words: `${place.environment}: ${stateOf(status, false).label}`,
      href: newest
        ? `/projects/${place.project_id}/deployments/${newest.id}`
        : `/projects/${place.project_id}`,
      ...lineOfPlace(place),
      loop: null,
      active: NOT_ENDED.includes(status),
      finished: status === "applied",
      since: newest?.created_at ?? null,
      until: newest?.completed_at ?? null,
    };
  }, [run, place, history, projectName]);

  const placeIds = useMemo(() => (shown?.places ?? []).map((one) => one.id), [shown?.places]);
  useForgeMoments(
    stageRef,
    forgeRef,
    shown?.about ?? "",
    shown?.states ?? {},
    placeIds,
    shown?.finished ?? false,
  );
  useEffect(() => {
    if (lit || !shown) return;
    lit = true;
    forgeRef.current?.finish();
  }, [shown]);

  if (onlyWhileActive && !shown?.active) return null;
  return (
    <section
      ref={stageRef}
      className="stage fg-slab"
      data-testid="dashboard-stage"
      data-source={shown?.source ?? "deployment"}
    >
      <ForgeSurface ref={forgeRef} lightsRef={lightsRef} active={shown?.active ?? false} />
      <div className="fg-stage-head">
        <div className="min-w-0">
          <h2>
            <Link
              href={shown?.href ?? "/deploy"}
              className="no-underline after:absolute after:inset-0 after:z-[1] focus-visible:outline-none"
            >
              {shown?.name ?? "Ready to deploy"}
            </Link>
          </h2>
          <p className="fg-now" aria-live="polite">
            {shown?.words ?? "No deployment has run yet."}
          </p>
        </div>
        {shown?.since ? (
          <Clock active={shown.active} since={shown.since} until={shown.until} />
        ) : null}
      </div>
      {shown ? (
        <DeployLine
          key={shown.about}
          steps={shown.steps}
          places={shown.places}
          after={shown.after}
          states={shown.states}
          loop={shown.loop}
          compact
          onLightsRef={lightsRef}
          ariaLabel={`Steps and places of ${shown.name}`}
        />
      ) : (
        <p className="px-7 pb-7 pt-3 text-sm text-stage-ink-2">
          Start a deployment and its stages appear here as it runs.
        </p>
      )}
    </section>
  );
}

/** How long it has been going on, or when it ended. */
function Clock({ active, since, until }: { active: boolean; since: string; until: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return (
    <span className="fg-clock" title={active ? "How long it has been going on" : "When it ended"}>
      {active ? formatElapsedTime(since, null, now) : ago(until ?? since)}
    </span>
  );
}
