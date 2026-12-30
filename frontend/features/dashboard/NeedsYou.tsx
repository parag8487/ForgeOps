// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Circle, GitPullRequestArrow } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { Place } from "@/features/deployments/Everywhere";

export interface SetupNeed {
  id: string;
  done: boolean | null;
  title: string;
  why: string;
  href: string;
  action: string;
}

/**
 * Shows only things that actually need attention: waiting approvals, troubled places,
 * and setup steps that are missing or not yet known. Completed steps are never listed here.
 */
export function NeedsYou({
  needs,
  pending,
  troubledPlaces,
}: {
  needs: readonly SetupNeed[];
  pending: number;
  troubledPlaces: readonly Place[];
}) {
  const openNeeds = needs.filter((need) => need.done !== true);
  const empty = pending === 0 && troubledPlaces.length === 0 && openNeeds.length === 0;

  return (
    <div>
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 className="text-[1.2rem] font-medium tracking-[-0.018em]">Needs you</h2>
        <Link
          href="/onboarding"
          className="text-sm text-ink-2 underline underline-offset-4 hover:text-ink"
        >
          Getting started
        </Link>
      </div>

      {empty ? (
        <p className="border-t border-rule py-4 text-sm text-ink-2">Nothing needs you.</p>
      ) : (
        <ul className="divide-y divide-rule border-t border-rule">
          {pending > 0 ? (
            <li className="flex flex-wrap items-center justify-between gap-4 py-4">
              <div className="min-w-0">
                <p className="flex items-center gap-2 font-medium text-ink">
                  <GitPullRequestArrow className="size-4 shrink-0" aria-hidden />
                  <Link
                    href="/approvals"
                    data-testid="waiting-for-you"
                    className="underline-offset-4 hover:underline"
                  >
                    <strong>{pending}</strong> {pending === 1 ? "change waits" : "changes wait"} for
                    your decision
                  </Link>
                </p>
                <p className="mt-0.5 pl-6 text-sm text-ink-2">
                  Review and decide them on the approvals page.
                </p>
              </div>
              <Button asChild size="sm">
                <Link href="/approvals">Review</Link>
              </Button>
            </li>
          ) : null}

          {troubledPlaces.slice(0, 3).map((place) => {
            const target = place.running ?? place.newest;
            return (
              <li
                key={`${place.environment_id}-${target?.id}`}
                className="flex flex-wrap items-center justify-between gap-4 py-4"
              >
                <div className="min-w-0">
                  <h3 className="text-[1rem] font-medium text-ink">
                    {place.project}: {place.environment} needs attention
                  </h3>
                  <p className="mt-0.5 text-sm text-bad">
                    {target?.error?.split("\n")[0] || "The deployment failed or is degraded."}
                  </p>
                </div>
                <Button asChild size="sm" variant="outline">
                  <Link href={`/projects/${place.project_id}/deployments/${target?.id}`}>
                    Look at it
                  </Link>
                </Button>
              </li>
            );
          })}

          {openNeeds.map((need) => (
            <li
              key={need.id}
              data-testid={`need-${need.id}`}
              data-done={need.done === null ? "unknown" : "false"}
              className="flex flex-wrap items-center justify-between gap-4 py-4"
            >
              <div className="min-w-0 flex-1">
                <p className="flex items-center gap-2.5 text-[0.98rem] font-medium text-ink">
                  <Circle
                    className="size-4 shrink-0 text-rule-2"
                    aria-label={need.done === null ? "Not known" : "Missing"}
                  />
                  {need.title}
                </p>
                {need.done === false ? (
                  <p className="mt-1 pl-[26px] text-sm text-ink-2">{need.why}</p>
                ) : null}
              </div>
              <Link
                href={need.href}
                className="text-sm text-ink-2 underline decoration-rule-2 underline-offset-4 hover:text-ink hover:decoration-current"
              >
                {need.action}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
