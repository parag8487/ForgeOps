// SPDX-License-Identifier: Apache-2.0
"use client";

import { ago } from "@/lib/when";
import { AnswerSpark } from "@/features/answers/AnswerChart";
import { Swap, useSoftState } from "@/components/layout/motion";
import { useMemo } from "react";
import Link from "next/link";
import { AsyncState } from "@/components/ui/async-state";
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
  const [view, setView] = useSoftState<{ mode: "map" | "list"; place: string }>({
    mode: "map",
    place: "all",
  });
  const { mode: viewMode, place: placeFilter } = view;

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
          <h2 id="projects-heading" className="fg-h2">
            Your projects
          </h2>
          <Link href="/projects" className="fg-quiet-link">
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
                  onClick={() => setView({ mode: "list", place: key })}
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
                  onClick={() => setView({ mode: "map", place: "all" })}
                >
                  Map
                </button>
                <button
                  type="button"
                  aria-pressed={viewMode === "list"}
                  onClick={() => setView({ mode: "list", place: placeFilter })}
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
        <Swap id={showMap ? "map" : `list-${placeFilter}`}>
          {showMap ? (
            <div className="hidden sm:block">
              <ProjectMap
                projects={mapProjects}
                places={places}
                onFilterPlace={(key) => setView({ mode: "list", place: key })}
              />
            </div>
          ) : null}
          <ul className={showMap ? "sm:hidden" : undefined} data-testid="dashboard-projects">
            {visibleProjects.map((project) => {
              const mine = places.filter((p) => p.project_id === project.id);
              const dests = [...new Set(mine.map((p) => destinationKeyOf(p)))];
              const failed = mine
                .filter((p) =>
                  ["failed", "degraded"].includes((p.running ?? p.newest)?.status ?? ""),
                )
                .map((p) => destinationKeyOf(p));
              const state = mapProjects.find((one) => one.id === project.id);
              const when = mine
                .map((p) => p.newest?.created_at ?? "")
                .sort()
                .at(-1);
              return (
                <li key={project.id}>
                  <Link href={`/projects/${project.id}`} className="fg-line-row group">
                    <span className="min-w-0">
                      <strong>{project.name}</strong>
                      <span className="block truncate text-ink-2">
                        {project.tags.join(", ") || indexSummary(project.indexed_file_count)}
                      </span>
                    </span>
                    <span className="route">
                      {dests.length > 0 ? <MiniRoute places={dests} failedIds={failed} /> : null}
                    </span>
                    <span className="where">
                      {dests.length > 0 ? dests.map(destinationLabelOf).join(", ") : "Not deployed"}
                    </span>
                    <span className="spark">
                      <AnswerSpark
                        address={mine.find((p) => p.running?.address)?.running?.address ?? null}
                      />
                    </span>
                    <span
                      className={
                        state?.mood === "bad"
                          ? "state text-bad"
                          : state?.mood === "warm"
                            ? "state text-hot-ink"
                            : "state text-ink-2"
                      }
                    >
                      {dests.length > 0 ? state?.state : ""}
                    </span>
                    <span className="when text-ink-2">{when ? ago(when) : ""}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </Swap>
      </AsyncState>
    </section>
  );
}
