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
  token: string;
  /** The computer has to be connected: what the complete command for it needs. */
  pair?: { project_id: string; folder: string; installed: boolean } | null;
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

export interface Job {
  id: string;
  goal: string;
  status: "proposed" | "running" | "paused" | "done" | "stopped" | "failed";
  project_id: string | null;
  at: number;
  said: string;
  show: string;
  elsewhere: boolean;
  now: Now | null;
  steps: JobStep[];
}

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
