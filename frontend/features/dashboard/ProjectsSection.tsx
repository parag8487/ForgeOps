// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { AsyncState } from "@/components/ui/async-state";
import { Button } from "@/components/ui/button";
import { MiniRoute } from "@/components/forge/DeployLine";
import {
  ProjectMap,
  destinationKeyOf,
  destinationLabelOf,
  type MapProject,
} from "@/components/forge/ProjectMap";
import type { Place } from "@/features/deployments/Everywhere";
import { NOT_ENDED } from "@/features/deployments/states";
import { indexSummary, type ProjectResponse } from "@/features/projects/types";

export function ProjectsSection({
  projects,
  places,
  isPending,
  error,
}: {
  projects: readonly ProjectResponse[];
  places: readonly Place[];
  isPending: boolean;
  error: Error | null;
}) {
  const [viewMode, setViewMode] = useState<"map" | "list">("map");
  const [placeFilter, setPlaceFilter] = useState<string>("all");

  const destinationKeys = useMemo(
    () => [...new Set(places.map((p) => destinationKeyOf(p)))],
    [places],
  );

  const mapProjects: MapProject[] = useMemo(() => {
    return projects.slice(0, 8).map((project) => {
      const mine = places.filter((p) => p.project_id === project.id);
      const hasWarm = mine.some((p) => NOT_ENDED.includes(p.newest?.status ?? ""));
      const hasBad = mine.some((p) => {
        const s = p.running?.status ?? p.newest?.status ?? "";
        return s === "failed" || s === "degraded";
      });
      const stateText = hasWarm
        ? "Being deployed"
        : hasBad
          ? "Needs attention"
          : mine.length > 0
            ? `${mine.length} ${mine.length === 1 ? "place" : "places"}`
            : indexSummary(project.indexed_file_count);
      return {
        id: project.id,
        name: project.name,
        state: stateText,
        href: `/projects/${project.id}`,
        mood: hasBad ? "bad" : hasWarm ? "warm" : mine.length > 0 ? "ok" : "idle",
      };
    });
  }, [projects, places]);

  const visibleProjects = useMemo(() => {
    if (placeFilter === "all") return projects;
    const ids = new Set(
      places.filter((p) => destinationKeyOf(p) === placeFilter).map((p) => p.project_id),
    );
    return projects.filter((p) => ids.has(p.id));
  }, [projects, places, placeFilter]);

  const showMap = viewMode === "map" && places.length > 0;

  return (
    <section aria-labelledby="projects-heading" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-baseline gap-4">
          <h2 id="projects-heading" className="text-[1.2rem] font-medium tracking-[-0.018em]">
            Your projects
          </h2>
          <Link
            href="/projects"
            className="text-sm text-ink-2 underline underline-offset-4 hover:text-ink"
          >
            All of them
          </Link>
        </div>

        <div className="flex flex-wrap items-center gap-4">
          {!showMap && destinationKeys.length > 1 ? (
            <div className="flex flex-wrap gap-3 text-sm" role="group" aria-label="Filter by place">
              {["all", ...destinationKeys].map((key) => (
                <button
                  key={key}
                  type="button"
                  aria-pressed={placeFilter === key}
                  onClick={() => setPlaceFilter(key)}
                  className={`border-b-2 pb-1 transition-colors ${
                    placeFilter === key
                      ? "border-ink text-ink"
                      : "border-transparent text-ink-2 hover:text-ink"
                  }`}
                >
                  {key === "all" ? "All" : destinationLabelOf(key)}
                </button>
              ))}
            </div>
          ) : null}

          {places.length > 0 ? (
            <div className="hidden sm:block">
              <div className="fg-seg" role="group" aria-label="Show projects as">
                <button
                  type="button"
                  aria-pressed={viewMode === "map"}
                  onClick={() => setViewMode("map")}
                >
                  Map
                </button>
                <button
                  type="button"
                  aria-pressed={viewMode === "list"}
                  onClick={() => setViewMode("list")}
                >
                  List
                </button>
              </div>
            </div>
          ) : null}
        </div>
      </div>

      <AsyncState
        isPending={isPending}
        error={error}
        isEmpty={projects.length === 0}
        emptyMessage="There is no project yet."
        label="projects"
      >
        {showMap ? (
          <div className="hidden sm:block">
            <ProjectMap
              projects={mapProjects}
              places={places}
              onFilterPlace={(key) => {
                setViewMode("list");
                setPlaceFilter(key);
              }}
            />
          </div>
        ) : null}

        <ul className={`divide-y divide-rule border-t border-rule ${showMap ? "sm:hidden" : ""}`}>
          {visibleProjects.map((project) => {
            const mine = places.filter((p) => p.project_id === project.id);
            const dests = [...new Set(mine.map((p) => destinationKeyOf(p)))];
            const failed = mine
              .filter((p) => {
                const s = p.running?.status ?? p.newest?.status ?? "";
                return s === "failed" || s === "degraded";
              })
              .map((p) => destinationKeyOf(p));
            return (
              <li
                key={project.id}
                className="grid items-center gap-4 py-4 md:grid-cols-[minmax(0,1.4fr)_140px_minmax(0,1fr)_auto]"
              >
                <div className="min-w-0">
                  <Link
                    href={`/projects/${project.id}`}
                    className="text-[1.05rem] font-medium tracking-tight text-ink no-underline underline-offset-4 hover:underline"
                  >
                    {project.name}
                  </Link>
                  <p className="text-sm text-ink-2">{indexSummary(project.indexed_file_count)}</p>
                </div>
                <div className="hidden md:block">
                  {dests.length > 0 ? (
                    <MiniRoute places={dests} failedIds={failed} />
                  ) : (
                    <span className="text-xs text-ink-2">Not deployed</span>
                  )}
                </div>
                <p className="truncate text-sm text-ink-2">
                  {dests.length > 0 ? dests.map(destinationLabelOf).join(", ") : "No places yet"}
                </p>
                <div className="flex items-center gap-2">
                  <Button asChild size="sm">
                    <Link href={`/projects/${project.id}/deploy`}>Deploy</Link>
                  </Button>
                  <Button asChild size="sm" variant="outline">
                    <Link href={`/readiness?project=${project.id}`}>Readiness</Link>
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      </AsyncState>
    </section>
  );
}
