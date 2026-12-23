// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { ProjectPicker } from "@/components/ui/project-picker";
import type { CodebaseStatus, ProjectPage } from "@/features/projects/types";
import { AgentConnectPanel } from "@/features/agent/AgentConnectPanel";

/**
 * From nothing to something that runs, in the order the steps need each other. Steps 1 to 5 are looked up and ticked by
 * what the server answers. Steps 6 and 7 are the user's to do, and are linked, not ticked.
 */

interface DevicePage {
  devices: {
    id: string;
    project_id: string;
    status: string;
    heartbeat_fresh: boolean | null;
  }[];
}

/** `action` is something the user does. Nothing could be looked up that would mean "done". */
type StepState = "done" | "todo" | "checking" | "action";

export default function OnboardingPage() {
  const [projectId, setProjectId] = useState("");

  const projects = useQuery({
    queryKey: queryKeys.projects.list(100),
    queryFn: () => api.get<ProjectPage>("/projects?limit=100"),
    retry: false,
  });

  const devices = useQuery({
    queryKey: queryKeys.devices.list(),
    queryFn: () => api.get<DevicePage>("/agents/devices?limit=100"),
    retry: false,
  });

  const index = useQuery({
    queryKey: queryKeys.codebase.status(projectId),
    queryFn: () => api.get<CodebaseStatus>(`/analysis/codebase/${projectId}/status`),
    enabled: projectId !== "",
    retry: false,
  });

  // The same question the server asks before it lets anything be changed.
  const bundle = useQuery({
    queryKey: ["policies", "active-bundle", projectId],
    queryFn: () =>
      api.get<{ digest: string | null; published_at: string | null }>(
        projectId === ""
          ? "/policies/active-bundle"
          : `/policies/active-bundle?project_id=${projectId}`,
      ),
    retry: false,
  });
  const activeDigest = bundle.data?.digest ?? null;

  // The agent writes into the folder it is started for, so the printed command names it.
  const selectedPath = projects.data?.projects?.find((p) => p.id === projectId)?.path;

  const hasProject = (projects.data?.projects.length ?? 0) > 0;
  const devicesForProject =
    projectId === "" ? [] : (devices.data?.devices ?? []).filter((d) => d.project_id === projectId);
  const pendingDevice = devicesForProject.some((d) => d.status === "pending");
  const activeDevice = devicesForProject.some((d) => d.status === "active");
  const indexed = index.data ? index.data.indexed_files > 0 : false;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Getting started</h1>
        <p className="mt-1 text-muted-foreground">
          Seven steps from an empty installation to something that runs. Each needs the one before
          it.
        </p>
      </div>

      <div className="rounded-lg border border-border bg-background p-4">
        <p className="text-sm font-medium">Which project are you setting up?</p>
        <p className="mt-1 text-xs text-muted-foreground">
          Everything from step 2 on belongs to one project, so what you see below is about this one.
        </p>
        <div className="mt-3">
          {hasProject ? (
            <ProjectPicker value={projectId} onChange={setProjectId} id="onboarding-project" />
          ) : (
            <p className="text-sm text-muted-foreground">There is none yet. Step 1 makes one.</p>
          )}
        </div>
      </div>

      <ol className="space-y-4" data-testid="onboarding-steps">
        <Step
          n={1}
          title="Add a project"
          state={hasProject ? "done" : "todo"}
          done="You have at least one project."
          todo="A folder on your computer, or a repository on GitHub that the agent fetches for you."
          href="/projects"
          hrefLabel="Add a project"
        />

        <Step
          n={2}
          title="Get a pairing code"
          state={projectId === "" ? "todo" : pendingDevice || activeDevice ? "done" : "todo"}
          done={
            activeDevice
              ? "Your computer is paired already. Another code is needed only for another computer."
              : "There is a code that has not been used yet."
          }
          todo="It connects one computer to this project. It is shown once and lasts five minutes, so get it when you are at that computer."
          href="/pairing"
          hrefLabel="Get a code"
        />

        <Step
          n={3}
          title="Start the agent"
          state={projectId === "" ? "todo" : activeDevice ? "done" : "todo"}
          done="The agent is paired with this project."
          todo="The agent is a small program on the computer where the project is. It reads the project, writes the files and runs Docker, kubectl and OpenTofu for you. The exact commands for your system are below."
          href="/pairing"
          hrefLabel="See your computers"
        />

        <Step
          n={4}
          title="Let the engineer read the project"
          state={
            projectId === "" ? "todo" : index.isPending ? "checking" : indexed ? "done" : "todo"
          }
          done={
            index.data ? `${index.data.indexed_files} files were read.` : "The project was read."
          }
          todo="The readiness score and every plan are made from the files themselves. Reading them again after you changed something is one click on the readiness page."
          href={projectId === "" ? "/readiness" : `/readiness?project=${projectId}`}
          hrefLabel="Read the project"
        />

        <Step
          n={5}
          title="Have rules for what may be changed"
          state={bundle.isPending ? "checking" : activeDigest ? "done" : "todo"}
          done={
            activeDigest
              ? "ForgeOps published its own rules when it started, and your agent decides by them."
              : ""
          }
          todo="ForgeOps publishes its own rules when it starts, and has not done so yet. Until then the agent refuses every change. You can publish them by hand on the policies page."
          href="/policies"
          hrefLabel="See the rules"
        />

        <Step
          n={6}
          title="Plan the deployment with the engineer"
          state="action"
          done=""
          todo="It starts from the readiness score. The engineer asks what you want, proposes only the files that needs, and writes the prompt when you ask for it. You can change every answer, every file and the prompt itself."
          href={projectId === "" ? "/deploy" : `/projects/${projectId}/deploy`}
          hrefLabel="Plan it"
          unknownNote="Nothing here to tick: the plan is kept with the project, and you can go back to it at any time."
        />

        <Step
          n={7}
          title="Deliver it"
          state="action"
          done=""
          todo="On the same page. Step by step, you put the files into your project and start each step yourself. Automatic does the same steps by itself, reads the error when one fails, corrects the file that caused it and tries again. The agent writes the files with a backup, so they can be taken back."
          href={projectId === "" ? "/deploy" : `/projects/${projectId}/deploy`}
          hrefLabel="Deploy"
          unknownNote="What was delivered, and whether it runs, is on the project's own page."
        />
      </ol>

      {/* The commands of step 3, for this computer. Outside the list, which counts only its own steps. */}
      {projectId === "" ? null : (
        <AgentConnectPanel projectId={projectId} workspacePath={selectedPath} />
      )}
    </div>
  );
}

function Step({
  n,
  title,
  state,
  done,
  todo,
  href,
  hrefLabel,
  unknownNote,
}: {
  n: number;
  title: string;
  state: StepState;
  done: string;
  todo: string;
  href: string;
  hrefLabel: string;
  unknownNote?: string;
}) {
  const badge = {
    done: "Done",
    todo: "Not yet",
    checking: "Checking…",
    action: "Your move",
  }[state];

  return (
    <li
      className="rounded-lg border border-border bg-background p-4"
      data-testid={`onboarding-step-${n}`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">
          {n}. {title}
        </h2>
        {/* The word, not a colour or an icon. A tick that a screen reader cannot read is not a status. */}
        <span
          data-testid={`step-${n}-state`}
          className={
            state === "done"
              ? "text-xs font-medium text-emerald-600"
              : state === "todo" || state === "action"
                ? // Amber for both: each is something the user still has to do. The difference is
                  // whether a check confirmed it, and the badge word carries that.
                  "text-xs font-medium text-amber-600"
                : "text-xs font-medium text-muted-foreground"
          }
        >
          {badge}
        </span>
      </div>

      <p className="mt-2 text-sm text-muted-foreground">{state === "done" ? done : todo}</p>

      {state === "action" && unknownNote ? (
        <p className="mt-1 text-xs text-muted-foreground">{unknownNote}</p>
      ) : null}

      <p className="mt-2">
        <Link
          href={href}
          className="text-xs underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {hrefLabel} →
        </Link>
      </p>
    </li>
  );
}
