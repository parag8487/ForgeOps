// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CircleCheck, Circle, GitPullRequestArrow } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EngineerSays } from "@/features/engineer/parts";
import { indexSummary, type ProjectPage } from "@/features/projects/types";

interface HealthEcho {
  status: string;
  version: string;
  commit: string;
}

interface Need {
  id: string;
  done: boolean | null;
  title: string;
  why: string;
  href: string;
  action: string;
}

/** What is there, what is missing before something can be deployed, and what waits for the user. All of it is asked for. */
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

  const list = projects.data?.projects ?? [];
  const needs: Need[] = [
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
  const latest = [...list]
    .filter((p) => p.archived_at === null)
    .sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? ""))
    .slice(0, 6);

  return (
    <div className="mx-auto w-full max-w-5xl space-y-10 pb-24">
      <header className="space-y-4">
        <h1 className="text-3xl font-bold tracking-tight">Home</h1>
        <EngineerSays>
          {next ? (
            <>
              <p className="text-base">
                {list.length === 0
                  ? "Welcome. I am the DevOps engineer you work with here, and this comes first:"
                  : "One thing is missing before I can deploy anything:"}{" "}
                <strong className="font-semibold">{next.title.toLowerCase()}</strong>. {next.why}
              </p>
              <Button asChild data-testid="next-step">
                <Link href={next.href}>{next.action}</Link>
              </Button>
            </>
          ) : known ? (
            <>
              <p className="text-base">
                Everything is connected. Tell me what to deploy, and I read it, ask what you want,
                and plan the rest with you.
              </p>
              <Button asChild data-testid="next-step">
                <Link href={latest.length === 1 ? `/projects/${latest[0].id}/deploy` : "/deploy"}>
                  Deploy something
                </Link>
              </Button>
            </>
          ) : (
            <p className="text-base text-muted-foreground">Looking at what is connected…</p>
          )}
        </EngineerSays>
      </header>

      {pending > 0 ? (
        <Link
          href="/approvals"
          data-testid="waiting-for-you"
          className="flex items-center justify-between gap-4 rounded-xl border border-amber-500/40 bg-amber-500/5 p-4 text-sm hover:bg-amber-500/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="flex items-center gap-3">
            <GitPullRequestArrow className="size-4 text-amber-600" />
            <span>
              <strong>{pending}</strong> {pending === 1 ? "change waits" : "changes wait"} for your
              decision
            </span>
          </span>
          <ArrowRight className="size-4" />
        </Link>
      ) : null}

      <section aria-labelledby="ready-heading" className="space-y-3">
        <h2 id="ready-heading" className="text-lg font-semibold">
          What is connected
        </h2>
        <ul className="divide-y divide-border rounded-xl border border-border bg-card">
          {needs.map((need) => (
            <li
              key={need.id}
              data-testid={`need-${need.id}`}
              data-done={need.done === null ? "unknown" : String(need.done)}
              className="flex items-center justify-between gap-4 px-5 py-3.5 text-sm"
            >
              <span className="flex items-center gap-3">
                {need.done ? (
                  <CircleCheck className="size-4 text-emerald-600" aria-label="Done" />
                ) : (
                  <Circle
                    className="size-4 text-muted-foreground/50"
                    aria-label={need.done === null ? "Not known" : "Missing"}
                  />
                )}
                {need.title}
              </span>
              <Link
                href={need.href}
                className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
              >
                {need.done ? "Look at it" : need.action}
              </Link>
            </li>
          ))}
        </ul>
        <p className="text-xs text-muted-foreground">
          New here?{" "}
          <Link href="/onboarding" className="underline underline-offset-4 hover:text-foreground">
            Getting started
          </Link>{" "}
          goes through it in order.
        </p>
      </section>

      <section aria-labelledby="projects-heading" className="space-y-3">
        <div className="flex items-baseline justify-between">
          <h2 id="projects-heading" className="text-lg font-semibold">
            Your projects
          </h2>
          <Link href="/projects" className="text-sm underline underline-offset-4">
            All of them
          </Link>
        </div>
        <AsyncState
          isPending={projects.isPending}
          error={projects.error}
          isEmpty={latest.length === 0}
          emptyMessage="There is no project yet."
          label="projects"
        >
          <ul className="grid gap-4 sm:grid-cols-2">
            {latest.map((project) => (
              <li
                key={project.id}
                className="flex flex-col justify-between gap-4 rounded-xl border border-border bg-card p-5"
              >
                <div className="space-y-1">
                  <Link
                    href={`/projects/${project.id}`}
                    className="font-semibold underline-offset-4 hover:underline"
                  >
                    {project.name}
                  </Link>
                  <p className="text-xs text-muted-foreground">
                    {indexSummary(project.indexed_file_count)}
                  </p>
                </div>
                <div className="flex gap-2">
                  <Button asChild size="sm">
                    <Link href={`/projects/${project.id}/deploy`}>Deploy</Link>
                  </Button>
                  <Button asChild size="sm" variant="outline">
                    <Link href={`/readiness?project=${project.id}`}>Readiness</Link>
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </AsyncState>
      </section>

      <footer data-testid="health-panel" className="text-xs text-muted-foreground">
        {health.data ? (
          <span className="flex flex-wrap items-center gap-2">
            <Badge variant={health.data.status === "ok" ? "success" : "warning"}>
              {health.data.status === "ok" ? "ForgeOps is running" : health.data.status}
            </Badge>
            Version {health.data.version}
            {health.data.commit && health.data.commit !== "unknown" ? (
              <code>{health.data.commit.slice(0, 12)}</code>
            ) : null}
          </span>
        ) : health.error ? (
          <span role="alert" className="text-destructive">
            The ForgeOps server does not answer.
          </span>
        ) : null}
      </footer>
    </div>
  );
}
