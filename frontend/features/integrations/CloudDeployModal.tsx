// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { EnvironmentChoice } from "@/features/engineer/Values";
import { cn } from "@/lib/utils";
import {
  defaultGitHub,
  GitHubDestination,
  gitHubProblem,
  slugOf,
  VercelDestination,
  type GitHubConfig,
  type VercelConfig,
} from "./Destinations";
import { useGitHubLink } from "./GitHubConnection";
import { useVercelLink } from "./VercelConnection";

const WHERE = [
  { id: "github", title: "GitHub" },
  { id: "vercel", title: "Vercel" },
] as const;

/**
 * The project as it is, sent to one place, for when nothing has to be planned. It is the same run as every automatic
 * deployment, so it is watched, stopped and repaired the same way.
 */
export function CloudDeployModal({
  projectId,
  projectName,
  repoUrl,
  isOpen,
  onClose,
}: {
  projectId: string;
  projectName: string;
  repoUrl?: string | null;
  isOpen: boolean;
  onClose: () => void;
}) {
  const router = useRouter();
  const [where, setWhere] = useState<"github" | "vercel">("github");
  const [github, setGithub] = useState<GitHubConfig>(() => defaultGitHub(projectName, repoUrl));
  const [vercel, setVercel] = useState<VercelConfig>({
    project_name: slugOf(projectName),
    production_deploy: false,
  });
  const [environmentId, setEnvironmentId] = useState("");
  const gitHubLink = useGitHubLink();
  const vercelLink = useVercelLink();

  // An earlier version kept the Vercel token in this browser, where any script could read it.
  useEffect(() => localStorage.removeItem("forgeops_vercel_token"), []);

  const send = useMutation({
    mutationFn: async () => {
      const run = await api.post<{ id: string }>(`/projects/${projectId}/autonomous-deploy`, {
        strategy: `${where}_only`,
        environment_id: environmentId || null,
        ...(where === "github" ? { github_config: github } : { vercel_config: vercel }),
      });
      await api.post(`/projects/${projectId}/autonomous-deploy/${run.id}/start`);
      return run.id;
    },
    onSuccess: (id) => router.push(`/projects/${projectId}/autonomous-deploy/${id}`),
  });
  const connected = where === "github" ? gitHubLink.data?.connected : vercelLink.data?.connected;
  const wrong =
    where === "github"
      ? gitHubProblem(github, gitHubLink.data?.login)
      : vercel.project_name.trim() === ""
        ? "Give the Vercel project a name."
        : null;

  return (
    <Dialog open={isOpen} onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent className="max-h-[90dvh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Send the project as it is</DialogTitle>
          <DialogDescription>
            Without planning anything first. Secrets and everything your .gitignore names stay on
            your computer.
          </DialogDescription>
        </DialogHeader>
        <div role="radiogroup" aria-label="Where to" className="flex gap-2">
          {WHERE.map((one) => (
            <button
              key={one.id}
              type="button"
              role="radio"
              aria-checked={where === one.id}
              onClick={() => setWhere(one.id)}
              className={cn(
                "rounded-md border px-4 py-2 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                where === one.id ? "border-primary bg-primary/5" : "border-border hover:bg-muted",
              )}
            >
              {one.title}
            </button>
          ))}
        </div>
        {where === "github" ? (
          <GitHubDestination value={github} onChange={setGithub} />
        ) : (
          <div className="space-y-4">
            <VercelDestination value={vercel} onChange={setVercel} />
            <EnvironmentChoice
              projectId={projectId}
              value={environmentId}
              onChange={setEnvironmentId}
            />
            <p className="text-sm text-muted-foreground">
              Vercel gets the variables and secrets stored for this environment.
            </p>
          </div>
        )}
        {send.error ? <Problem text={problemText(send.error)} /> : null}
        <div className="flex justify-end gap-3 border-t border-border pt-4">
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            data-testid="send-project"
            disabled={send.isPending || !connected || wrong !== null}
            onClick={() => send.mutate()}
          >
            {send.isPending
              ? "Starting…"
              : where === "github"
                ? github.publishing_mode === "pull_request" && github.repository_mode === "existing"
                  ? "Open the pull request"
                  : "Send it to GitHub"
                : "Deploy to Vercel"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
