// SPDX-License-Identifier: Apache-2.0

/** A rule for changes that the organisation wrote itself. Mirrors `PolicyRead`. */
export interface Rule {
  id: string;
  /** Null when it holds in all projects. */
  project_id: string | null;
  name: string;
  /** What it does, in plain words. Empty on one that was written before rules had any. */
  description: string;
  rego_rules: string;
  enabled: boolean;
  /** Values for ForgeOps' own rules, set through the API. */
  parameters: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
}

/** Null when the rule says nothing about it, which counts as a refusal. */
export type Decision = "allow" | "deny" | "require_approval" | "require_second_person" | null;

/** One situation, and what the rule answers in it. */
export interface Example {
  says: string;
  operation: string;
  environment: string;
  now: string;
  files: { path: string; action: "create" | "update" | "delete" }[];
  role: "admin" | "developer" | "viewer";
  /** What the engineer meant it to answer. Absent on a situation the user asked about. */
  expected?: Decision;
  decision?: Decision;
  reason?: string;
}

/** What the engineer makes of a wish. */
export interface WrittenRule {
  possible: boolean;
  /** What of the wish no rule can do. */
  cannot: string;
  name: string;
  says: string;
  rego: string;
  examples: Example[];
}

/** Something a rule can be asked about. */
export interface Change {
  operation: string;
  what: string;
}

export const ANSWERS: Record<string, { label: string; tone: string }> = {
  allow: {
    label: "Allowed",
    tone: "border-emerald-600/40 bg-emerald-600/10 text-emerald-700 dark:text-emerald-400",
  },
  deny: {
    label: "Refused",
    tone: "border-red-600/40 bg-red-600/10 text-red-700 dark:text-red-400",
  },
  require_approval: {
    label: "Needs a yes",
    tone: "border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-400",
  },
  require_second_person: {
    label: "Needs a second person",
    tone: "border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-400",
  },
  none: {
    label: "No answer, so refused",
    tone: "border-red-600/40 bg-red-600/10 text-red-700 dark:text-red-400",
  },
};
