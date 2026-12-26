// SPDX-License-Identifier: Apache-2.0

/** One lesson, as `GET /lessons` lists it. */
export interface Lesson {
  id: string;
  rule: string;
  for_projects_with: string[];
  file: string;
  state: "in_use" | "switched_off" | "does_not_help" | "was_wrong" | "old";
  active: boolean;
  /** Repairs by it that made something run, and in how many projects. */
  proven: number;
  projects: number;
  /** Plans that were written with it, and what came of them. */
  given: number;
  helped: number;
  came_back: number;
  /** Failures that following it caused. */
  misled: number;
  rule_state: "none" | "not_yet" | "offered" | "agreed" | "refused" | "withdrawn";
  rule_in_words: string;
  learned_at: string;
  confirmed_at: string | null;
}

export interface Figures {
  deployments: number;
  ran: number;
  at_the_first_attempt: number;
  repairs_each: number | null;
}

export interface Measured {
  all: Figures;
  with_lessons: Figures;
  without_lessons: Figures;
  comparable: boolean;
  /** Whether the difference is larger than chance explains. */
  more_than_chance: boolean;
  enough: number;
  months: (Figures & { month: string })[];
}

export interface Learned {
  lessons: Lesson[];
  measured: Measured;
}
