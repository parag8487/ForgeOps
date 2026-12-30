// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo } from "react";

export interface DeploymentEventPoint {
  id: string;
  created_at: string | null;
  status: string;
  repaired?: boolean;
  /** How long it took, when it has ended. */
  minutes?: number | null;
}

type BucketOutcome = "ok" | "fixed" | "stopped";

interface DayBucket {
  key: string;
  label: string;
  items: { id: string; outcome: BucketOutcome; minutes: number | null }[];
}

function dayKey(date: Date): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function dayLabel(date: Date, isToday: boolean): string {
  if (isToday) return "Today";
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

/**
 * Last 14 days bar chart derived strictly from real deployments returned by the API.
 * Renders an honest empty sentence when no deployments happened in the window.
 */
export function ActivityDaysChart({
  events,
  now = new Date(),
}: {
  events: readonly DeploymentEventPoint[];
  now?: Date;
}) {
  const { buckets, total, okCount, fixedCount, stoppedCount } = useMemo(() => {
    const start = new Date(now);
    start.setHours(0, 0, 0, 0);
    const list: DayBucket[] = [];
    const index = new Map<string, DayBucket>();
    for (let offset = 13; offset >= 0; offset -= 1) {
      const d = new Date(start);
      d.setDate(start.getDate() - offset);
      const key = dayKey(d);
      const bucket: DayBucket = { key, label: dayLabel(d, offset === 0), items: [] };
      list.push(bucket);
      index.set(key, bucket);
    }

    let ok = 0;
    let fixed = 0;
    let stopped = 0;
    const seen = new Set<string>();
    for (const ev of events) {
      if (!ev.created_at || seen.has(ev.id)) continue;
      seen.add(ev.id);
      const d = new Date(ev.created_at);
      if (Number.isNaN(d.getTime())) continue;
      const bucket = index.get(dayKey(d));
      if (!bucket) continue;
      const isBad = ev.status === "failed" || ev.status === "degraded" || ev.status === "cancelled";
      const outcome: BucketOutcome = isBad ? "stopped" : ev.repaired ? "fixed" : "ok";
      bucket.items.push({ id: ev.id, outcome, minutes: ev.minutes ?? null });
      if (outcome === "ok") ok += 1;
      else if (outcome === "fixed") fixed += 1;
      else stopped += 1;
    }

    return {
      buckets: list,
      total: ok + fixed + stopped,
      okCount: ok,
      fixedCount: fixed,
      stoppedCount: stopped,
    };
  }, [events, now]);

  // A bar is as high as the deployment took. One of which that is not known is as high as an ordinary one.
  const known = buckets
    .flatMap((b) => b.items.flatMap((one) => (one.minutes === null ? [] : [one.minutes])))
    .sort((a, b) => a - b);
  const ordinary = Math.max(0.5, known[Math.floor(known.length / 2)] ?? 1);
  const height = (minutes: number | null) => Math.max(ordinary / 4, minutes ?? ordinary);
  const highest = Math.max(
    ...buckets.map((b) => b.items.reduce((sum, one) => sum + height(one.minutes), 0)),
  );

  if (total === 0) {
    return (
      <div data-testid="activity-days-empty" className="border-t border-rule pt-4">
        <p className="text-sm text-ink-2">No deployments recorded in the last 14 days.</p>
      </div>
    );
  }

  return (
    <div data-testid="activity-days-chart">
      <div
        className="fg-days"
        role="img"
        aria-label={`Deployments per day for 14 days: ${okCount} went through, ${fixedCount} returned to an earlier version, ${stoppedCount} failed or stopped`}
      >
        {buckets.map((bucket, dayIndex) => (
          <div key={bucket.key} className="fg-day">
            {bucket.items.map((item) => {
              const pct = Math.max(7, (height(item.minutes) / highest) * 92);
              const took =
                item.minutes === null
                  ? ""
                  : item.minutes < 1
                    ? "under a minute, "
                    : `${Math.round(item.minutes)} min, `;
              const word =
                item.outcome === "ok"
                  ? "went through"
                  : item.outcome === "fixed"
                    ? "rolled back"
                    : "failed or stopped";
              return (
                <span
                  key={item.id}
                  data-tip={`${bucket.label}: ${took}${word}`}
                  className={`fg-bar${item.outcome === "ok" ? "" : ` ${item.outcome}`}`}
                  style={{
                    flex: `0 0 ${pct}%`,
                    ["--i" as string]: dayIndex,
                  }}
                />
              );
            })}
          </div>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-[0.85rem] text-ink-2">
        <span className="inline-flex items-center gap-2">
          <i className="inline-block h-[9px] w-[9px] rounded-[2px] bg-ink" />
          Went through ({okCount})
        </span>
        {fixedCount > 0 ? (
          <span className="inline-flex items-center gap-2">
            <i className="inline-block h-[9px] w-[9px] rounded-[2px] bg-rule-2" />
            Rolled back ({fixedCount})
          </span>
        ) : null}
        {stoppedCount > 0 ? (
          <span className="inline-flex items-center gap-2">
            <i className="inline-block h-[9px] w-[9px] rounded-[2px] bg-bad" />
            Failed or stopped ({stoppedCount})
          </span>
        ) : null}
      </div>
    </div>
  );
}
