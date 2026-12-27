// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiProblemError, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { Button } from "@/components/ui/button";
import { ProjectPicker } from "@/components/ui/project-picker";
import { ReadinessRadarChart } from "@/features/readiness/RadarChart";
import { ReadinessBreakdown } from "@/features/readiness/ReadinessBreakdown";
import { ProjectSource, useProjectSource } from "@/features/projects/ProjectSource";
import { categoryLabel, type ReadinessReport } from "@/features/projects/types";
import { useProjectSelection } from "@/lib/current-project";

export default function ReadinessPage() {
  return (
    <Suspense>
      <Readiness />
    </Suspense>
  );
}

function Readiness() {
  const queryClient = useQueryClient();
  const [projectId, setProjectId] = useProjectSelection();
  const [scanMessage, setScanMessage] = useState<string | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);

  const readiness = useQuery({
    queryKey: queryKeys.projects.readiness(projectId),
    queryFn: () => api.get<ReadinessReport>(`/projects/${projectId}/readiness`),
    // Not fired without a project. It used to default to an invented id that is never created, so
    // this screen opened on a 403 every time -- a correct response (§4.2 makes "may not read" and
    // "does not exist" identical) to a request that should never have been made.
    enabled: projectId !== "",
    retry: false,
    refetchInterval: (query) => (query.state.data?.indexed ? 15_000 : 2_500),
  });

  const where = useProjectSource(projectId).data?.state;
  const missing = where !== undefined && where !== "here" && where !== "reading";

  const scan = useMutation({
    mutationFn: () =>
      api.post<{ status: string; result?: unknown }>(`/projects/${projectId}/scan`, undefined, {
        timeoutMs: 900_000,
      }),
    onSuccess: async () => {
      setScanError(null);
      setScanMessage("The project was read again, and this is its score now.");
      await queryClient.invalidateQueries({ queryKey: queryKeys.projects.readiness(projectId) });
    },
    onError: (error: unknown) => {
      setScanMessage(null);
      const problem = error instanceof ApiProblemError ? error.problem : null;
      if (problem?.type?.endsWith("device-not-connected")) {
        setScanError(
          "No agent is connected for this project. Start the ForgeOps agent on the computer where the project is, then try again.",
        );
        return;
      }
      setScanError(
        problem?.detail ??
          problem?.title ??
          "Scan request failed. Make sure your agent is running.",
      );
    },
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Deployment readiness</h1>
          <p className="mt-1 max-w-prose text-muted-foreground">
            How ready this project is to be deployed, measured from its own files. A deployment plan
            starts from here.
          </p>
        </div>
        {projectId && readiness.data?.indexed ? (
          <Button disabled={scan.isPending} onClick={() => scan.mutate()} variant="outline">
            {scan.isPending ? "Reading the project…" : "Read the project again"}
          </Button>
        ) : null}
      </div>

      <ProjectPicker
        value={projectId}
        onChange={(id) => {
          setProjectId(id);
          setScanMessage(null);
          setScanError(null);
        }}
        id="readiness-project"
      />

      {scanMessage ? (
        <div
          role="status"
          className="rounded-md border border-emerald-500/40 bg-emerald-500/10 p-3 text-sm text-emerald-600 dark:text-emerald-400"
        >
          {scanMessage}
        </div>
      ) : null}

      {scanError ? (
        <div
          role="alert"
          className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive"
        >
          {scanError}
        </div>
      ) : null}

      {projectId && readiness.data && (!readiness.data.indexed || missing) ? (
        <div className="rounded-xl border border-border bg-card p-5">
          <ProjectSource projectId={projectId} />
        </div>
      ) : null}

      <AsyncState
        isPending={readiness.isPending}
        error={readiness.error}
        isEmpty={!readiness.data}
        label="readiness report"
      >
        {readiness.data ? (
          <div className="space-y-6">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div className="rounded-lg border border-border bg-background p-4">
                <p className="text-xs uppercase tracking-wide text-muted-foreground">Score</p>
                <p className="mt-1 text-3xl font-bold" data-testid="readiness-score">
                  {readiness.data.score}
                  <span className="text-base font-normal text-muted-foreground">/100</span>
                </p>
              </div>
              <div className="rounded-lg border border-border bg-background p-4">
                <p className="text-xs uppercase tracking-wide text-muted-foreground">Level</p>
                <p className="mt-1 text-lg font-semibold">{readiness.data.level}</p>
              </div>
              {/*
                Scanned-or-not, on the face of the panel rather than only in the summary sentence.
                A score of zero from a real evaluation and a score of zero because nothing was
                measured are completely different facts, and the number alone cannot carry the
                difference.
              */}
              <div className="rounded-lg border border-border bg-background p-4">
                <p className="text-xs uppercase tracking-wide text-muted-foreground">
                  Measured from
                </p>
                <p className="mt-1 text-sm font-semibold" data-testid="readiness-provenance">
                  {readiness.data.indexed
                    ? `${readiness.data.evaluated_paths} indexed path${
                        readiness.data.evaluated_paths === 1 ? "" : "s"
                      }`
                    : "Nothing — never scanned"}
                </p>
              </div>
            </div>

            <ReadinessRadarChart
              scores={Object.entries(readiness.data.categories).map(([key, score]) => ({
                category: categoryLabel(key),
                score,
              }))}
            />

            <section aria-labelledby="breakdown-heading" className="space-y-3">
              <h2 id="breakdown-heading" className="text-lg font-semibold">
                Category breakdown
              </h2>
              <p className="text-sm text-muted-foreground">
                Each category expands into the individual checks behind its score, with the indexed
                path that satisfied it and why the check exists.
              </p>
              <ReadinessBreakdown report={readiness.data} />
            </section>

            <div className="rounded-lg border border-border bg-background p-4">
              <h2 className="text-sm font-semibold">Summary</h2>
              <p className="mt-2 text-sm text-muted-foreground">{readiness.data.summary_report}</p>
            </div>

            {readiness.data.indexed ? (
              <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-border bg-card p-5">
                <p className="max-w-prose text-sm">
                  The engineer turns this score into a plan: it asks where you want to run it and
                  how, and writes only the files that needs. Not every finding has to be fixed.
                </p>
                <Button asChild data-testid="plan-from-readiness">
                  <Link href={`/projects/${projectId}/deploy`}>Plan the deployment</Link>
                </Button>
              </div>
            ) : null}
          </div>
        ) : null}
      </AsyncState>

      <aside className="rounded-lg border border-border bg-muted/30 p-4 text-xs leading-relaxed text-muted-foreground">
        <p className="font-medium text-foreground">Where the score comes from</p>
        <p className="mt-1.5 max-w-prose">
          From the files the agent read, and from nothing else. Each check names the file it was
          answered by. Once a deployment is planned, what that plan does not need stops costing
          points, and says why. Paths you ignore in the project&apos;s settings are left out, and a
          setting can never add a point.
        </p>
      </aside>
    </div>
  );
}
