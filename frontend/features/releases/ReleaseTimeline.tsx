// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * §2.3's release timeline and side-by-side comparison.
 */

import { Section } from "@/components/ui/page";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, queryKeys } from "@/lib/api";
import { onDay } from "@/lib/when";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export type TimelineDeployment = {
  id: string;
  environment_id: string;
  environment: string | null;
  change_set_id: string | null;
  status: string;
  healthy: boolean | null;
  stable: boolean;
  manifests: string[];
  manifest_digest: string;
  cluster_context: string | null;
  namespace: string | null;
  created_at: string | null;
  completed_at: string | null;
};

type Timeline = { deployments: TimelineDeployment[]; count: number; limit: number };

type Diff = {
  left: TimelineDeployment;
  right: TimelineDeployment;
  manifests_added: string[];
  manifests_removed: string[];
  manifests_unchanged: string[];
  identical_manifests: boolean;
  cluster_context_changed: boolean;
  namespace_changed: boolean;
  health_changed: boolean;
};

/** The words for each health state. Exported so the diff and the timeline cannot disagree. */
export function healthWord(healthy: boolean | null): string {
  if (healthy === null) return "not verified";
  return healthy ? "converged" : "did not converge";
}

export function ReleaseTimeline({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const [left, setLeft] = useState<string | null>(null);
  const [right, setRight] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);

  const timeline = useQuery<Timeline>({
    queryKey: queryKeys.releases.timeline(projectId),
    queryFn: () => api.get<Timeline>(`/projects/${projectId}/releases/timeline`),
  });

  const diff = useQuery<Diff>({
    queryKey: queryKeys.releases.diff(projectId, left ?? "", right ?? ""),
    queryFn: () =>
      api.get<Diff>(`/projects/${projectId}/releases/diff?left_id=${left}&right_id=${right}`),
    enabled: Boolean(left && right && left !== right),
  });

  const rollback = useMutation<
    { outcome: string },
    Error,
    { environment_id: string; deployment_id: string }
  >({
    mutationFn: (body) =>
      api.post<{ outcome: string }>(`/projects/${projectId}/releases/rollback`, body),
    onSuccess: (accepted) => {
      setOutcome(accepted.outcome);
      void queryClient.invalidateQueries({ queryKey: queryKeys.releases.all });
    },
  });

  const promote = useMutation<{ outcome: string }, Error, { source_environment_id: string }>({
    mutationFn: (body) =>
      api.post<{ outcome: string }>(`/projects/${projectId}/releases/promote`, body),
    onSuccess: (accepted) => {
      setOutcome(accepted.outcome);
      void queryClient.invalidateQueries({ queryKey: queryKeys.releases.all });
    },
  });

  if (timeline.isLoading) {
    return (
      <section aria-label="Releases" data-testid="release-timeline" className="fg-panel">
        <p data-testid="timeline-loading" className="text-sm text-muted-foreground">
          Reading this project&apos;s deployment history…
        </p>
      </section>
    );
  }

  if (timeline.isError) {
    return (
      <section aria-label="Releases" data-testid="release-timeline" className="fg-note is-bad">
        <p data-testid="timeline-error" role="alert" className="text-sm text-destructive">
          The deployment history could not be read: {timeline.error.message}. This is not the same
          as never having deployed.
        </p>
      </section>
    );
  }

  const deployments = timeline.data?.deployments ?? [];

  return (
    <div data-testid="release-timeline" className="mt-8">
      <Section
        title="Release timeline"
        about="Take what runs in one environment to the next, or go back to what ran before."
        actions={
          <Badge variant="outline">
            {deployments.length} {deployments.length === 1 ? "release" : "releases"}
          </Badge>
        }
        wide
      >
        {outcome && (
          <div data-testid="timeline-outcome" role="status" className="fg-note">
            {outcome === "applying"
              ? "Sent to the agent."
              : outcome === "approval-required"
                ? "Waiting for a human to approve it. Nothing has changed yet."
                : `The governance gate answered: ${outcome}.`}
          </div>
        )}

        {deployments.length === 0 ? (
          <p className="border-t border-rule py-6 text-sm text-ink-2" data-testid="timeline-empty">
            This project has not deployed yet.
          </p>
        ) : (
          <ol data-testid="timeline-markers" className="fg-rows">
            {deployments.map((deployment) => (
              <li
                key={deployment.id}
                data-testid={`timeline-marker-${deployment.id}`}
                className="space-y-3 py-5"
              >
                <div className="flex flex-wrap items-center justify-between gap-3 pb-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <strong
                      className="font-mono text-base"
                      data-testid={`timeline-env-${deployment.id}`}
                    >
                      {deployment.environment ?? "unknown environment"}
                    </strong>
                    <Badge variant="outline" data-testid={`timeline-status-${deployment.id}`}>
                      {deployment.status}
                    </Badge>
                    <Badge
                      variant={
                        deployment.healthy === true
                          ? "success"
                          : deployment.healthy === false
                            ? "destructive"
                            : "outline"
                      }
                      data-testid={`timeline-health-${deployment.id}`}
                    >
                      {healthWord(deployment.healthy)}
                    </Badge>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 fg-mono text-ink-2">
                    {deployment.created_at ? (
                      <time dateTime={deployment.created_at} title={deployment.created_at}>
                        {onDay(deployment.created_at)}
                      </time>
                    ) : (
                      <span>no timestamp</span>
                    )}
                    <span className="fg-tag" data-testid={`timeline-manifests-${deployment.id}`}>
                      {deployment.manifests.length} manifest(s)
                    </span>
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                  <div className="flex flex-wrap items-center gap-3">
                    {deployment.stable ? (
                      <Button
                        type="button"
                        variant="destructive"
                        size="sm"
                        data-testid={`timeline-rollback-${deployment.id}`}
                        disabled={rollback.isPending}
                        onClick={() =>
                          rollback.mutate({
                            environment_id: deployment.environment_id,
                            deployment_id: deployment.id,
                          })
                        }
                      >
                        roll back to this
                      </Button>
                    ) : (
                      <span data-testid={`timeline-unstable-${deployment.id}`} className="fg-tag">
                        not a rollback target — its workloads never converged
                      </span>
                    )}
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      data-testid={`timeline-promote-${deployment.environment_id}`}
                      disabled={promote.isPending || !deployment.stable}
                      onClick={() =>
                        promote.mutate({ source_environment_id: deployment.environment_id })
                      }
                    >
                      promote this environment
                    </Button>
                  </div>

                  <div className="flex items-center gap-4 text-xs font-medium">
                    <label className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="diff-left"
                        data-testid={`timeline-left-${deployment.id}`}
                        checked={left === deployment.id}
                        onChange={() => setLeft(deployment.id)}
                        className="focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      />{" "}
                      compare from
                    </label>
                    <label className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="diff-right"
                        data-testid={`timeline-right-${deployment.id}`}
                        checked={right === deployment.id}
                        onChange={() => setRight(deployment.id)}
                        className="focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      />{" "}
                      compare to
                    </label>
                  </div>
                </div>
              </li>
            ))}
          </ol>
        )}
      </Section>

      <Card>
        <CardHeader>
          <CardTitle>Side by side</CardTitle>
          <CardDescription>
            Compare two deployments to inspect manifest diffs and status shifts.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {!left || !right ? (
            <p data-testid="diff-unselected" className="text-sm text-muted-foreground">
              Choose two deployments to compare.
            </p>
          ) : left === right ? (
            <p data-testid="diff-same" className="text-sm text-ink-2">
              Those are the same deployment.
            </p>
          ) : diff.isLoading ? (
            <p data-testid="diff-loading" className="text-sm text-muted-foreground">
              Comparing…
            </p>
          ) : diff.isError ? (
            <p data-testid="diff-error" role="alert" className="text-sm text-destructive">
              The comparison failed: {diff.error.message}
            </p>
          ) : diff.data ? (
            <div data-testid="diff-result" className="fg-panel space-y-3">
              <p data-testid="diff-identical" className="font-semibold text-foreground text-sm">
                {diff.data.identical_manifests
                  ? "Both deployments carried the same manifest set."
                  : "The manifest sets differ."}
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2">
                <div className="min-w-0">
                  <span className="font-semibold block mb-1">Additions</span>
                  <ul data-testid="diff-added" className="space-y-1 text-add font-mono">
                    {diff.data.manifests_added.length === 0 ? (
                      <li className="text-muted-foreground font-sans">Nothing added.</li>
                    ) : (
                      diff.data.manifests_added.map((path) => <li key={path}>added {path}</li>)
                    )}
                  </ul>
                </div>
                <div className="min-w-0">
                  <span className="font-semibold block mb-1">Removals</span>
                  <ul data-testid="diff-removed" className="space-y-1 text-destructive font-mono">
                    {diff.data.manifests_removed.length === 0 ? (
                      <li className="text-muted-foreground font-sans">Nothing removed.</li>
                    ) : (
                      diff.data.manifests_removed.map((path) => <li key={path}>removed {path}</li>)
                    )}
                  </ul>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-3 pt-2">
                <Badge variant="outline" data-testid="diff-health">
                  {healthWord(diff.data.left.healthy)} → {healthWord(diff.data.right.healthy)}
                </Badge>
                {diff.data.cluster_context_changed && (
                  <p data-testid="diff-context" className="font-mono text-muted-foreground">
                    These went to different clusters:{" "}
                    {diff.data.left.cluster_context ?? "unrecorded"} →{" "}
                    {diff.data.right.cluster_context ?? "unrecorded"}
                  </p>
                )}
              </div>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
