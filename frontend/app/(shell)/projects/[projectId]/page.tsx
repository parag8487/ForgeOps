// SPDX-License-Identifier: Apache-2.0
"use client";

import { canAsk } from "@/features/answers/answers";
import { AnswerChart } from "@/features/answers/AnswerChart";
import { Swap, useSoftState } from "@/components/layout/motion";
import { BackLink, Facts, Section } from "@/components/ui/page";
import { Suspense, useState } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { Button } from "@/components/ui/button";
import { ProjectStageCard, type ProjectLane } from "@/components/forge/ProjectStageCard";
import { CodebaseIndexPanel } from "@/features/codebase/CodebaseIndexPanel";
import { DeploymentDashboard, type Deployment } from "@/features/deployments/DeploymentDashboard";
import { DevToolsPanel } from "@/features/devtools/DevToolsPanel";
import {
  NotificationBell,
  NotificationPreferences,
} from "@/features/notifications/NotificationBell";
import { DockerDashboard } from "@/features/hostops/DockerDashboard";
import { ReleaseTimeline } from "@/features/releases/ReleaseTimeline";
import { KubernetesDashboard } from "@/features/hostops/KubernetesDashboard";
import { EnvironmentManager } from "@/features/environments/EnvironmentManager";
import { ChangeHistoryTimeline } from "@/features/approvals/ChangeHistoryTimeline";
import { SecretVault, type SecretRefUI } from "@/features/vault/SecretVault";
import {
  categoryLabel,
  indexSummary,
  type ActivityFeedItem,
  type ProjectResponse,
  type ReadinessReport,
} from "@/features/projects/types";
import { stateOf } from "@/features/deployments/states";
import { onDay } from "@/lib/when";
import { CloudDeployModal } from "@/features/integrations/CloudDeployModal";

function laneSentence(lane: ProjectLane): string {
  const name = lane.name.charAt(0).toUpperCase() + lane.name.slice(1);
  switch (lane.status) {
    case "applied":
      return lane.removes ? `${name} is taken down.` : `${name} runs.`;
    case "applying":
      return lane.removes ? `${name} is being taken down.` : `${name} is being delivered.`;
    case "planning":
      return `${name} is being worked out.`;
    case "planned":
      return `${name} waits for your yes.`;
    case "pending_approval":
      return `${name} waits for a confirmation.`;
    case "degraded":
      return `${name} is delivered, and does not run.`;
    case "failed":
      return `${name} failed.`;
    case "discarded":
      return `${name} was not carried out.`;
    default:
      return `${name}: ${stateOf(lane.status, lane.removes).label}.`;
  }
}

/** Everything about one project, by what somebody comes for. Only the open part asks the server for anything. */
const PARTS = [
  { id: "overview", label: "Overview" },
  { id: "environments", label: "Environments" },
  { id: "values", label: "Values" },
  { id: "files", label: "Files" },
  { id: "computer", label: "Containers" },
  { id: "notifications", label: "Notifications" },
] as const;

/** What it is, where it runs, and its parts below. */
export default function ProjectDetailPage() {
  return (
    <Suspense>
      <ProjectDetail />
    </Suspense>
  );
}

function ProjectDetail() {
  const params = useParams<{ projectId: string }>();
  const projectId = params.projectId;
  const asked = useSearchParams().get("part");
  const part = PARTS.find((one) => one.id === asked) ?? PARTS[0];
  const [cloudDeployOpen, setCloudDeployOpen] = useState(false);

  const project = useQuery({
    queryKey: queryKeys.projects.detail(projectId),
    queryFn: () => api.get<ProjectResponse>(`/projects/${projectId}`),
    retry: false,
  });

  const deployments = useQuery({
    queryKey: queryKeys.deployments.list(projectId),
    queryFn: () => api.get<{ deployments: Deployment[] }>(`/projects/${projectId}/deployments`),
    retry: false,
  });

  const envs = useQuery({
    queryKey: queryKeys.environments.list(projectId),
    queryFn: () =>
      api.get<{ environments: { id: string; name: string }[] }>(
        `/projects/${projectId}/environments`,
      ),
    retry: false,
  });

  const lanes: ProjectLane[] = (() => {
    const envNames = new Map((envs.data?.environments ?? []).map((e) => [e.id, e.name]));
    const all = deployments.data?.deployments ?? [];
    return [...new Set(all.map((d) => d.environment_id))].map((id) => {
      const mine = all.filter((d) => d.environment_id === id);
      const newest = mine[0];
      // What was last carried out says what is there, unless it took everything away.
      const done = mine.find((d) => d.status === "applied" || d.status === "degraded");
      const there = done && !done.delivery?.destroy ? done : undefined;
      const report = ((there ?? newest).report ?? {}) as { address?: string };
      return {
        id: newest.id,
        name: envNames.get(id) ?? newest.delivery?.title ?? "Environment",
        address: report.address ?? null,
        status: newest.status,
        removes: Boolean(newest.delivery?.destroy),
        live: there?.status === "applied",
        href: `/projects/${projectId}/deployments/${newest.id}`,
      };
    });
  })();

  const [chosen, setChosen] = useSoftState<string | null>(null);
  const lane = lanes.find((one) => one.id === chosen) ?? lanes.find((one) => one.live) ?? lanes[0];

  const summary = project.data
    ? lanes.length > 0
      ? lanes.length <= 3
        ? lanes.map(laneSentence).join(" ")
        : `${lanes.slice(0, 2).map(laneSentence).join(" ")} ${lanes.length - 2} more ${lanes.length - 2 === 1 ? "environment" : "environments"}.`
      : indexSummary(project.data.indexed_file_count)
    : "Loading project details…";

  return (
    <div className="fg-page">
      <BackLink href="/projects" label="All projects" />

      <ProjectStageCard
        title={project.data?.name ?? "Project"}
        summary={summary}
        lanes={lanes}
        selected={lane?.id}
        onSelect={setChosen}
        actions={
          <>
            <Button
              size="sm"
              asChild
              className="border-steel-0 bg-stage-ink text-stage hover:bg-stage-ink/90"
            >
              <Link href={`/projects/${projectId}/deploy`}>Deploy</Link>
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => setCloudDeployOpen(true)}
              className="border-steel-0 text-stage-ink hover:bg-stage-2"
            >
              Send to GitHub or Vercel
            </Button>
          </>
        }
      />

      <CloudDeployModal
        key={project.data?.id ?? "loading"}
        projectId={projectId}
        projectName={project.data?.name ?? "project"}
        repoUrl={project.data?.repo_url}
        isOpen={cloudDeployOpen}
        onClose={() => setCloudDeployOpen(false)}
      />

      <AsyncState
        isPending={project.isPending}
        error={project.error}
        isEmpty={!project.data}
        label="project"
      >
        {project.data ? (
          <div>
            <nav aria-label="Parts of this project" className="fg-tabs mt-8">
              {PARTS.map((one) => (
                <Link
                  key={one.id}
                  href={`/projects/${projectId}${one.id === "overview" ? "" : `?part=${one.id}`}`}
                  scroll={false}
                  aria-current={one.id === part.id ? "page" : undefined}
                  className="fg-tab"
                >
                  {one.label}
                </Link>
              ))}
            </nav>
            <Swap id={part.id}>
              {part.id === "overview" ? (
                <>
                  <div className="fg-two is-even mb-12 mt-0">
                    <div className="min-w-0">
                      {lane ? (
                        <Swap id={lane.id}>
                          <AnswersOf lane={lane} />
                        </Swap>
                      ) : (
                        <>
                          <h2 className="fg-h2">How fast it answers</h2>
                          <p className="mt-2 text-ink-2">
                            Once something runs, this shows how fast it answers.
                          </p>
                        </>
                      )}
                    </div>
                    <section aria-labelledby="versions" className="min-w-0">
                      <h2 id="versions" className="fg-h2 mb-4">
                        Deployments
                      </h2>
                      <DeploymentDashboard projectId={projectId} />
                    </section>
                  </div>
                  <Section title="Readiness">
                    <ReadinessSummary projectId={projectId} />
                  </Section>
                  <Section title="About it">
                    <ProjectFacts project={project.data} />
                  </Section>
                  <TagEditor project={project.data} />
                  <Section title="Activity">
                    <ProjectActivity projectId={projectId} />
                  </Section>
                </>
              ) : null}
              {part.id === "environments" ? (
                <>
                  <EnvironmentManager projectId={projectId} />
                  <ReleaseTimeline projectId={projectId} />
                </>
              ) : null}
              {part.id === "values" ? <ProjectSecrets projectId={projectId} /> : null}
              {part.id === "files" ? (
                <>
                  <Section
                    title="Change history"
                    about="Every set of files that was proposed for this project, newest first, and what became of it."
                    wide
                    first
                  >
                    <ChangeHistoryTimeline projectId={projectId} />
                  </Section>
                  <Section title="Codebase index" wide>
                    <CodebaseIndexPanel projectId={projectId} projectPath={project.data.path} />
                  </Section>
                </>
              ) : null}
              {part.id === "computer" ? (
                <>
                  <DockerDashboard projectId={projectId} />
                  <KubernetesDashboard projectId={projectId} />
                  <DevToolsPanel projectId={projectId} />
                </>
              ) : null}
              {part.id === "notifications" ? (
                <>
                  <NotificationBell projectId={projectId} />
                  <NotificationPreferences projectId={projectId} />
                </>
              ) : null}
            </Swap>
          </div>
        ) : null}
      </AsyncState>
    </div>
  );
}

/** The graph of the chosen place. It is about calls this browser makes, so it is only there where it can make them. */
function AnswersOf({ lane }: { lane: ProjectLane }) {
  const can = lane.live && canAsk(lane.address);
  return (
    <section aria-label={`How fast ${lane.name} answers`}>
      <div className="fg-sec-head">
        <h2 className="fg-h2">How fast {lane.name} answers</h2>
        {can ? <span className="text-ink-2">Measured by your browser</span> : null}
      </div>
      {can && lane.address ? (
        <AnswerChart key={lane.address} address={lane.address} name={lane.name} />
      ) : (
        <p className="mt-2 max-w-[56ch] text-ink-2">
          {lane.live
            ? "It has no address that a browser can ask, so there is no time to show."
            : "Nothing is running here, so there is nothing to measure."}
        </p>
      )}
    </section>
  );
}

function ProjectFacts({ project }: { project: ProjectResponse }) {
  return (
    <Facts
      items={[
        { label: "Folder", value: <span className="break-all">{project.path}</span> },
        {
          label: "Repository",
          value: <span className="break-all">{project.repo_url ?? "none recorded"}</span>,
        },
        {
          label: "Created",
          value: project.created_at ? (
            <time dateTime={project.created_at} title={project.created_at}>
              {onDay(project.created_at)}
            </time>
          ) : (
            "unknown"
          ),
        },
        {
          label: "State",
          value: project.archived_at ? `Archived ${onDay(project.archived_at)}` : "Active",
        },
      ]}
    />
  );
}

function TagEditor({ project }: { project: ProjectResponse }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.projects.all });
  };

  const add = useMutation({
    mutationFn: (tag: string) => api.put<ProjectResponse>(`/projects/${project.id}/tags`, { tag }),
    onSuccess: () => {
      setDraft("");
      invalidate();
    },
  });

  const remove = useMutation({
    mutationFn: (tag: string) =>
      api.delete<ProjectResponse>(`/projects/${project.id}/tags/${encodeURIComponent(tag)}`),
    onSuccess: invalidate,
  });

  return (
    <Section title="Tags" about="To find it again in the list.">
      <div className="space-y-4">
        <ul className="flex flex-wrap gap-2">
          {(project.tags ?? []).length === 0 ? (
            <li className="text-sm text-ink-2">No tags yet.</li>
          ) : (
            (project.tags ?? []).map((tag) => (
              <li key={tag}>
                <span className="fg-tag inline-flex items-center gap-1.5">
                  {tag}
                  <button
                    type="button"
                    onClick={() => remove.mutate(tag)}
                    disabled={remove.isPending}
                    data-testid={`remove-tag-${tag}`}
                    aria-label={`Remove tag ${tag}`}
                    className="text-ink-2 hover:text-bad focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  >
                    ×
                  </button>
                </span>
              </li>
            ))
          )}
        </ul>

        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            const trimmed = draft.trim();
            if (trimmed !== "") add.mutate(trimmed);
          }}
        >
          <label htmlFor="tag-draft" className="text-xs font-medium text-ink-2">
            Add a tag
          </label>
          <input
            id="tag-draft"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={64}
            placeholder="e.g. production"
            className="fg-field w-44"
          />
          <Button type="submit" size="sm" disabled={draft.trim() === "" || add.isPending}>
            Add
          </Button>
          <span className="text-xs text-ink-2">stored lower-cased</span>
        </form>
      </div>
    </Section>
  );
}

function ReadinessSummary({ projectId }: { projectId: string }) {
  const readiness = useQuery({
    queryKey: queryKeys.projects.readiness(projectId),
    queryFn: () => api.get<ReadinessReport>(`/projects/${projectId}/readiness`),
    retry: false,
  });

  return (
    <AsyncState
      isPending={readiness.isPending}
      error={readiness.error}
      isEmpty={!readiness.data}
      label="readiness"
    >
      {readiness.data ? (
        <div className="space-y-4">
          {!readiness.data.indexed ? (
            <div
              data-testid="detail-readiness-unscanned"
              className="border-l-2 border-rule-2 pl-4 text-sm"
            >
              <p className="font-medium text-ink">Not scanned.</p>
              <p className="mt-1 text-xs text-ink-2">
                Readiness is measured from the codebase index, and this project has none, so there
                is no score, not a score of zero. Pair an agent or scan the codebase in the index
                panel above.
              </p>
            </div>
          ) : (
            <div className="space-y-4">
              <div className="flex items-center gap-4">
                <div
                  data-testid="detail-readiness-score"
                  className="text-[2.6rem] font-medium leading-none tracking-[-0.05em] tabular-nums"
                >
                  {readiness.data.score}
                </div>
                <div>
                  <span className="text-sm font-medium text-ink">
                    Overall readiness score ({readiness.data.score}/100, {readiness.data.level})
                  </span>
                  <p className="text-xs text-ink-2">Measured from the files the agent read</p>
                </div>
              </div>

              {readiness.data.categories && Object.keys(readiness.data.categories).length > 0 && (
                <dl className="fg-facts">
                  {Object.entries(readiness.data.categories).map(([key, score]) => (
                    <div key={key}>
                      <dt>{categoryLabel(key)}</dt>
                      <dd className="tabular-nums">{score}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </div>
          )}
          <p className="text-xs pt-1">
            <Link
              href={`/readiness?project=${projectId}`}
              className="font-medium text-ink underline underline-offset-4 hover:opacity-80"
            >
              Open the full breakdown, with each check and why it matters →
            </Link>
          </p>
        </div>
      ) : null}
    </AsyncState>
  );
}

function ProjectSecrets({ projectId }: { projectId: string }) {
  const secrets = useQuery({
    queryKey: queryKeys.secrets.list(projectId),
    queryFn: () => api.get<SecretRefUI[]>(`/secrets?project_id=${projectId}`),
    retry: false,
  });

  return (
    <AsyncState isPending={secrets.isPending} error={secrets.error} label="secret references">
      <SecretVault secrets={secrets.data ?? []} projectId={projectId} />
    </AsyncState>
  );
}

function ProjectActivity({ projectId }: { projectId: string }) {
  const activity = useQuery({
    queryKey: queryKeys.projects.activity(projectId),
    queryFn: () => api.get<ActivityFeedItem[]>(`/projects/${projectId}/activity`),
    retry: false,
  });

  return (
    <AsyncState
      isPending={activity.isPending}
      error={activity.error}
      isEmpty={activity.data?.length === 0}
      emptyMessage="No governance events have been recorded against this project yet."
      label="activity"
    >
      <ul className="fg-rows">
        {activity.data?.map((item) => (
          <li key={item.id} className="py-3.5 text-sm">
            <div className="flex items-baseline justify-between gap-4">
              <span className="font-medium text-ink">{item.action}</span>
              <time className="fg-mono text-ink-2" dateTime={item.timestamp} title={item.timestamp}>
                {onDay(item.timestamp)}
              </time>
            </div>
            <p className="mt-1 text-xs text-ink-2">{item.details}</p>
          </li>
        ))}
      </ul>
    </AsyncState>
  );
}
