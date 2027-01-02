// SPDX-License-Identifier: Apache-2.0

/** One call the page makes for the engineer, to an endpoint a page uses too. */
export interface Call {
  method: "POST" | "PUT" | "PATCH" | "DELETE" | "STREAM";
  path: string;
  body: unknown;
  /** Which fields of the answer are kept, and under which name: `{"id": "run_id"}`. */
  keep: Record<string, string>;
}

/** A field or button on a page, and what appears in it. */
export interface Spot {
  at: string;
  text: string;
}

/** What happens next in a job. The server decides, and the page does it. */
export interface Now {
  kind: "do" | "wait" | "user" | "ask" | "solve";
  say: string;
  path: string;
  spots: Spot[];
  calls: Call[];
  choices: { word: string; label: string }[];
  /** Several can be chosen at once. */
  many?: boolean;
  token: string;
  /** The computer has to be connected: what the complete command for it needs. */
  pair?: { project_id: string; folder: string; installed: boolean; version?: string } | null;
}

export type StepState = "todo" | "doing" | "done" | "failed" | "skipped" | "changed";

export interface JobStep {
  id: string;
  label: string;
  care: "free" | "yes" | "alone";
  state: StepState;
  say: string;
  because: string;
  link: { path: string; label: string } | null;
  /** The errors that came up on the way and are dealt with. */
  solved: string[];
}

export interface Understood {
  from_github: string;
  project: string;
  folder: string;
  places: { id: string; name: string }[];
  repository: string;
  visibility: string;
  way: "steps" | "itself";
}

export interface Job {
  id: string;
  goal: string;
  status: "proposed" | "running" | "paused" | "done" | "stopped" | "failed";
  project_id: string | null;
  at: number;
  said: string;
  show: string;
  elsewhere: boolean;
  /** What a deployment was understood to be. Null for any other job. */
  understood?: Understood | null;
  now: Now | null;
  steps: JobStep[];
}

/** Something takes its time and nobody has to press anything: a deployment runs, files are written, a cause is looked for. */
export const runsByItself = (job: Job) =>
  job.status === "running" &&
  (job.now === null ||
    job.now.kind === "wait" ||
    job.now.kind === "solve" ||
    (job.now.kind === "do" && job.now.calls.some((call) => call.method === "STREAM")));

/** Whether it cannot go on without the user. */
export const needsUser = (job: Job) =>
  job.status === "running" && (job.now?.kind === "ask" || job.now?.kind === "user");

export const over = (job: Job) =>
  job.status === "done" || job.status === "stopped" || job.status === "failed";

/** What came of the calls. */
export interface Did {
  token: string;
  ok: boolean;
  kept?: Record<string, string>;
  code?: string;
  status?: number;
  detail?: string;
}
