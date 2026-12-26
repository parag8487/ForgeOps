// SPDX-License-Identifier: Apache-2.0
"use client";

import type { Figures, Measured as Values } from "./types";

const percent = (figures: Figures) =>
  figures.deployments === 0
    ? null
    : Math.round((100 * figures.at_the_first_attempt) / figures.deployments);

const month = (value: string) =>
  new Date(`${value}-15T00:00:00Z`).toLocaleDateString("en", { month: "short", year: "numeric" });

/** Whether deployments get better. It says so when there is not enough to tell. */
export function Measured({ values }: { values: Values }) {
  const { all, with_lessons: taught, without_lessons: untaught } = values;
  if (all.deployments === 0) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="measured-nothing">
        Nothing has been deployed yet. After the first deployments you see here how many of them ran
        at the first attempt.
      </p>
    );
  }
  return (
    <div className="space-y-4" data-testid="measured">
      <dl className="grid gap-3 sm:grid-cols-3">
        <Figure
          name="Ran at the first attempt"
          value={`${percent(all)} %`}
          detail={`${all.at_the_first_attempt} of ${all.deployments} deployments`}
        />
        <Figure
          name="With lessons"
          value={percent(taught) === null ? "–" : `${percent(taught)} %`}
          detail={repairs(taught)}
        />
        <Figure
          name="Without lessons"
          value={percent(untaught) === null ? "–" : `${percent(untaught)} %`}
          detail={repairs(untaught)}
        />
      </dl>
      <p className="text-sm text-muted-foreground" data-testid="measured-says">
        {verdict(values)}
      </p>
      {values.months.length > 1 ? (
        <table className="w-full text-sm">
          <caption className="sr-only">Deployments that ran at the first attempt, by month</caption>
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <th className="py-1 font-medium">Month</th>
              <th className="py-1 font-medium">Deployments</th>
              <th className="py-1 font-medium">Ran at the first attempt</th>
              <th className="py-1 font-medium">Repairs for each</th>
            </tr>
          </thead>
          <tbody>
            {values.months.map((one) => (
              <tr key={one.month} className="border-t border-border">
                <td className="py-1.5">{month(one.month)}</td>
                <td className="py-1.5 tabular-nums">{one.deployments}</td>
                <td className="py-1.5 tabular-nums">{percent(one)} %</td>
                <td className="py-1.5 tabular-nums">{one.repairs_each ?? "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  );
}

/** What the two shares say, and what they do not. */
function verdict(values: Values): string {
  const { with_lessons: taught, without_lessons: untaught } = values;
  if (!values.comparable) {
    const missing = values.enough - Math.min(taught.deployments, untaught.deployments);
    return `Too early to compare: ${missing} more ${missing === 1 ? "deployment is" : "deployments are"} needed on the smaller side.`;
  }
  if (!values.more_than_chance)
    return "The difference is small enough to be chance. More deployments will tell.";
  const better =
    taught.at_the_first_attempt / taught.deployments >
    untaught.at_the_first_attempt / untaught.deployments;
  return better
    ? "With lessons, clearly more deployments run at the first attempt. Projects differ, so it is a strong sign and no proof."
    : "With lessons, fewer deployments run at the first attempt. Look through the lessons below and switch off what does not fit.";
}

function repairs(figures: Figures) {
  if (figures.deployments === 0) return "No deployment yet";
  const each =
    figures.repairs_each === null ? "none ran yet" : `${figures.repairs_each} repairs for each`;
  const never = figures.deployments - figures.ran;
  const all = `${figures.deployments} ${figures.deployments === 1 ? "deployment" : "deployments"}`;
  return `${all}, ${each}${figures.ran > 0 && never > 0 ? `, ${never} never ran` : ""}`;
}

function Figure({ name, value, detail }: { name: string; value: string; detail: string }) {
  return (
    <div className="rounded-xl border border-border bg-card p-4">
      <dt className="text-xs text-muted-foreground">{name}</dt>
      <dd className="mt-1 text-2xl font-semibold tabular-nums">{value}</dd>
      <dd className="mt-1 text-xs text-muted-foreground">{detail}</dd>
    </div>
  );
}
