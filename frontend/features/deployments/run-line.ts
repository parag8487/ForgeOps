// SPDX-License-Identifier: Apache-2.0

import type {
  LineLoopState,
  LineNodeDef,
  LineNodeState,
  LineStatus,
} from "@/components/forge/DeployLine";
import { destinationKeyOfKind, destinationLabelOf } from "@/components/forge/ProjectMap";
import type { Diagnosis } from "@/features/engineer/types";
import {
  formatElapsedTime,
  stageTitle,
  type AutonomousRunPublicResponse,
  type StagePublicResponse,
} from "./run-types";

export function toLineStatus(status: StagePublicResponse["status"]): LineStatus {
  if (status === "succeeded") return "done";
  if (status === "failed") return "bad";
  if (status === "running" || status === "cancelling") return "run";
  if (status === "waiting") return "ask";
  return "wait";
}

export function shortStageLabel(stageName: string, title: string): string {
  const known: Record<string, string> = {
    G1_blueprint: "Read",
    G2_artifact: "Files",
    G3_consistency: "Checks",
    G4_build: "Build",
    G5_apply: "Apply",
    G6_workload: "Workload",
    G7_verification: "Verify",
    github_release: "GitHub",
    vercel_deploy: "Vercel",
  };
  if (known[stageName]) return known[stageName];
  return title.length <= 16 ? title : title.slice(0, 14) + "…";
}

/** The step Build on the line. It is a part of a delivery, so no stage has this name. */
export const BUILD = "build";

export interface RunLineModel {
  stages: StagePublicResponse[];
  trunkDefs: LineNodeDef[];
  placeDefs: LineNodeDef[];
  lineStates: Record<string, LineNodeState>;
  loopState: LineLoopState | null;
}

/**
 * Shared honest mapping from a real autonomous run (plus its recorded repairs) to DeployLine props.
 * Used identically by RunView and the Dashboard live stage.
 * Never fabricates progress percentages, steps, or repair counts.
 */
export function buildRunLineModel(
  run: AutonomousRunPublicResponse,
  repairs: readonly Diagnosis[],
  nowMs: number,
  options?: { compact?: boolean },
): RunLineModel {
  const steps = run.configuration?.plan_steps ?? [];
  const stages = [...run.stages].sort((a, b) => a.position - b.position);
  const placeStageNames = new Set((run.places ?? []).map((p) => p.stage));
  // The line ends at the places. The last look at all of them comes after that and is no step of the line. It stays in the
  // list of steps below, in the dashes under the line, and in the state of the run.
  const trunkStages = stages.filter(
    (s) => !placeStageNames.has(s.stage_name) && s.stage_name !== "G7_verification",
  );

  const trunkDefs: LineNodeDef[] = trunkStages.map((s) => ({
    id: s.stage_name,
    name: shortStageLabel(s.stage_name, stageTitle(s.stage_name, steps)),
  }));
  const placeDefs: LineNodeDef[] = (run.places ?? []).map((p) => ({
    id: p.stage,
    // The short name, as on every other page. "this computer, with Docker" would run over the edge of the card.
    name: p.kind ? destinationLabelOf(destinationKeyOfKind(p.kind)) : p.place,
  }));

  const lineStates: Record<string, LineNodeState> = {};
  for (const s of stages) {
    const st = toLineStatus(s.status);
    const elapsed =
      s.status === "pending" ? "" : formatElapsedTime(s.started_at, s.completed_at, nowMs);
    const realPct = typeof s.progress_pct === "number" && s.progress_pct > 0 ? s.progress_pct : 0;
    lineStates[s.stage_name] = {
      st,
      p: st === "done" ? 1 : st === "run" && realPct > 0 ? Math.min(1, realPct / 100) : 0,
      sub: options?.compact
        ? undefined
        : st === "run" && realPct > 0
          ? `${realPct}%`
          : st === "bad"
            ? "failed"
            : elapsed,
    };
  }

  const { build } = run;
  if (build) {
    trunkDefs.push({ id: BUILD, name: "Build" });
    const st = toLineStatus(build.status);
    const far = st === "run" ? build.progress_pct : 0;
    const time = formatElapsedTime(build.started_at, build.completed_at, nowMs);
    lineStates[BUILD] = {
      st,
      p: st === "done" ? 1 : far / 100,
      sub: options?.compact
        ? undefined
        : st === "bad"
          ? "failed"
          : st === "run" && far > 0
            ? `${far}%`
            : build.started_at
              ? time
              : "",
    };
    // What is built is not on its way yet, and its own time begins when it is.
    const place = lineStates[build.stage];
    const stage = stages.find((s) => s.stage_name === build.stage);
    if (place && stage && (st === "run" || (st === "bad" && place.st === "run")))
      lineStates[build.stage] = { st: "wait", p: 0, sub: "" };
    else if (place && stage && st === "done" && !options?.compact && place.st !== "bad")
      place.sub = formatElapsedTime(build.completed_at, stage.completed_at, nowMs);
  }

  for (const p of run.places ?? []) {
    if (!lineStates[p.stage]) {
      const st: LineStatus =
        p.state === "online" || p.state === "sent"
          ? "done"
          : p.state === "working"
            ? "run"
            : p.state === "failed"
              ? "bad"
              : "wait";
      // Progress within a place without a backing stage is unknown: glow at node with p: 0.
      lineStates[p.stage] = {
        st,
        p: st === "done" ? 1 : 0,
      };
    }
  }

  const g8 = (run.gates ?? []).find((g) => g.id === "G8");
  const loopState = computeRepairLoop(run, trunkStages, trunkDefs, repairs, g8?.status);

  return { stages, trunkDefs, placeDefs, lineStates, loopState };
}

function computeRepairLoop(
  run: AutonomousRunPublicResponse,
  trunkStages: readonly StagePublicResponse[],
  trunkDefs: readonly LineNodeDef[],
  repairs: readonly Diagnosis[],
  g8Status: string | undefined,
): LineLoopState | null {
  const runningRepair = g8Status === "running";
  // Show a loop only for a real repair recorded in plan history or while G8 is actively running.
  if ((repairs.length === 0 && !runningRepair) || trunkDefs.length < 2) {
    return null;
  }

  // Start at the trunk stage that actually failed; fall back to the failed gate id if matched.
  let fromIdx = -1;
  for (let i = trunkStages.length - 1; i >= 0; i -= 1) {
    if (trunkStages[i].status === "failed") {
      fromIdx = i;
      break;
    }
  }
  if (fromIdx < 0) {
    const failedGate = (run.gates ?? []).find((g) => g.id !== "G8" && g.status === "failed");
    if (failedGate) {
      fromIdx = trunkStages.findIndex((s) => s.gate_id === failedGate.id);
    }
  }
  const atBuild = fromIdx < 0 && run.build?.status === "failed";
  // If we cannot identify which trunk stage failed, do not guess an arbitrary node.
  if (fromIdx < 0 && !atBuild) {
    return null;
  }

  const filesIdx = trunkStages.findIndex(
    (s) => s.gate_id === "G2" || s.stage_name === "G2_artifact",
  );
  const toIdx =
    filesIdx >= 0 && filesIdx !== fromIdx
      ? filesIdx
      : Math.max(0, (atBuild ? trunkStages.length : fromIdx) - 1);
  if (toIdx === fromIdx) return null;

  const text = runningRepair
    ? repairs.length > 0
      ? `Repairing (${repairs.length} done)`
      : "Repairing"
    : `${repairs.length} ${repairs.length === 1 ? "repair" : "repairs"}`;

  return {
    fromId: atBuild ? BUILD : trunkDefs[fromIdx].id,
    toId: trunkDefs[toIdx].id,
    p: runningRepair ? 0 : 1,
    text,
  };
}
