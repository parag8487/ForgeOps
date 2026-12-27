// SPDX-License-Identifier: Apache-2.0

/** The deployment plan as `GET /plans/{id}` returns it. Both modes are made of the same one. */

export type PlanStage =
  "created" | "consulted" | "answered" | "proposed" | "chosen" | "briefed" | "generated";

export const PLAN_STAGES: readonly PlanStage[] = [
  "created",
  "consulted",
  "answered",
  "proposed",
  "chosen",
  "briefed",
  "generated",
];

export type PlanMode = "manual" | "automatic";

export interface Evidence {
  path: string;
  quote: string;
  line: number | null;
}

export interface QuestionOption {
  id: string;
  label: string;
  detail: string;
}

export interface Question {
  id: string;
  topic: string;
  ask: string;
  why: string;
  kind: "one" | "many" | "text";
  options: QuestionOption[];
  recommended: string[];
  because: string;
  only_if: { question: string; any_of: string[] } | null;
  evidence: Evidence[];
}

export interface Answer {
  choice: string[];
  text: string;
  by?: "user" | "engineer";
}

export interface Settled {
  topic: string;
  decision: string;
  because: string;
  evidence: Evidence[];
}

export interface Understanding {
  summary: string;
  services: { name: string; path: string; kind: string; runs_with: string; port: number | null }[];
  concerns: {
    title: string;
    detail: string;
    severity: "blocker" | "warning" | "note";
    evidence: Evidence[];
  }[];
}

export interface FileDetail {
  id: string;
  label: string;
  why: string;
  recommended: boolean;
  on: boolean | null;
}

export interface PlannedFile {
  path: string;
  action: "create" | "replace";
  kind: "deployment" | "application";
  purpose: string;
  because: string;
  needed: boolean;
  details: FileDetail[];
  fixes: string[];
  include: boolean;
  note: string;
}

export type StepKind =
  | "docker"
  | "compose"
  | "kubernetes"
  | "helm"
  | "opentofu"
  | "github"
  | "vercel"
  | "cloudflare"
  | "manual";

export interface DeliveryStep {
  kind: StepKind;
  title: string;
  what_happens: string;
  files: string[];
  settings: { environment?: string[]; cloud?: string | null; [setting: string]: unknown };
  needs: string[];
  /** Files this step uses that are switched off. Such a step cannot run. */
  missing: string[];
}

/** What was found out about a failure, and what is to change because of it. */
export interface Diagnosis {
  kind?: undefined;
  what_happened: string;
  cause: string;
  log_quote: string;
  evidence: Evidence[];
  sure: "certain" | "likely" | "guess" | (string & {});
  changes: { path: string; why: string }[];
  user_must: string[];
  phase: string;
  /** Which failure it was: a deployment, an automatic run or an incident. */
  source?: { autonomous_run_id?: string; deployment_id?: string; incident_id?: string };
  /** The writing that corrected it. */
  corrected_by?: string;
  at: string;
}

/** One thing that could be different about something that runs. */
export interface Idea {
  id: string;
  title: string;
  why: string;
  /** US dollars a month, negative when it costs more, and null when nobody can say. */
  saves_monthly: number | null;
  while_it_changes: string;
  recommended: boolean;
  changes: { path: string; why: string }[];
  /** It needs another way of being delivered, so it is planned from the start. */
  new_plan: boolean;
}

/** What the engineer would do about a deployment that works, and what its owner chose of it. */
export interface Improvement {
  kind: "improvement";
  wish: string;
  summary: string;
  ideas: Idea[];
  chosen: string[];
  changes: { path: string; why: string }[];
  source?: { deployment_id?: string };
  corrected_by?: string;
  at: string;
}

export const isDiagnosis = (entry: Diagnosis | Improvement): entry is Diagnosis =>
  entry.kind !== "improvement";

export interface Plan {
  id: string;
  project_id: string;
  mode: PlanMode;
  stage: PlanStage;
  endpoint_id: string | null;
  wish: string;
  readiness: { score?: number; checks?: { id: string; passed: boolean }[] };
  understanding: Understanding | null;
  questions: Question[];
  settled: Settled[];
  answers: Record<string, Answer>;
  files: PlannedFile[];
  delivery: DeliveryStep[];
  left_out: { what: string; because: string; findings: string[] }[];
  brief: string | null;
  brief_edited: boolean;
  history: (Diagnosis | Improvement)[];
  working: string | null;
  problem: string | null;
  generation_run_id: string | null;
  /** Files already written and kept for the next attempt. */
  written: string[];
  /** True when the project changed after the plan was made. */
  stale: boolean;
  warnings: string[];
  created_at: string | null;
}

export function reached(plan: Plan | null | undefined, stage: PlanStage): boolean {
  return plan != null && PLAN_STAGES.indexOf(plan.stage) >= PLAN_STAGES.indexOf(stage);
}

/** The questions that matter given the answers so far, in order: the same rule the server applies. */
export function applicableQuestions(
  questions: readonly Question[],
  answers: Readonly<Record<string, Answer>>,
): Question[] {
  const shown = new Set<string>();
  return questions.filter((question) => {
    const condition = question.only_if;
    if (condition) {
      const chosen = answers[condition.question]?.choice ?? [];
      if (!shown.has(condition.question) || !chosen.some((c) => condition.any_of.includes(c))) {
        return false;
      }
    }
    shown.add(question.id);
    return true;
  });
}

export function isAnswered(answer: Answer | undefined): boolean {
  return answer !== undefined && (answer.choice.length > 0 || answer.text.trim() !== "");
}

/** The files a prompt asks for, read the way the server reads them, so the page can show what an edit does. */
export function filesInBrief(brief: string): string[] {
  const section = /^##\s+(?:\d+[.)]\s*)?files\b[^\n]*\n([\s\S]*?)(?=^##\s|$(?![\s\S]))/im.exec(
    brief,
  );
  if (!section) return [];
  return [...section[1].matchAll(/^###\s+[`*]*([^\s`*]+)/gm)].map((match) => match[1]);
}

/** The end of a writing run. */
export interface WritingResult {
  state: "accepted" | "unchanged";
  files: string[];
  /** Advice that did not stop the files: what a second reader would still mention. */
  notes: { path: string; message: string }[];
  dropped: string[];
  reviewed: boolean;
  change_set_id: string | null;
  change_set_status: string | null;
  readiness: { before: number; after: number; gained: ScoreMove[]; lost: ScoreMove[] } | null;
}

export interface ScoreMove {
  id: string;
  before: number;
  after: number;
}
