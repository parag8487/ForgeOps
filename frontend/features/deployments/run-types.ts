// SPDX-License-Identifier: Apache-2.0

/** An automatic deployment as `GET /projects/{id}/autonomous-deploy/{run}` returns it. */

export type StageStatus =
  | "pending"
  | "waiting"
  | "running"
  | "cancelling"
  | "cancelled"
  | "succeeded"
  | "failed"
  | "skipped"
  | "rolled_back";

export type AutonomousRunStatus =
  "pending" | "running" | "cancelling" | "cancelled" | "succeeded" | "failed" | "rolled_back";

/** Whether anything may still happen in a run. */
export function isActive(status: AutonomousRunStatus | undefined): boolean {
  return status === "pending" || status === "running" || status === "cancelling";
}

export interface RunLogLine {
  log_seq: number;
  stage_name: string;
  level: string;
  message: string;
  created_at?: string | null;
}

export interface StagePublicResponse {
  id: string;
  run_id: string;
  stage_name: string;
  gate_id?: string | null;
  position: number;
  status: StageStatus;
  progress_pct: number;
  started_at?: string | null;
  completed_at?: string | null;
  error_message?: string | null;
  stage_metadata?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
  created_at?: string | null;
}

export interface ReadinessCheckpoint {
  id: string;
  checkpoint_type: string;
  score: number | null;
  max_score: number;
  score_delta?: number | null;
  assessment_error?: string | null;
}

export interface PlannedStep {
  kind: string;
  title: string;
  what_happens?: string;
  files?: string[];
  needs?: string[];
}

export interface Gate {
  id: string;
  name: string;
  what: string;
  status: "pending" | "running" | "succeeded" | "failed" | "skipped";
  note: string;
}

export interface DeliveredPlace {
  stage: string;
  kind: string;
  place: string;
  title: string;
  state: "waiting" | "working" | "online" | "sent" | "failed" | "stopped" | "skipped";
  links: { label: string; url: string }[];
  error: string;
}

export interface RunBuild {
  /** The stage it is a part of. */
  stage: string;
  status: "pending" | "running" | "succeeded" | "failed" | "cancelled";
  progress_pct: number;
  started_at: string | null;
  completed_at: string | null;
}

export interface AutonomousRunPublicResponse {
  id: string;
  project_id: string;
  parent_run_id?: string | null;
  attempt_number: number;
  status: AutonomousRunStatus;
  strategy: string;
  configuration?: Record<string, unknown> & { plan_id?: string; plan_steps?: PlannedStep[] };
  progress_pct: number;
  current_stage?: string | null;
  error_summary?: string | null;
  primary_error?: Record<string, unknown> | null;
  created_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  stages: StagePublicResponse[];
  agent_connected?: boolean | null;
  /** Every place it goes to, with how far it is there and its links. */
  places?: DeliveredPlace[];
  /** The build on the user's computer, which is a part of the first delivery that builds something. */
  build?: RunBuild | null;
  /** G1 to G8 with what each is doing. */
  gates?: Gate[];
  initial_readiness?: ReadinessCheckpoint | null;
  post_generation_readiness?: ReadinessCheckpoint | null;
}

export function formatElapsedTime(
  startedAt?: string | null,
  completedAt?: string | null,
  nowMs: number = Date.now(),
): string {
  const start = startedAt ? new Date(startedAt).getTime() : NaN;
  if (Number.isNaN(start)) return "";
  const end = completedAt ? new Date(completedAt).getTime() : nowMs;
  const seconds = Math.max(0, Math.floor(((Number.isNaN(end) ? nowMs : end) - start) / 1000));
  if (seconds < 1) return "under a second";
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

/** What a stage is, in words. A delivery stage has the name of the step of the plan it carries out. */
export function stageTitle(name: string, steps: readonly PlannedStep[] = []): string {
  const delivery = /^deliver_(\d+)$/.exec(name);
  if (delivery) return steps[Number(delivery[1]) - 1]?.title ?? `Delivery, step ${delivery[1]}`;
  const known: Record<string, string> = {
    G1_blueprint: "Read the project",
    G2_artifact: "Write the files",
    G3_consistency: "Check that everything fits together",
    github_release: "Send it to GitHub",
    vercel_deploy: "Deploy it to Vercel",
    G7_verification: "Look at whether it really runs",
    // Runs from before deployments were planned still have these.
    G4_build: "Build the image",
    G5_apply: "Start it",
    G6_workload: "Watch it come up",
  };
  return known[name] ?? name.replace(/^G\d_/, "").replaceAll("_", " ");
}

/** What a stage left behind that somebody wants to open. */
export function stageLinks(stage: StagePublicResponse): { href: string; label: string }[] {
  const outer = { ...stage.metadata, ...stage.stage_metadata };
  const inner = (outer.details as Record<string, unknown> | undefined) ?? {};
  const read = (key: string): string => {
    const value = outer[key] ?? inner[key];
    return typeof value === "string" && /^https?:\/\//.test(value) ? value : "";
  };
  const number = outer.pr_number ?? inner.pr_number;
  const links = [
    { href: read("address") || read("url") || read("deployment_url"), label: "Open it" },
    { href: read("pr_url"), label: number ? `Pull request ${number}` : "Pull request" },
    { href: read("pr_url") ? "" : read("commit_url"), label: "The commit" },
    { href: read("inspector_url"), label: "Build log at Vercel" },
  ];
  return links.filter(
    (link, index) => link.href !== "" && links.findIndex((l) => l.href === link.href) === index,
  );
}
