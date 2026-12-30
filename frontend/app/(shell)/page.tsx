// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo } from "react";
import Link from "next/link";
import { useQueries, useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { ActivityDaysChart } from "@/components/forge/ActivityDaysChart";
import { DashboardStage } from "@/features/dashboard/DashboardStage";
import { NeedsYou, type SetupNeed } from "@/features/dashboard/NeedsYou";
import { ProjectsSection } from "@/features/dashboard/ProjectsSection";
import type { Deployment } from "@/features/deployments/DeploymentDashboard";
import type { Place } from "@/features/deployments/Everywhere";
import { NOT_ENDED } from "@/features/deployments/states";
import type { ProjectPage } from "@/features/projects/types";

interface HealthEcho {
  status: string;
  version: string;
  commit: string;
}

interface Limits {
  reached: { model: string; requests: number | null; back_at: string | null }[];
  models: number;
  nothing_left: boolean;
}

export default function HomePage() {
  const health = useQuery({
    queryKey: queryKeys.health.status(),
    queryFn: () => api.get<HealthEcho>("/health"),
    retry: false,
  });
  const projects = useQuery({
    queryKey: queryKeys.projects.list(100),
    queryFn: () => api.get<ProjectPage>("/projects?limit=100"),
    retry: false,
  });
  const devices = useQuery({
    queryKey: queryKeys.devices.list(),
    queryFn: () =>
      api.get<{ devices: { status: string; heartbeat_fresh: boolean | null }[] }>(
        "/agents/devices?limit=100",
      ),
    retry: false,
  });
  const models = useQuery({
    queryKey: queryKeys.plans.models(),
    queryFn: () => api.get<{ available: boolean }[]>("/generation/models"),
    retry: false,
  });
  const waiting = useQuery({
    queryKey: queryKeys.approvals.list("pending_approval"),
    queryFn: () =>
      api.get<{ change_sets: { id: string }[] }>("/approvals?status=pending_approval&limit=50"),
    retry: false,
  });
  const everywhere = useQuery({
    queryKey: queryKeys.deployments.everywhere(),
    queryFn: () => api.get<{ places: Place[] }>("/deployments"),
    retry: false,
  });
  const limits = useQuery({
    queryKey: queryKeys.ai.limits(),
    queryFn: () => api.get<Limits>("/ai/limits"),
    retry: false,
  });

  const list = useMemo(() => projects.data?.projects ?? [], [projects.data?.projects]);
  const places = useMemo(() => everywhere.data?.places ?? [], [everywhere.data?.places]);

  const latestProjects = useMemo(
    () =>
      [...list]
        .filter((p) => p.archived_at === null)
        .sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? "")),
    [list],
  );

  // Fetch full real deployment lists per project so "Last 14 days" reflects history, not just newest/running.
  const historyQueries = useQueries({
    queries: latestProjects.map((project) => ({
      queryKey: queryKeys.deployments.list(project.id),
      queryFn: () => api.get<{ deployments: Deployment[] }>(`/projects/${project.id}/deployments`),
      retry: false,
      staleTime: 30_000,
    })),
  });

  const { chartEvents, historyLoading, historyPartial } = useMemo(() => {
    const seen = new Set<string>();
    const out: { id: string; created_at: string | null; status: string }[] = [];
    for (const q of historyQueries) {
      for (const dep of q.data?.deployments ?? []) {
        if (seen.has(dep.id)) continue;
        seen.add(dep.id);
        out.push({ id: dep.id, created_at: dep.created_at, status: dep.status });
      }
    }
    const anyPending = historyQueries.some((q) => q.isPending);
    const anyError = historyQueries.some((q) => q.isError);
    const truncated = list.length >= 100;
    return {
      chartEvents: out,
      historyLoading: latestProjects.length > 0 && anyPending && out.length === 0,
      historyPartial: anyError || truncated,
    };
  }, [historyQueries, latestProjects.length, list.length]);

  const projectNames = useMemo(() => new Map(list.map((p) => [p.id, p.name])), [list]);

  const needs: SetupNeed[] = [
    {
      id: "model",
      done: models.data ? models.data.some((m) => m.available) : null,
      title: "Give the engineer an AI model",
      why: "It thinks with Google Gemini. You need a key, which is free to start with.",
      href: "/models",
      action: "Add the key",
    },
    {
      id: "project",
      done: projects.data ? list.length > 0 : null,
      title: "Add a project",
      why: "A folder on your computer, or a repository on GitHub.",
      href: "/projects",
      action: "Add a project",
    },
    {
      id: "agent",
      done: devices.data ? devices.data.devices.some((d) => d.heartbeat_fresh === true) : null,
      title: "Connect your computer",
      why: "The ForgeOps agent reads the project where it is, writes the files and runs Docker, kubectl and OpenTofu.",
      href: "/pairing",
      action: "Connect it",
    },
  ];

  const next = needs.find((need) => need.done === false);
  const known = needs.every((need) => need.done !== null);
  const pending = waiting.data?.change_sets.length ?? 0;

  const featuredPlace = useMemo(() => {
    const activePlace = places.find((p) => NOT_ENDED.includes(p.newest?.status ?? ""));
    return activePlace ?? places[0] ?? null;
  }, [places]);

  const troubledPlaces = places.filter((p) => {
    const status = p.running?.status ?? p.newest?.status ?? "";
    return status === "failed" || status === "degraded";
  });

  const stageActive = featuredPlace
    ? NOT_ENDED.includes((featuredPlace.newest ?? featuredPlace.running)?.status ?? "")
    : false;

  const attentionCount =
    needs.filter((n) => n.done === false).length + (pending > 0 ? 1 : 0) + troubledPlaces.length;

  const headlineTop = stageActive
    ? "One deployment is running."
    : pending > 0
      ? `${pending === 1 ? "One change waits" : `${pending} changes wait`} for you.`
      : troubledPlaces.length > 0
        ? "A deployment needs attention."
        : next
          ? "One step is missing."
          : known
            ? "Everything is connected."
            : "Checking what is connected.";

  const headlineSub =
    attentionCount === 0
      ? known
        ? "Nothing needs you."
        : "Reading current state."
      : attentionCount === 1
        ? "One thing needs you."
        : `${["", "", "Two", "Three", "Four", "Five", "Six"][attentionCount] ?? attentionCount} things need you.`;

  const primaryHref = next
    ? next.href
    : latestProjects.length === 1
      ? `/projects/${latestProjects[0].id}/deploy`
      : "/deploy";

  return (
    <div className="space-y-12 pb-8">
      <section className="grid items-end gap-8 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <h1 className="fg-h1 text-ink">
          {headlineTop}
          <span className="mt-1 block text-ink-2">{headlineSub}</span>
        </h1>

        {next ? (
          <Link
            href={next.href}
            data-testid="next-step"
            className="flex min-h-[68px] w-full items-center justify-between gap-4 rounded-2xl border border-rule-2 bg-surface py-3 pl-5 pr-3 text-left no-underline transition-colors hover:border-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <span className="min-w-0">
              <span className="block text-sm font-medium text-ink">{next.title}</span>
              <span className="block text-xs text-ink-2">{next.action}</span>
            </span>
            <span
              aria-hidden
              className="grid size-10 shrink-0 place-items-center rounded-[10px] bg-ink text-paper"
            >
              <ArrowRight className="size-[18px]" />
            </span>
          </Link>
        ) : known ? (
          <Link
            href={primaryHref}
            data-testid="next-step"
            className="flex min-h-[68px] w-full items-center justify-between gap-4 rounded-2xl border border-rule-2 bg-surface py-3 pl-5 pr-3 text-left text-ink-2 no-underline transition-colors hover:border-ink hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <span>Tell the engineer what to deploy</span>
            <span
              aria-hidden
              className="grid size-10 shrink-0 place-items-center rounded-[10px] bg-ink text-paper"
            >
              <ArrowRight className="size-[18px]" />
            </span>
          </Link>
        ) : (
          <div className="flex min-h-[68px] w-full items-center justify-between rounded-2xl border border-rule bg-surface px-5 text-sm text-ink-2">
            Looking at what is connected…
          </div>
        )}
      </section>

      <DashboardStage featuredPlace={featuredPlace} projectNames={projectNames} />

      <section className="grid gap-12 lg:grid-cols-[minmax(0,1.75fr)_minmax(0,1fr)]">
        <NeedsYou needs={needs} pending={pending} troubledPlaces={troubledPlaces} />

        <div className="space-y-6">
          <div>
            <div className="mb-3 flex items-baseline justify-between gap-4">
              <h2 className="fg-h2">Last 14 days</h2>
              <span className="fg-mono text-ink-2">
                {historyLoading
                  ? "Loading…"
                  : historyPartial
                    ? `${chartEvents.length} loaded (partial)`
                    : `${chartEvents.length} recorded`}
              </span>
            </div>
            {historyLoading ? (
              <p className="border-t border-rule pt-4 text-sm text-ink-2">
                Reading deployment history…
              </p>
            ) : (
              <ActivityDaysChart events={chartEvents} />
            )}
          </div>

          {limits.data && limits.data.reached.length > 0 ? (
            <div className="border-t border-rule pt-4 text-sm">
              <p className="font-medium text-bad">
                {limits.data.nothing_left
                  ? "AI request limit reached"
                  : `AI limit reached on ${limits.data.reached.length} of ${limits.data.models} models`}
              </p>
              <p className="mt-1 text-ink-2">
                {limits.data.reached.map((r) => r.model).join(", ")}.{" "}
                <Link href="/models" className="text-ink underline underline-offset-4">
                  Manage keys
                </Link>
              </p>
            </div>
          ) : null}
        </div>
      </section>

      <ProjectsSection
        projects={latestProjects}
        places={places}
        isPending={projects.isPending}
        error={projects.error}
      />

      <footer data-testid="health-panel" className="border-t border-rule pt-6 text-xs text-ink-2">
        {health.data ? (
          <span className="flex flex-wrap items-center gap-2.5">
            <Badge variant={health.data.status === "ok" ? "success" : "warning"}>
              {health.data.status === "ok" ? "ForgeOps is running" : health.data.status}
            </Badge>
            <span>Version {health.data.version}</span>
            {health.data.commit && health.data.commit !== "unknown" ? (
              <code className="fg-mono">{health.data.commit.slice(0, 12)}</code>
            ) : null}
          </span>
        ) : health.error ? (
          <span role="alert" className="text-bad">
            The ForgeOps server does not answer.
          </span>
        ) : null}
      </footer>
    </div>
  );
}
