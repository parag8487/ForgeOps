// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import Link from "next/link";
import { ApiProblemError, api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";

/** Where the project's files are. The server decides it in one place, `core/project_source.py`. */
export interface ProjectSourceInfo {
  state:
    | "waiting"
    | "approval"
    | "copying"
    | "failed"
    | "reading"
    | "gone"
    | "unread"
    | "empty"
    | "here";
  folder: string;
  repository: string;
  agent_connected: boolean;
  /** Set only when the agent was started for another folder than the project's. */
  agent_folder: string;
  files: number;
  problem: string;
  can_fetch: boolean;
  busy: boolean;
}

/** Asked again while something can still happen by itself, so nobody has to reload the page. */
export function useProjectSource(projectId: string) {
  const queryClient = useQueryClient();
  const source = useQuery({
    queryKey: queryKeys.projects.source(projectId),
    queryFn: () => api.get<ProjectSourceInfo>(`/projects/${projectId}/source`),
    enabled: projectId !== "",
    retry: false,
    refetchInterval: (query) => (query.state.data?.state === "here" ? false : 2_500),
  });
  const before = useRef<string | undefined>(undefined);
  const state = source.data?.state;
  useEffect(() => {
    if (before.current && before.current !== state && state === "here") {
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.codebase.all });
    }
    before.current = state;
  }, [state, queryClient]);
  return source;
}

function told(source: ProjectSourceInfo): { title: string; text: string; button?: string } {
  const { repository, folder, agent_folder: other } = source;
  switch (source.state) {
    case "waiting":
      return {
        title: "This project is still on GitHub",
        text: source.agent_connected
          ? `I copy ${repository} to ${folder} on your computer and read it then. That starts by itself in a moment.`
          : `It has to be on your computer first. As soon as the ForgeOps agent runs there, ${repository} is copied to ${folder} and read, all by itself.`,
        button: "Get and read the project",
      };
    case "approval":
      return {
        title: "Copying it needs a yes first",
        text: `One of your rules asks for an approval before ${repository} is copied to your computer.`,
      };
    case "copying":
      return {
        title: "Copying the project to your computer…",
        text: `${repository} is on its way to ${folder}. It is read right afterwards, and you can leave this page.`,
      };
    case "failed":
      return {
        title: "The project could not be copied",
        text: `${repository} was to be copied to ${folder}.`,
        button: "Try again",
      };
    case "reading":
      return {
        title: "Reading the project…",
        text: "The agent goes through its files on your computer. The score appears here when that is done.",
      };
    case "gone":
      return {
        title: "The folder of this project is gone",
        text: source.can_fetch
          ? `${folder} does not exist on your computer any more. I can get it from GitHub again (${repository}).`
          : `${folder} does not exist on your computer any more. Put it back there, and read it again.`,
        button: source.can_fetch ? "Get it again" : "Read the project",
      };
    case "empty":
      return {
        title: "I found no files",
        text: other
          ? `The agent was started for ${other}, and this project is in ${folder}. Start it for that folder.`
          : `The agent looked in ${folder} and found nothing it can read.`,
        button: source.can_fetch ? "Get and read the project" : "Read the project",
      };
    case "here":
      return { title: "The project is on your computer", text: `${source.files} files were read.` };
    case "unread":
    default:
      return {
        title: "I have not read this project yet",
        text: "So I cannot say anything about it. Let me go through its files first. That happens on your computer, through the ForgeOps agent.",
        button: "Read the project",
      };
  }
}

/** What there is to know and to do before a project can be scored or deployed. Shows nothing once its files are read. */
export function ProjectSource({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const source = useProjectSource(projectId);
  const bring = useMutation({
    mutationFn: () => api.post<ProjectSourceInfo>(`/projects/${projectId}/source`),
    onSuccess: (now) => queryClient.setQueryData(queryKeys.projects.source(projectId), now),
  });
  if (source.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Looking where the project is…
      </p>
    );
  }
  const now = source.data;
  if (!now) return <Trouble error={source.error} />;
  if (now.state === "here") return null;
  const { title, text, button } = told(now);
  const away = !now.agent_connected && !now.busy && now.state !== "approval";
  return (
    <div className="space-y-3 text-sm" data-testid="project-source" data-state={now.state}>
      <div role="status" className="space-y-1">
        <p className="flex items-center gap-2 font-semibold">
          {now.busy ? <Loader2 aria-hidden className="size-4 animate-spin" /> : null}
          {title}
        </p>
        <p className="break-words">{text}</p>
      </div>
      {now.problem && now.state === "failed" ? (
        <p role="alert" className="break-words text-destructive">
          {now.problem}
        </p>
      ) : null}
      {now.state === "failed" && /not empty|differs from/.test(now.problem) ? (
        <p>
          Nothing in that folder was touched. Move what is in it somewhere else and try again, or{" "}
          <Link href="/projects" className="font-medium underline underline-offset-4">
            add the repository again with another folder
          </Link>
          .
        </p>
      ) : null}
      {away ? (
        <p data-testid="agent-away">
          The ForgeOps agent is not running on your computer.{" "}
          <Link
            href={`/pairing?project=${projectId}`}
            className="font-medium underline underline-offset-4"
          >
            Show me how to start it
          </Link>
          .
        </p>
      ) : null}
      {now.state === "approval" ? (
        <Button asChild size="sm">
          <Link href="/approvals">Go to the approvals</Link>
        </Button>
      ) : null}
      {button ? (
        <Button
          type="button"
          size="sm"
          data-testid="scan-first"
          disabled={bring.isPending || away}
          onClick={() => bring.mutate()}
        >
          {bring.isPending ? "Starting…" : button}
        </Button>
      ) : null}
      {bring.error ? <Trouble error={bring.error} /> : null}
    </div>
  );
}

function Trouble({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblemError ? error.problem : null;
  return (
    <p role="alert" className="text-sm text-destructive">
      {problem?.detail ?? problem?.title ?? "ForgeOps does not answer. Is it running?"}
    </p>
  );
}
