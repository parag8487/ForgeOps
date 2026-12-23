// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense } from "react";
import Link from "next/link";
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
    <div className="mx-auto w-full max-w-4xl space-y-6 pb-24">
      <div>
        <nav aria-label="Breadcrumb" className="flex gap-2 text-xs text-muted-foreground">
          <Link href="/projects" className="underline-offset-4 hover:underline">
            Projects
          </Link>
          <span aria-hidden>/</span>
          <Link href={`/projects/${projectId}`} className="underline-offset-4 hover:underline">
            {project.data?.name ?? "This project"}
          </Link>
        </nav>
        <h1 className="mt-2 text-2xl font-bold tracking-tight">
          Deploy {project.data?.name ?? "this project"}
        </h1>
        <p className="mt-1 max-w-prose text-sm text-muted-foreground">
          An experienced DevOps engineer reads your project, asks what you want, and writes only the
          files that needs.
        </p>
      </div>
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
