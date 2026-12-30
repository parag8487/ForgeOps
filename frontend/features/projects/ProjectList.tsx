// SPDX-License-Identifier: Apache-2.0
"use client";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Star, MoreHorizontal } from "lucide-react";
import { Button } from "@/components/ui/button";
import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { onDay } from "@/lib/when";
import { indexSummary, type ProjectResponse } from "./types";

/**
 * One row per project: its tags, its favourite star, its real index state, and a link to its detail.
 *
 * WHAT THIS REPLACES
 * The old component took `{ id, name, repository, readinessScore }` and the page filled
 * `readinessScore` with the literal `0` for every project. So every project displayed a zero score,
 * regardless of the score the backend would have computed, and nothing on screen distinguished "we
 * scored it and it scored zero" from "nobody has ever scanned this". A number that is not the number
 * is worse than no number, because it looks like information.
 *
 * There is no score here now. `indexed_file_count` is a fact the list endpoint can produce cheaply,
 * and it answers the question the score was standing in for — "is there anything to score yet?".
 * The score itself is on the detail page, where exactly one `ReadinessEngine` evaluation runs. See
 * `hydrate_projects` in the backend for why the list does not run twenty-five of them.
 *
 * It also stopped being a master/detail pane. The old version kept a `selectedId` and rendered
 * "Viewing details for X" beside the list — a detail pane that showed the name it already had. Real
 * detail is a route now, so it is linkable, refreshable and shareable.
 */
export function ProjectList({
  projects,
  onArchive,
  onDelete,
}: {
  projects: ProjectResponse[];
  /** Opens the archive confirmation. Held by the parent because it owns the dialog state. */
  onArchive?: (project: ProjectResponse) => void;
  onDelete?: (project: ProjectResponse) => void;
}) {
  const queryClient = useQueryClient();

  const favourite = useMutation({
    // PUT to star, DELETE to unstar. Both are idempotent server-side, so a double click is not an
    // error — which matters for a control people click quickly.
    mutationFn: ({ id, next }: { id: string; next: boolean }) =>
      next
        ? api.put<ProjectResponse>(`/projects/${id}/favourite`)
        : api.delete<ProjectResponse>(`/projects/${id}/favourite`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.projects.all }),
  });

  return (
    <ul className="fg-rows" data-testid="project-list">
      {projects.map((project) => (
        <li key={project.id} className="fg-row" data-testid={`project-${project.id}`}>
          <button
            type="button"
            // `aria-pressed` rather than two labels: this is one toggle in two states, and a screen reader should hear
            // the state rather than infer it from a changing name.
            aria-pressed={project.favourite}
            aria-label={`${project.favourite ? "Remove" : "Add"} ${project.name} ${
              project.favourite ? "from" : "to"
            } your favourites`}
            onClick={() => favourite.mutate({ id: project.id, next: !project.favourite })}
            disabled={favourite.isPending}
            data-testid={`favourite-${project.id}`}
            className="fg-star"
          >
            <Star className="size-[18px]" aria-hidden />
          </button>
          <div className="min-w-0 flex-1 basis-64">
            <h3 className="fg-row-title">
              <Link
                href={`/projects/${project.id}`}
                className="underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {project.name}
              </Link>
              <span
                data-testid={`tags-${project.id}`}
                className="flex flex-wrap gap-1 font-normal tracking-normal"
              >
                {project.tags.length === 0 ? (
                  <span className="sr-only">none</span>
                ) : (
                  project.tags.map((tag) => (
                    <span key={tag} className="fg-tag">
                      {tag}
                    </span>
                  ))
                )}
              </span>
            </h3>
            <p className="fg-row-text truncate">{project.repo_url ?? project.path}</p>
          </div>
          <p className="fg-row-meta">
            <span data-testid={`index-${project.id}`}>
              {indexSummary(project.indexed_file_count)}
            </span>
            {project.archived_at ? (
              <>
                {", archived "}
                <time dateTime={project.archived_at} title={project.archived_at}>
                  {onDay(project.archived_at)}
                </time>
              </>
            ) : null}
          </p>
          <div className="flex items-center gap-1">
            <Button asChild variant="outline" size="sm">
              <Link href={`/projects/${project.id}/deploy`} aria-label={`Deploy ${project.name}`}>
                Deploy
              </Link>
            </Button>
            {onArchive || onDelete ? (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`More for ${project.name}`}
                    data-testid={`more-${project.id}`}
                  >
                    <MoreHorizontal />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {onArchive ? (
                    <DropdownMenuItem
                      onSelect={() => onArchive(project)}
                      data-testid={`archive-${project.id}`}
                    >
                      {project.archived_at ? "Restore" : "Archive"}
                    </DropdownMenuItem>
                  ) : null}
                  {onDelete ? (
                    <DropdownMenuItem
                      onSelect={() => onDelete(project)}
                      data-testid={`delete-${project.id}`}
                      className="text-bad focus:text-bad"
                    >
                      Delete
                    </DropdownMenuItem>
                  ) : null}
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </div>
        </li>
      ))}
    </ul>
  );
}
