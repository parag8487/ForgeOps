// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { onActivity } from "@/lib/activity";
import { api, ApiProblemError, queryKeys } from "@/lib/api";
import { projectIn, useCurrentProjectStore } from "@/lib/current-project";

/** The answers for a project one cannot work on, whatever the reason. A server that is starting is not among them. */
const NOT_THERE = [403, 404, 422];

/**
 * Notices that a project is not there any more: the one that was worked on last, or the one in the address.
 *
 * The server answers 403 for a deleted project, the same as for somebody else's, so that nobody can find out which ids
 * exist. Without this, every page kept asking for the deleted one and told its owner that they were not authorised.
 */
export function ProjectGuard({ children }: { children: React.ReactNode }) {
  const here = projectIn(usePathname() ?? "/");
  const chosen = useCurrentProjectStore((state) => state.projectId);
  const gone = useCurrentProjectStore((state) => state.gone);
  return (
    <>
      {here ? <Check key={here} projectId={here} /> : null}
      {chosen && chosen !== here ? <Check key={chosen} projectId={chosen} /> : null}
      {here && gone.includes(here) ? <Gone /> : children}
    </>
  );
}

function Check({ projectId }: { projectId: string }) {
  const forget = useCurrentProjectStore((state) => state.forget);
  const { error, refetch } = useQuery({
    queryKey: queryKeys.projects.detail(projectId),
    queryFn: () => api.get(`/projects/${projectId}`),
    retry: false,
  });
  useEffect(() => {
    if (error instanceof ApiProblemError && NOT_THERE.includes(error.problem.status))
      forget(projectId);
  }, [error, forget, projectId]);
  // A refused change can mean that somebody else deleted it while this page was open.
  useEffect(
    () => onActivity(({ status }) => void (NOT_THERE.includes(status) && refetch())),
    [refetch],
  );
  return null;
}

function Gone() {
  return (
    <div className="mx-auto max-w-xl space-y-3 py-10" data-testid="project-gone">
      <h1 className="text-2xl font-bold tracking-tight">This project is not here any more</h1>
      <p className="text-sm text-muted-foreground">
        It was probably deleted. If you added it again since then, it is a new project with a new
        address. Nothing is wrong with your account.
      </p>
      <Button asChild>
        <Link href="/projects">Go to your projects</Link>
      </Button>
    </div>
  );
}
