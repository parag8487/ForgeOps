// SPDX-License-Identifier: Apache-2.0
"use client";

import { More, PageHead, Section } from "@/components/ui/page";
import { Suspense, useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiProblemError, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { Button } from "@/components/ui/button";
import { ProjectPicker } from "@/components/ui/project-picker";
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
    <div className="fg-page">
      <PageHead
        title="Deployment readiness"
        actions={
          projectId && readiness.data?.indexed ? (
            <Button disabled={scan.isPending} onClick={() => scan.mutate()} variant="outline">
              {scan.isPending ? "Reading the project…" : "Read the project again"}
            </Button>
          ) : null
        }
      >
        How ready this project is to be deployed, measured from its own files.
      </PageHead>

      <div>
        <ProjectPicker
          value={projectId}
          onChange={(id) => {
            setProjectId(id);
            setScanMessage(null);
            setScanError(null);
          }}
          id="readiness-project"
        />
      </div>

      {scanMessage ? (
        <div role="status" className="border-l-2 border-ink pl-4 text-sm text-ink">
          {scanMessage}
        </div>
      ) : null}

      {scanError ? (
        <div role="alert" className="border-l-2 border-bad pl-4 text-sm text-bad">
          {scanError}
        </div>
      ) : null}

      {projectId && readiness.data && (!readiness.data.indexed || missing) ? (
        <div className="border-t border-rule pt-6">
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
          <div>
            <div className="fg-score">
              <p className="fg-score-figure" data-testid="readiness-score">
                {readiness.data.score}
                <span>/100</span>
              </p>
              <div className="min-w-0 flex-1 basis-64">
                <p className="fg-h2">{readiness.data.level}</p>
                <p className="mt-1 text-ink-2">
                  Measured from{" "}
                  <span data-testid="readiness-provenance">
                    {readiness.data.indexed
                      ? `${readiness.data.evaluated_paths} indexed path${
                          readiness.data.evaluated_paths === 1 ? "" : "s"
                        }`
                      : "Nothing — never scanned"}
                  </span>
                </p>
                <div className="fg-meter mt-4" aria-hidden>
                  <i style={{ width: `${readiness.data.score}%` }} />
                </div>
              </div>
            </div>

            <Section
              title="Category breakdown"
              about="Open one to see each check, the file behind it and why it matters."
            >
              <ReadinessBreakdown report={readiness.data} />
            </Section>

            <Section title="Summary">
              <p className="max-w-[65ch] text-sm text-ink-2">{readiness.data.summary_report}</p>
            </Section>

            {readiness.data.indexed ? (
              <div className="flex flex-wrap items-center justify-between gap-4 border-t border-rule pt-6">
                <p className="max-w-[65ch] text-sm text-ink-2">
                  The engineer turns this score into a plan and writes only the files it needs.
                </p>
                <Button asChild data-testid="plan-from-readiness">
                  <Link href={`/projects/${projectId}/deploy`}>Plan the deployment</Link>
                </Button>
              </div>
            ) : null}
          </div>
        ) : null}
      </AsyncState>

      <More title="How this works">
        <p>
          Measured strictly from the files the agent read. Once a deployment is planned, checks the
          plan does not need stop costing points. Ignored paths are left out and never add points.
        </p>
      </More>
    </div>
  );
}
