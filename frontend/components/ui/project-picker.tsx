// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { useCurrentProjectStore } from "@/lib/current-project";

/** Choose one of the projects there are. An id that does not exist cannot be typed, because there is nothing to type. */

interface ProjectSummary {
  id: string;
  name: string;
  archived_at?: string | null;
}

interface ProjectPage {
  projects: ProjectSummary[];
  next_cursor: string | null;
}

const PAGE_SIZE = 100;

export function ProjectPicker({
  value,
  onChange,
  id = "project-picker",
  label = "Project",
}: {
  value: string;
  onChange: (next: string) => void;
  id?: string;
  label?: string;
}) {
  const projects = useQuery({
    queryKey: queryKeys.projects.list(PAGE_SIZE),
    queryFn: () => api.get<ProjectPage>(`/projects?limit=${PAGE_SIZE}`),
    retry: false,
  });

  // Memoised because the effect below depends on it: a fresh array literal on every render would
  // re-run the effect on every render.
  // A project that was deleted a moment ago is still in the list that is being fetched again.
  const gone = useCurrentProjectStore((state) => state.gone);
  const rows = useMemo(
    () => (projects.data?.projects ?? []).filter((row) => !gone.includes(row.id)),
    [projects.data, gone],
  );

  // Select the newest project once the list arrives, so the panel below has something real to show
  // rather than an empty state that looks like a failure. Only when nothing is chosen yet: a
  // reselection on every refetch would fight the operator.
  useEffect(() => {
    if (value === "" && rows.length > 0) onChange(rows[0].id);
  }, [value, rows, onChange]);

  // An archived project is not in the list, and can still be the one that is worked on. Without its own entry the browser
  // would show the first project's name while the page is about this one.
  const outside = value !== "" && projects.isSuccess && !rows.some((row) => row.id === value);
  const other = useQuery({
    queryKey: queryKeys.projects.detail(value),
    queryFn: () => api.get<ProjectSummary>(`/projects/${value}`),
    enabled: outside,
    retry: false,
  });

  if (projects.isPending) {
    return (
      <p role="status" aria-live="polite" className="text-sm text-muted-foreground">
        Loading projects…
      </p>
    );
  }

  // A failure to LIST is reported here rather than swallowed, because the panel below would
  // otherwise blame the project for an error that belongs to the list request.
  if (projects.error) {
    return (
      <p role="alert" className="text-sm text-destructive">
        The project list could not be read, so no project can be chosen. The panel below has nothing
        to act on until it can.
      </p>
    );
  }

  if (rows.length === 0 && !outside) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        There are no projects yet. Add one on the{" "}
        <Link className="underline underline-offset-4" href="/projects">
          Projects
        </Link>{" "}
        page.
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
      <div className="flex-1">
        <label htmlFor={id} className="block text-sm font-medium">
          {label}
        </label>
        <select
          id={id}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className="mt-1 w-full rounded-md border border-border bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {outside ? (
            <option value={value}>
              {other.data
                ? `${other.data.name}${other.data.archived_at ? " (archived)" : ""}`
                : "Looking for the project…"}
            </option>
          ) : null}
          {rows.map((project) => (
            <option key={project.id} value={project.id}>
              {project.name}
              {/* Two projects may have one name, and only then does the id tell anybody anything. */}
              {rows.some((other) => other.name === project.name && other.id !== project.id)
                ? ` (${project.id.slice(0, 8)})`
                : ""}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}
