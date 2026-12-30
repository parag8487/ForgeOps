// SPDX-License-Identifier: Apache-2.0
"use client";

import { useOverview } from "@/features/live/useCurrentRun";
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

const COUNTS = ["", "One", "Two", "Three", "Four", "Five", "Six"];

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
  const everywhere = useOverview();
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
    const out: { id: string; created_at: string | null; status: string; minutes: number | null }[] =
      [];
    for (const q of historyQueries) {
      for (const dep of q.data?.deployments ?? []) {
        if (seen.has(dep.id)) continue;
        seen.add(dep.id);
        const took =
          dep.created_at && dep.completed_at
            ? (Date.parse(dep.completed_at) - Date.parse(dep.created_at)) / 60_000
            : null;
        out.push({
          id: dep.id,
          created_at: dep.created_at,
          status: dep.status,
          minutes: took !== null && took >= 0 ? took : null,
        });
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
  const waitingIds = (waiting.data?.change_sets ?? []).map((one) => one.id);
  const pending = waitingIds.length;

  // One run may be on its way to several places, and is still one deployment.
  const underWay = new Set([
    ...(everywhere.data?.runs ?? []).map((one) => one.project_id),
    ...places
      .filter((one) => NOT_ENDED.includes(one.newest?.status ?? ""))
      .map((one) => one.project_id),
  ]);
  const asked = places.filter((one) =>
    ["planned", "pending_approval"].includes(one.newest?.status ?? ""),
  ).length;

  const troubledPlaces = places.filter((p) => {
    const status = p.running?.status ?? p.newest?.status ?? "";
    return status === "failed" || status === "degraded";
  });

  const attentionCount =
    needs.filter((n) => n.done === false).length + (pending > 0 ? 1 : 0) + troubledPlaces.length;

  const headlineTop =
    underWay.size > 0
      ? `${underWay.size === 1 ? "One deployment is" : `${COUNTS[underWay.size] ?? underWay.size} deployments are`} ${asked >= underWay.size ? "waiting" : "running"}.`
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
        : `${COUNTS[attentionCount] ?? attentionCount} things need you.`;

  const primaryHref = next
    ? next.href
    : latestProjects.length === 1
      ? `/projects/${latestProjects[0].id}/deploy`
      : "/deploy";

  return (
    <div>
      <section className="fg-hello">
        <h1 className="fg-h1 text-ink" aria-live="polite">
          {headlineTop}
          <span className="block text-ink-2">{headlineSub}</span>
        </h1>

        {next ? (
          <Link href={next.href} data-testid="next-step" className="fg-askbar">
            <span className="min-w-0">
              <span className="block text-sm font-medium text-ink">{next.title}</span>
              <span className="block text-xs text-ink-2">{next.action}</span>
            </span>
            <i aria-hidden>
              <ArrowRight className="size-[18px]" />
            </i>
          </Link>
        ) : known ? (
          <Link href={primaryHref} data-testid="next-step" className="fg-askbar">
            <span>Tell the engineer what to deploy</span>
            <i aria-hidden>
              <ArrowRight className="size-[18px]" />
            </i>
          </Link>
        ) : (
          <div className="fg-askbar">Looking at what is connected…</div>
        )}
      </section>

      <DashboardStage />

      <section className="fg-two">
        <NeedsYou
          needs={needs}
          waiting={waitingIds}
          troubledPlaces={troubledPlaces}
          projectNames={projectNames}
        />

        <div className="space-y-6">
          <div>
            <div className="fg-sec-head">
              <h2 className="fg-h2">Last 14 days</h2>
              <span className="text-ink-2">
                {historyLoading
                  ? "Loading…"
                  : historyPartial
                    ? `${chartEvents.length} loaded (partial)`
                    : `${chartEvents.length} recorded in all`}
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

      <div className="mt-12">
        <ProjectsSection
          projects={latestProjects}
          places={places}
          isPending={projects.isPending}
          error={projects.error}
        />
      </div>

      <footer
        data-testid="health-panel"
        className="mt-12 border-t border-rule pt-6 text-sm text-ink-2"
      >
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
