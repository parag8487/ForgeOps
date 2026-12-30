// SPDX-License-Identifier: Apache-2.0
"use client";

import { WaitingChanges } from "./WaitingChanges";
import Link from "next/link";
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
  waiting,
  troubledPlaces,
  projectNames,
}: {
  needs: readonly SetupNeed[];
  /** The changes that wait for a decision. */
  waiting: readonly string[];
  troubledPlaces: readonly Place[];
  projectNames: ReadonlyMap<string, string>;
}) {
  const openNeeds = needs.filter((need) => need.done !== true);
  const empty = waiting.length === 0 && troubledPlaces.length === 0 && openNeeds.length === 0;

  return (
    <div className="min-w-0">
      <div className="fg-sec-head">
        <h2 className="fg-h2">Needs you</h2>
        <Link href="/onboarding" className="fg-quiet-link">
          Getting started
        </Link>
      </div>

      {empty ? (
        <p className="border-t border-rule py-4 text-ink-2">Nothing needs you.</p>
      ) : (
        <ul className="fg-needs">
          {waiting.length > 0 ? <WaitingChanges ids={waiting} projectNames={projectNames} /> : null}

          {troubledPlaces.slice(0, 3).map((place) => {
            const target = place.running ?? place.newest;
            return (
              <li key={`${place.environment_id}-${target?.id}`}>
                <div>
                  <h3>
                    {place.project}: {place.environment} needs attention
                  </h3>
                  <p className="text-bad">
                    {target?.error?.split("\n")[0] || "The deployment failed or is degraded."}
                  </p>
                </div>
                <div className="acts">
                  <Button asChild size="sm" variant="outline">
                    <Link href={`/projects/${place.project_id}/deployments/${target?.id}`}>
                      Look at it
                    </Link>
                  </Button>
                </div>
              </li>
            );
          })}

          {openNeeds.map((need) => (
            <li
              key={need.id}
              data-testid={`need-${need.id}`}
              data-done={need.done === null ? "unknown" : "false"}
            >
              <div>
                <h3>{need.title}</h3>
                <p>
                  {need.done === false ? need.why : "It is not known yet whether this is done."}
                </p>
              </div>
              <div className="acts">
                <Button asChild size="sm" variant="outline">
                  <Link href={need.href}>{need.action}</Link>
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
