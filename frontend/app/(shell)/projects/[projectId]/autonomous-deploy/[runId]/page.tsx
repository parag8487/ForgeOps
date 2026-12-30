// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { AlertCircle, ArrowLeft } from "lucide-react";
import { RunView } from "@/features/deployments/RunView";
import { useRun } from "@/features/deployments/useRun";

interface ProjectBrief {
  id: string;
  name: string;
}

export default function AutonomousDeployRunPage() {
  const params = useParams<{ projectId: string; runId: string }>();
  const projectId = params?.projectId ?? "";
  const runId = params?.runId ?? "";

  const projectQuery = useQuery({
    queryKey: ["projects", projectId, "detail"],
    queryFn: () => api.get<ProjectBrief>(`/projects/${projectId}`),
    enabled: Boolean(projectId),
    retry: false,
  });

  const { run: runQuery, log, lost } = useRun(projectId, runId);

  if (runQuery.isLoading) {
    return (
      <div data-testid="pipeline-page-skeleton" className="space-y-8 w-full pb-16">
        {/* Without the name of the stage: what is replaced while the pages change would end the movement. */}
        <div className="stage space-y-5 p-6" style={{ viewTransitionName: "none" }}>
          <div className="flex items-center justify-between">
            <Skeleton className="h-7 w-64 bg-stage-2" />
            <Skeleton className="h-9 w-28 bg-stage-2" />
          </div>
          <Skeleton className="h-44 w-full bg-stage-2" />
          <Skeleton className="h-8 w-full bg-stage-2" />
        </div>
        <div className="grid gap-8 lg:grid-cols-[1.15fr_1fr]">
          <Skeleton className="h-64 rounded-xl" />
          <Skeleton className="h-64 rounded-xl" />
        </div>
      </div>
    );
  }

  if (runQuery.isError || !runQuery.data) {
    const errorMsg =
      runQuery.error instanceof Error
        ? runQuery.error.message
        : `Autonomous deployment run '${runId}' could not be loaded.`;

    return (
      <div data-testid="pipeline-page-error" className="space-y-6 w-full max-w-3xl py-12">
        <div className="fg-note is-bad space-y-4">
          <div className="flex items-center gap-3 text-bad">
            <AlertCircle className="size-6 shrink-0" />
            <div>
              <h2 className="fg-h2">This deployment could not be loaded</h2>
              <p className="text-xs mt-1">{errorMsg}</p>
            </div>
          </div>

          <div className="pt-2">
            <Button variant="outline" size="sm" asChild>
              <Link href={`/projects/${projectId}`}>
                <ArrowLeft className="mr-1.5 size-4" />
                Back to the project
              </Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <RunView
      key={runId}
      projectId={projectId}
      projectName={projectQuery.data?.name || "your project"}
      run={runQuery.data}
      log={log}
      lost={lost}
    />
  );
}
