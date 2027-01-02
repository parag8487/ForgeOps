// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { onDay } from "@/lib/when";

/**
 * Change sets for one project, over time, with what each status MEANS — phases.md §1.6.
 *
 * `GET /api/v1/approvals?project_id=…` already filters and keyset-pages server-side; nothing called
 * it with a project. The approvals screen lists the tenant's pending queue, which answers "what needs
 * me now" and not "what has happened to this project", and those are different questions: the second
 * one needs terminal states included and needs them ordered.
 *
 * THE STATUS VOCABULARY IS THE POINT. §3.6 defines thirteen states and revision `0010` put a CHECK
 * constraint on the column generated from them, so these are the only values that can appear. Naming
 * them here rather than colour-coding them is deliberate — `rolled_back` and `reverted` are two
 * different things that a red badge would render identically, and the difference matters: one is an
 * apply that failed midway and undid itself, the other is a deliberate reversal that went through
 * the chokepoint with its own fresh authority.
 */

/** Mirrors `ChangeSetSummary` in `backend/src/approvals/schemas.py`. */
export interface ChangeSetSummary {
  id: string;
  project_id: string;
  status: string;
  origin: string;
  blast_radius_score: number;
  blast_radius_verdict: string;
  version: number;
  generation_run_id: string | null;
  created_at: string;
  applied_at: string | null;
}

interface ChangeSetPage {
  change_sets: ChangeSetSummary[];
  next_cursor: string | null;
}

/**
 * §3.6's thirteen states, each in the terms a person reading a history needs.
 *
 * Written out in full rather than derived, because the whole value is the explanation. A state absent
 * from this map still renders — with the raw value and no invented gloss — rather than being hidden,
 * so a fourteenth state added to the backend shows up as an unexplained status instead of vanishing
 * from the timeline.
 */
export const CHANGE_SET_STATUS_MEANING: Readonly<Record<string, string>> = {
  draft: "Written, and not handed in yet.",
  validating: "Being checked for mistakes, unsafe settings and secrets.",
  validation_failed: "The check found a problem. Nobody was asked, and nothing was written.",
  pending_approval: "Waiting for somebody's decision. Nothing has been written.",
  approved: "Approved, and handed to the agent.",
  rejected: "Somebody said no. Nothing was written. The audit log says who and why.",
  applying: "The agent is writing the files. It made a backup first.",
  applied: "Written into the project. Revert takes it back.",
  apply_failed: "The agent could not write it, and said so.",
  rolled_back: "Writing failed halfway, so the agent put everything back by itself.",
  reverted: "Somebody took it back after it had been written.",
  expired: "Nobody decided in time.",
  superseded: "A newer change took its place before it was written.",
};

/** Which states mean "nothing further will happen to this", for the grouping below. */
const TERMINAL = new Set([
  "validation_failed",
  "rejected",
  "applied",
  "apply_failed",
  "rolled_back",
  "reverted",
  "expired",
  "superseded",
]);

const PAGE_LIMIT = 50;

export function ChangeHistoryTimeline({ projectId }: { projectId: string }) {
  const history = useQuery({
    queryKey: queryKeys.approvals.history(projectId),
    queryFn: () => api.get<ChangeSetPage>(`/approvals?project_id=${projectId}&limit=${PAGE_LIMIT}`),
    enabled: projectId !== "",
    retry: false,
    refetchInterval: (query) => {
      const list = query.state.data?.change_sets ?? [];
      const hasActive = list.some((cs) => !TERMINAL.has(cs.status));
      return hasActive ? 2500 : 15000;
    },
  });

  return (
    <AsyncState
      isPending={history.isPending}
      error={history.error}
      isEmpty={history.data?.change_sets.length === 0}
      emptyMessage="Nothing was changed in this project yet. It begins with the first deployment."
      label="change history"
    >
      <ol className="relative space-y-6 border-l border-rule pl-6" data-testid="change-history">
        {history.data?.change_sets.map((changeSet) => (
          <li key={changeSet.id} className="relative">
            {/* Decorative only — the status is stated in text below. */}
            <span
              aria-hidden="true"
              className={
                TERMINAL.has(changeSet.status)
                  ? "absolute -left-[1.6rem] top-1.5 h-2.5 w-2.5 rounded-full border-2 border-rule-2 bg-paper"
                  : "absolute -left-[1.6rem] top-1.5 h-2.5 w-2.5 rounded-full bg-ink"
              }
            />
            <div className="border-b border-rule pb-5 text-sm">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <p className="font-medium text-ink">
                  <span data-testid={`status-${changeSet.id}`}>{changeSet.status}</span>
                  <span className="ml-2 text-xs font-normal text-ink-2">
                    from {changeSet.origin}
                  </span>
                </p>
                <time
                  className="fg-mono text-ink-2"
                  dateTime={changeSet.created_at}
                  title={changeSet.created_at}
                >
                  {onDay(changeSet.created_at)}
                </time>
              </div>

              <p className="mt-1 max-w-[65ch] text-ink-2">
                {CHANGE_SET_STATUS_MEANING[changeSet.status] ??
                  "This status has no description in the UI, so only the stored value is shown rather than a guess at its meaning."}
              </p>

              <dl className="mt-2 flex flex-wrap gap-x-6 gap-y-1 text-xs text-ink-2">
                <div className="flex gap-1.5">
                  <dt className="font-medium">Blast radius</dt>
                  <dd>
                    {changeSet.blast_radius_score} — {changeSet.blast_radius_verdict}
                  </dd>
                </div>
                {changeSet.applied_at ? (
                  <div className="flex gap-1.5">
                    <dt className="font-medium">Applied</dt>
                    <dd>
                      <time dateTime={changeSet.applied_at} title={changeSet.applied_at}>
                        {onDay(changeSet.applied_at)}
                      </time>
                    </dd>
                  </div>
                ) : null}
                <div className="flex gap-1.5">
                  <dt className="font-medium">Version</dt>
                  <dd>{changeSet.version}</dd>
                </div>
              </dl>

              <p className="mt-2">
                <Link
                  href="/approvals"
                  className="text-xs underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  Open in the approval centre
                </Link>
              </p>
            </div>
          </li>
        ))}
      </ol>
    </AsyncState>
  );
}
