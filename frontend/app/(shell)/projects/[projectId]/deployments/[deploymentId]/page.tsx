// SPDX-License-Identifier: Apache-2.0
"use client";

import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { DeploymentPage } from "@/features/deployments/DeploymentPage";
import type { ProjectResponse } from "@/features/projects/types";

export default function OneDeploymentPage() {
  const { projectId, deploymentId } = useParams<{ projectId: string; deploymentId: string }>();
  const project = useQuery({
    queryKey: queryKeys.projects.detail(projectId),
    queryFn: () => api.get<ProjectResponse>(`/projects/${projectId}`),
    retry: false,
  });
  return (
    <DeploymentPage
      // What is open or typed belongs to one deployment, and the next one starts afresh.
      key={deploymentId}
      projectId={projectId}
      projectName={project.data?.name ?? "This project"}
      deploymentId={deploymentId}
    />
  );
}
