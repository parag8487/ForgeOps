// SPDX-License-Identifier: Apache-2.0
"use client";

import { PageHead } from "@/components/ui/page";
import { Suspense } from "react";
import { useParams, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import type { ProjectResponse } from "@/features/projects/types";
import { PlanFlow } from "@/features/engineer/PlanFlow";

/** Planning and carrying out a deployment. Both ways of working are this one page. */
export default function DeployPage() {
  return (
    <Suspense>
      <Deploy />
    </Suspense>
  );
}

function Deploy() {
  const { projectId } = useParams<{ projectId: string }>();
  const asked = useSearchParams();
  const wanted = asked.get("mode");
  const project = useQuery({
    queryKey: queryKeys.projects.detail(projectId),
    queryFn: () => api.get<ProjectResponse>(`/projects/${projectId}`),
    retry: false,
  });
  return (
    <div className="fg-page">
      <PageHead
        title={`Deploy ${project.data?.name ?? "this project"}`}
        back={{ href: `/projects/${projectId}`, label: project.data?.name ?? "This project" }}
      >
        The engineer reads your project, asks what you want and writes only the files it needs.
      </PageHead>
      <AsyncState
        isPending={project.isPending}
        error={project.error}
        isEmpty={!project.data}
        label="project"
      >
        {project.data ? (
          <PlanFlow
            project={project.data}
            startMode={wanted === "automatic" || wanted === "manual" ? wanted : undefined}
            startWish={asked.get("wish") ?? undefined}
          />
        ) : null}
      </AsyncState>
    </div>
  );
}
