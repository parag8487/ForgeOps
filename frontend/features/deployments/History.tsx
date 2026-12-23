// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Undo2 } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { ago, onDay } from "@/lib/when";
import type { Deployment } from "./DeploymentDashboard";
import { stateOf, type InfrastructureReport } from "./states";
import type { Started } from "./useDeliverAgain";

/** What is the same thing in the same environment: a module, or the files of one step. */
export function samePlace(a: Deployment, b: Deployment): boolean {
  return (
    a.environment_id === b.environment_id &&
    a.delivery?.kind === b.delivery?.kind &&
    a.manifests[0] === b.manifests[0]
  );
}

/** What one deployment did, in a line. */
export function whatItDid(deployment: Deployment): string {
  const report = (deployment.report ?? {}) as InfrastructureReport;
  const count = (action: string) =>
    (report.actions ?? []).filter((one) => one.action === action).length;
  const parts = [
    [count("create"), "new"],
    [count("update"), "changed"],
    [count("replace"), "replaced"],
    [count("delete"), "deleted"],
  ]
    .filter(([number]) => Number(number) > 0)
    .map(([number, word]) => `${number} ${word}`);
  const values = report.changed_values ?? [];
  if (values.length > 0 && report.monthly_now !== undefined) {
    parts.push(`another value for ${values.join(", ")}`);
  }
  if (deployment.delivery?.went_back_to) parts.unshift("went back to an earlier version");
  return parts.join(", ");
}

/** Every deployment of this to this environment. One that worked can be gone back to, and its images are run again. */
export function History({
  projectId,
  shown,
  current,
  all,
  onStarted,
}: {
  projectId: string;
  /** The one the page is about. */
  shown: Deployment;
  /** The one whose result is there now. */
  current: Deployment | undefined;
  all: Deployment[];
  onStarted: (started: Started) => void;
}) {
  const client = useQueryClient();
  const goBack = useMutation({
    mutationFn: (id: string) =>
      api.post<Started>(`/projects/${projectId}/deployments/${id}/go-back`),
    onSuccess: onStarted,
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.deployments.all }),
  });
  return (
    <section aria-labelledby="history" className="space-y-3">
      <h2 id="history" className="text-base font-semibold">
        History
      </h2>
      {goBack.error ? <Problem text={problemText(goBack.error)} /> : null}
      <ol
        data-testid="place-history"
        className="divide-y divide-border rounded-lg border border-border"
      >
        {all.map((one) => {
          const removes = Boolean(one.delivery?.destroy);
          const state = stateOf(one.status, removes);
          const images = (one.report as InfrastructureReport & { images?: Record<string, string> })
            ?.images;
          const can = one.stable && one.id !== current?.id && Object.keys(images ?? {}).length > 0;
          const did = whatItDid(one);
          return (
            <li
              key={one.id}
              data-testid={`history-${one.id}`}
              aria-current={one.id === shown.id ? "true" : undefined}
              className="flex flex-wrap items-center justify-between gap-3 p-3 text-sm aria-[current]:bg-muted/40"
            >
              <div className="min-w-0 space-y-0.5">
                <p className="flex flex-wrap items-center gap-2">
                  <Link
                    href={`/projects/${projectId}/deployments/${one.id}`}
                    className="font-medium underline-offset-4 hover:underline"
                  >
                    {onDay(one.created_at)}
                  </Link>
                  <Badge variant={state.variant}>{state.label}</Badge>
                  {one.id === current?.id ? <Badge variant="outline">There now</Badge> : null}
                </p>
                {did ? <p className="text-xs text-muted-foreground">{did}</p> : null}
              </div>
              {can ? (
                <Button
                  size="sm"
                  variant="outline"
                  data-testid={`go-back-${one.id}`}
                  disabled={goBack.isPending}
                  onClick={() => goBack.mutate(one.id)}
                >
                  <Undo2 /> Go back to this
                </Button>
              ) : null}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

interface Event {
  id: string;
  what: string;
  status: string;
  error: string | null;
  by: string | null;
  said: string | null;
  at: string;
}

const DID: Record<string, string> = {
  deployed: "deployed it",
  "taken down": "took it down",
  restart: "restarted it",
  pause: "paused it",
  resume: "started it again",
  stop: "stopped it",
  start: "started it",
  scale: "changed how many copies run",
};

const CAME_OF_IT: Record<string, string> = {
  pending_approval: "waits for a confirmation",
  applying: "is being done",
  rolled_back: "did not work",
  rejected: "was refused",
  blocked: "was refused by a rule",
  expired: "was never confirmed",
};

/** Who did what with it, and what they said yes to. */
export function Events({ projectId, deployment }: { projectId: string; deployment: Deployment }) {
  const events = useQuery({
    queryKey: [...queryKeys.deployments.one(deployment.id), "events"],
    queryFn: () =>
      api.get<{ events: Event[] }>(`/projects/${projectId}/deployments/${deployment.id}/events`),
  });
  const list = events.data?.events ?? [];
  if (list.length === 0) return null;
  return (
    <section aria-labelledby="events" className="space-y-3">
      <h2 id="events" className="text-base font-semibold">
        Who did what
      </h2>
      <ol className="space-y-2 text-sm" data-testid="deployment-events">
        {list.map((one) => (
          <li key={one.id}>
            <span className="font-medium">{one.by ?? "ForgeOps"}</span> {DID[one.what] ?? one.what}{" "}
            {CAME_OF_IT[one.status] ? `(${CAME_OF_IT[one.status]}) ` : ""}
            <span className="text-muted-foreground" title={onDay(one.at)}>
              {ago(one.at)}.
            </span>
            {one.said ? <span className="block text-muted-foreground">{one.said}</span> : null}
            {one.error ? (
              <span className="block text-rose-700 dark:text-rose-400">{one.error}</span>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}
