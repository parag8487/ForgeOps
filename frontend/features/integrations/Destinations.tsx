// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { Input } from "@/components/ui/input";
import { validateGitBranchName } from "@/lib/git-validation";
import { validateNewRepoName } from "@/lib/repo-validation";
import { cn } from "@/lib/utils";
import { useGitHubLink } from "./GitHubConnection";
import { RepositoryPicker, type RepositoryItem } from "./RepositoryPicker";
import { useVercelLink } from "./VercelConnection";

/** Where a push goes, as the server's `GitHubConfigRequest` takes it. */
export interface GitHubConfig {
  repository_mode: "existing" | "new";
  repository_visibility: "private" | "public";
  branch_mode: "existing" | "new";
  repository_name: string;
  target_branch: string | null;
  publishing_mode: "direct_push" | "pull_request";
  commit_message: string;
}

export interface VercelConfig {
  project_name: string;
  production_deploy: boolean;
}

/** `owner/name` of a GitHub address, or an empty string. */
export function repositoryOf(url: string | null | undefined): string {
  const match = /github\.com[/:]([^/\s]+)\/([^/\s]+?)(?:\.git)?\/?$/.exec(url ?? "");
  return match ? `${match[1]}/${match[2]}` : "";
}

export function slugOf(name: string): string {
  return (
    name
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 60) || "project"
  );
}

/** The safe start: a pull request where the project already lives, a new private repository where it lives nowhere. */
export function defaultGitHub(
  projectName: string,
  repoUrl: string | null | undefined,
): GitHubConfig {
  const known = repositoryOf(repoUrl);
  return {
    repository_mode: known ? "existing" : "new",
    repository_visibility: "private",
    branch_mode: "existing",
    repository_name: known || slugOf(projectName),
    target_branch: known ? null : "main",
    publishing_mode: known ? "pull_request" : "direct_push",
    commit_message: "Add the deployment prepared with ForgeOps",
  };
}

export function gitHubProblem(
  config: GitHubConfig,
  login: string | null | undefined,
): string | null {
  if (config.repository_mode === "new") {
    const name = validateNewRepoName(config.repository_name, login);
    if (name.error) return name.error;
  } else if (!/^[^/\s]+\/[^/\s]+$/.test(config.repository_name)) {
    return "Choose the repository.";
  }
  return config.target_branch ? validateGitBranchName(config.target_branch) : null;
}

function Choice({
  name,
  checked,
  onPick,
  title,
  detail,
}: {
  name: string;
  checked: boolean;
  onPick: () => void;
  title: string;
  detail: string;
}) {
  return (
    <label
      className={cn(
        "flex cursor-pointer gap-3 rounded-lg border p-3 text-sm has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
        checked ? "border-primary bg-primary/5" : "border-border hover:bg-muted/40",
      )}
    >
      <input
        type="radio"
        name={name}
        checked={checked}
        onChange={onPick}
        className="mt-1 size-4 shrink-0"
      />
      <span>
        <span className="block font-medium">{title}</span>
        <span className="block text-muted-foreground">{detail}</span>
      </span>
    </label>
  );
}

export function GitHubDestination({
  value,
  onChange,
}: {
  value: GitHubConfig;
  onChange: (next: GitHubConfig) => void;
}) {
  const link = useGitHubLink();
  const [picked, setPicked] = useState<RepositoryItem | null>(null);
  if (link.data && !link.data.connected) {
    return (
      <p className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
        No GitHub account is connected yet, so nothing can be sent there.{" "}
        <Link href="/settings/integrations" className="font-medium underline underline-offset-4">
          Connect GitHub
        </Link>
      </p>
    );
  }
  const set = (change: Partial<GitHubConfig>) => onChange({ ...value, ...change });
  const problem = value.repository_name ? gitHubProblem(value, link.data?.login) : null;
  return (
    <div className="space-y-4" data-testid="github-destination">
      {link.data?.login ? (
        <p className="text-sm text-muted-foreground">
          As <strong className="text-foreground">@{link.data.login}</strong>
        </p>
      ) : null}
      <div className="grid gap-2 sm:grid-cols-2">
        <Choice
          name="repository-mode"
          checked={value.repository_mode === "existing"}
          onPick={() =>
            set({
              repository_mode: "existing",
              repository_name: picked?.full_name ?? "",
              target_branch: null,
              publishing_mode: "pull_request",
            })
          }
          title="A repository I have"
          detail="Your project already lives on GitHub, or an empty one is waiting for it."
        />
        <Choice
          name="repository-mode"
          checked={value.repository_mode === "new"}
          onPick={() =>
            set({
              repository_mode: "new",
              repository_name: "",
              target_branch: "main",
              publishing_mode: "direct_push",
            })
          }
          title="A new repository"
          detail="Created in your account, with the whole project in it."
        />
      </div>
      {value.repository_mode === "existing" ? (
        value.repository_name ? (
          <p className="flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2 text-sm">
            <code>{value.repository_name}</code>
            <button
              type="button"
              className="text-xs underline underline-offset-4"
              onClick={() => set({ repository_name: "" })}
            >
              Choose another
            </button>
          </p>
        ) : (
          <RepositoryPicker
            selected={picked}
            onSelect={(repository) => {
              setPicked(repository);
              set({ repository_name: repository.full_name });
            }}
          />
        )
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1.5 text-sm">
            <span className="font-medium">Name</span>
            <Input
              value={value.repository_name}
              onChange={(event) => set({ repository_name: event.target.value })}
            />
          </label>
          <label className="space-y-1.5 text-sm">
            <span className="font-medium">Who can see it</span>
            <select
              value={value.repository_visibility}
              onChange={(event) =>
                set({
                  repository_visibility: event.target
                    .value as GitHubConfig["repository_visibility"],
                })
              }
              className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
            >
              <option value="private">Only you (private)</option>
              <option value="public">Everybody (public)</option>
            </select>
          </label>
        </div>
      )}
      {value.repository_mode === "existing" && value.repository_name ? (
        <div className="grid gap-2 sm:grid-cols-2">
          <Choice
            name="publishing-mode"
            checked={value.publishing_mode === "pull_request"}
            onPick={() => set({ publishing_mode: "pull_request" })}
            title="Open a pull request"
            detail="You read the change on GitHub and merge it yourself."
          />
          <Choice
            name="publishing-mode"
            checked={value.publishing_mode === "direct_push"}
            onPick={() => set({ publishing_mode: "direct_push" })}
            title="Commit straight to the branch"
            detail="It is there at once, and whatever watches the branch starts."
          />
        </div>
      ) : null}
      <label className="block space-y-1.5 text-sm">
        <span className="font-medium">Branch</span>
        <Input
          value={value.target_branch ?? ""}
          placeholder="The repository's default branch"
          onChange={(event) => set({ target_branch: event.target.value.trim() || null })}
        />
      </label>
      {problem ? (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

export function VercelDestination({
  value,
  onChange,
}: {
  value: VercelConfig;
  onChange: (next: VercelConfig) => void;
}) {
  const link = useVercelLink();
  if (link.data && !link.data.connected) {
    return (
      <p className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
        No Vercel token is stored yet, so nothing can be deployed there.{" "}
        <Link href="/settings/integrations" className="font-medium underline underline-offset-4">
          Connect Vercel
        </Link>
      </p>
    );
  }
  return (
    <div className="grid gap-3 sm:grid-cols-2" data-testid="vercel-destination">
      <label className="space-y-1.5 text-sm">
        <span className="font-medium">Vercel project</span>
        <Input
          value={value.project_name}
          onChange={(event) => onChange({ ...value, project_name: event.target.value })}
        />
      </label>
      <label className="space-y-1.5 text-sm">
        <span className="font-medium">Deploy as</span>
        <select
          value={value.production_deploy ? "production" : "preview"}
          onChange={(event) =>
            onChange({ ...value, production_deploy: event.target.value === "production" })
          }
          className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
        >
          <option value="preview">Preview, on an address of its own</option>
          <option value="production">Production</option>
        </select>
      </label>
    </div>
  );
}
