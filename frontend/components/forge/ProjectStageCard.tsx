// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { ForgeSurface } from "./ForgeSurface";
import { NOT_ENDED, stateOf } from "@/features/deployments/states";

export interface ProjectLane {
  id: string;
  name: string;
  address: string | null;
  status: string;
  removes?: boolean;
  href: string;
  /** Real measured answer time in ms, omitted when not measured by the API. */
  ms?: number | null;
}

/**
 * The dark project stage card from the approved Hot Metal design.
 * Strictly title, one summary sentence, and lanes for real places — no extra fact rows.
 * Status words come directly from features/deployments/states.ts.
 */
export function ProjectStageCard({
  title,
  summary,
  lanes,
  actions,
}: {
  title: string;
  summary: string;
  lanes: readonly ProjectLane[];
  actions?: React.ReactNode;
}) {
  const anyActive = lanes.some((lane) => NOT_ENDED.includes(lane.status));
  return (
    <section className="stage">
      <ForgeSurface active={anyActive} />
      <div className="flex flex-wrap items-start justify-between gap-4 px-7 pt-6">
        <div className="min-w-0">
          <h1 className="fg-page-title text-stage-ink">{title}</h1>
          <p className="mt-1.5 max-w-[65ch] text-sm text-stage-ink-2">{summary}</p>
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>

      <div className="px-3 pb-4 pt-4" aria-label="Where it runs">
        {lanes.length === 0 ? (
          <p className="px-4 py-3 text-sm text-stage-ink-2">
            No environment has a recorded deployment yet.
          </p>
        ) : (
          <>
            <div className="fg-lane cap" aria-hidden="true">
              <span />
              <span className="fg-way">
                <span>Visitors</span>
                <span>App</span>
              </span>
              <span className="text-right">Status</span>
            </div>
            {lanes.map((lane) => {
              const failed = lane.status === "failed" || lane.status === "degraded";
              const active = NOT_ENDED.includes(lane.status);
              const label = stateOf(lane.status, lane.removes ?? false).label;
              return (
                <Link
                  key={lane.id}
                  href={lane.href}
                  className={`fg-lane no-underline hover:bg-stage-2/60 ${failed ? "off" : ""}`}
                >
                  <span className="min-w-0">
                    <strong className="block truncate text-[1.1rem] font-medium tracking-tight text-stage-ink">
                      {lane.name}
                    </strong>
                    {lane.address ? (
                      <span className="fg-mono block truncate text-stage-ink-2">
                        {lane.address}
                      </span>
                    ) : null}
                  </span>
                  <span className="fg-way">
                    <i />
                    {failed ? (
                      <em className="relative text-sm not-italic text-stage-bad">{label}</em>
                    ) : (
                      <i className={active ? "app app-hot" : "app"} />
                    )}
                  </span>
                  <span className="text-right text-sm text-stage-ink-2">
                    {lane.ms !== undefined && lane.ms !== null ? (
                      <span className="fg-mono text-stage-ink">{lane.ms} ms</span>
                    ) : failed ? (
                      <span className="text-stage-bad">{label}</span>
                    ) : active ? (
                      <span className="text-hot">{label}</span>
                    ) : (
                      <span>{label}</span>
                    )}
                  </span>
                </Link>
              );
            })}
          </>
        )}
      </div>
    </section>
  );
}
