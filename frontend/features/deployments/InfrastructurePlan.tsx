// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Minus, Pencil, Plus, RefreshCw, TriangleAlert } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { dollars } from "@/lib/money";
import { cn } from "@/lib/utils";
import type { Deployment } from "./DeploymentDashboard";
import {
  losesData,
  thing,
  type Estimate,
  type InfrastructureReport,
  type PlannedAction,
} from "./states";

const WHAT = {
  create: { word: "New", icon: Plus, look: "text-emerald-600" },
  update: { word: "Changed", icon: Pencil, look: "text-sky-600" },
  replace: { word: "Replaced by a new one", icon: RefreshCw, look: "text-amber-600" },
  delete: { word: "Deleted", icon: Minus, look: "text-rose-600" },
} as const;

/**
 * What a deployment would make, change and delete, and what that costs, before anything of it happens. The button names the
 * digest of this very plan, so what is agreed to here and what is done are the same thing.
 */
export function InfrastructurePlan({
  projectId,
  deployment,
  onAgain,
}: {
  projectId: string;
  deployment: Deployment;
  /** Has it worked out once more, where that can be started. */
  onAgain?: () => void;
}) {
  const client = useQueryClient();
  const report = (deployment.report ?? {}) as InfrastructureReport;
  const actions = report.actions ?? [];
  const lost = losesData(actions);
  const agree = useMutation({
    mutationFn: () =>
      api.post(
        `/projects/${projectId}/deployments/${deployment.id}/apply`,
        { plan_digest: report.plan_digest },
        { timeoutMs: 60_000 },
      ),
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.deployments.all }),
  });
  const refuse = useMutation({
    mutationFn: () => api.post(`/projects/${projectId}/deployments/${deployment.id}/turn-down`),
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.deployments.all }),
  });
  const error = agree.error ?? refuse.error;
  const answered = agree.isPending || refuse.isPending;
  const estimate = report.estimate;
  const month = estimate && !estimate.problem ? dollars(estimate.monthly) : null;
  const label = report.destroys
    ? "Delete all of it"
    : report.monthly_now === undefined
      ? `Make it${month ? ` for about ${month} a month` : ""}`
      : `Change it${month ? `, for about ${month} a month from then on` : ""}`;
  return (
    <div
      data-testid="infrastructure-plan"
      className="space-y-4 rounded-lg border border-amber-500/40 bg-amber-500/5 p-4 text-sm"
    >
      <p className="font-medium">
        {report.destroys
          ? "This would delete everything the environment runs on. Nothing is deleted yet."
          : "This is what would happen in your account. Nothing of it has been done yet."}
      </p>
      <Actions actions={actions} />
      {(report.changed_values ?? []).length > 0 && report.monthly_now !== undefined ? (
        <p>
          There is another value for {report.changed_values?.join(", ")}, so what reads it starts
          again.
        </p>
      ) : null}
      {estimate && !report.destroys ? <Costs estimate={estimate} now={report.monthly_now} /> : null}
      {report.destroys && report.monthly_now !== undefined ? (
        <p>You no longer pay about {dollars(report.monthly_now)} a month for it.</p>
      ) : null}
      {lost.length > 0 ? (
        <p
          role="alert"
          data-testid="loses-data"
          className="flex gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3"
        >
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-rose-600 dark:text-rose-400" />
          <span>
            What is stored in{" "}
            {lost.map((one) => `the ${thing(one.type)} ${one.address}`).join(", ")} is gone
            afterwards, except for a backup or a final snapshot it was told to keep.
          </span>
        </p>
      ) : null}
      {error ? <Problem text={problemText(error)} /> : null}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          data-testid="agree-to-plan"
          variant={report.destroys || lost.length > 0 ? "destructive" : "default"}
          disabled={answered || !report.plan_digest}
          onClick={() => agree.mutate()}
        >
          {agree.isPending ? <Loader2 className="animate-spin" /> : null}
          {label}
        </Button>
        <Button variant="outline" disabled={answered} onClick={() => refuse.mutate()}>
          No, leave it
        </Button>
        {onAgain ? (
          <Button variant="ghost" disabled={answered} onClick={onAgain}>
            Work it out again
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** The resources by what happens to them. A long list is folded, and what is deleted never is. */
export function Actions({ actions }: { actions: readonly PlannedAction[] }) {
  return (
    <ul className="space-y-3">
      {(["delete", "replace", "update", "create"] as const).map((what) => {
        const some = actions.filter((one) => one.action === what);
        if (some.length === 0) return null;
        const { word, icon: Icon, look } = WHAT[what];
        return (
          <li key={what} data-testid={`plan-${what}`}>
            <details open={what === "delete" || what === "replace" || some.length <= 12}>
              <summary className="flex cursor-pointer items-center gap-2 font-medium">
                <Icon className={cn("size-4", look)} aria-hidden /> {word}: {some.length}
              </summary>
              <ul className="mt-1.5 grid gap-x-6 gap-y-0.5 pl-6 text-xs sm:grid-cols-2">
                {some.map((one) => (
                  <li key={one.address} title={one.address}>
                    {thing(one.type)}{" "}
                    <code className="text-muted-foreground">
                      {one.address.split(".").slice(-1)[0]}
                    </code>
                    {one.changes && one.changes.length > 0 ? (
                      <span className="text-muted-foreground"> ({one.changes.join(", ")})</span>
                    ) : null}
                  </li>
                ))}
              </ul>
            </details>
          </li>
        );
      })}
    </ul>
  );
}

/** The bill before there is one, line by line, from AWS's own price list. */
export function Costs({ estimate, now }: { estimate: Estimate; now?: number }) {
  if (estimate.problem) {
    return (
      <p>The prices could not be looked up, so this says nothing about costs. {estimate.problem}</p>
    );
  }
  const costs = [...(estimate.costs ?? [])].sort((a, b) => b.dollars - a.dollars);
  const more = estimate.monthly_most > estimate.monthly + 0.01;
  return (
    <div data-testid="plan-costs" className="space-y-2">
      <p className="text-base">
        About <strong className="tabular-nums">{dollars(estimate.monthly)}</strong> a month
        {now !== undefined && Math.abs(now - estimate.monthly) > 0.01
          ? `, where it is ${dollars(now)} now`
          : ""}
        {more
          ? `, and up to ${dollars(estimate.monthly_most)} when it has scaled to its limit`
          : ""}
        .
      </p>
      {costs.length > 0 ? (
        <table className="w-full max-w-xl text-xs">
          <tbody>
            {costs.map((one, index) => (
              <tr key={`${one.address}-${index}`} className="border-t border-border/60">
                <td className="py-1 pr-3">{one.what}</td>
                <td className="py-1 pr-3 text-muted-foreground">
                  <code>{one.address}</code>
                </td>
                <td className="py-1 text-right tabular-nums">{dollars(one.dollars)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {(estimate.by_use ?? []).length > 0 ? (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">
            On top comes what is used: {estimate.by_use?.length}{" "}
            {estimate.by_use?.length === 1 ? "price" : "prices"}
          </summary>
          <ul className="mt-1 space-y-0.5 pl-4">
            {estimate.by_use?.map((one, index) => (
              <li key={`${one.address}-${index}`}>
                {one.what}: {dollars(one.dollars)} a {one.unit}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {(estimate.not_priced ?? []).length > 0 ? (
        <p className="text-xs text-muted-foreground">
          I know no price for: {estimate.not_priced?.map(thing).join(", ")}. Look at these yourself.
        </p>
      ) : null}
      <p className="text-xs text-muted-foreground">
        From AWS&apos;s price list for this region, without taxes, credits and your free tier.
      </p>
    </div>
  );
}
