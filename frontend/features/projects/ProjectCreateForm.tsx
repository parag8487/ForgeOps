// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";
import { GitHubConnection, useGitHubLink } from "@/features/integrations/GitHubConnection";
import { RepositoryPicker, type RepositoryItem } from "@/features/integrations/RepositoryPicker";
import { useCurrentProjectStore } from "@/lib/current-project";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { ProjectResponse } from "./types";

/**
 * Create a project — PRD FR-01, which is P0 and had no form at all.
 */
export function ProjectCreateForm({
  onCreated,
}: {
  onCreated?: (project: ProjectResponse) => void;
}) {
  const queryClient = useQueryClient();
  const [source, setSource] = useState<"github" | "local">("github");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [repository, setRepository] = useState<RepositoryItem | null>(null);
  const [parentDirectory, setParentDirectory] = useState("");

  const link = useGitHubLink();
  const workOn = useCurrentProjectStore((state) => state.setProjectId);

  const create = useMutation({
    mutationFn: () =>
      source === "github"
        ? api.post<ProjectResponse>("/projects/from-github", {
            repo_full_name: repository?.full_name ?? "",
            parent_directory: parentDirectory.trim(),
            directory_name: "",
            branch: "",
          })
        : api.post<ProjectResponse>("/projects", {
            name: name.trim(),
            path: path.trim(),
            repo_url: null,
            settings: {},
          }),
    onSuccess: (project) => {
      // Whoever adds a project goes on with that one, on every page.
      workOn(project.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.all });
      setName("");
      setPath("");
      setRepository(null);
      setParentDirectory("");
      onCreated?.(project);
    },
  });

  const canSubmit =
    !create.isPending &&
    (source === "github"
      ? repository !== null && Boolean(link.data?.connected)
      : name.trim() !== "" && path.trim() !== "");

  const unconfigured = Boolean(
    (create.error as { problem?: { type?: string } } | null)?.problem?.type?.endsWith(
      "repository-import-unconfigured",
    ),
  );

  const handleSubmit = (event?: React.FormEvent) => {
    if (event) event.preventDefault();
    if (canSubmit) create.mutate();
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle>Add a project</CardTitle>
        <CardDescription>
          Say where its code is. ForgeOps reads it from there and writes the deployment files into
          it.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <div className="space-y-6">
          <fieldset>
            <legend className="fg-label mb-2">Where is it?</legend>
            <div className="fg-options">
              <label className="fg-option">
                <input
                  type="radio"
                  name="project-source"
                  value="github"
                  checked={source === "github"}
                  onChange={() => setSource("github")}
                />
                <span className="font-medium">On GitHub</span>
                <span className="col-start-2 text-sm text-ink-2">
                  The agent fetches it to your computer first.
                </span>
              </label>

              <label className="fg-option">
                <input
                  type="radio"
                  name="project-source"
                  value="local"
                  checked={source === "local"}
                  onChange={() => setSource("local")}
                />
                <span className="font-medium">In a folder on my computer</span>
                <span className="col-start-2 text-sm text-ink-2">It stays where it is.</span>
              </label>
            </div>
          </fieldset>

          {source === "local" ? (
            <div className="space-y-4">
              <div>
                <label htmlFor="project-name" className="fg-label">
                  Name
                </label>
                <input
                  id="project-name"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && canSubmit) handleSubmit(event);
                  }}
                  required
                  maxLength={200}
                  placeholder="e.g. checkout-service"
                  className="fg-field"
                />
              </div>

              <div>
                <label htmlFor="project-path" className="fg-label">
                  Folder
                </label>
                <input
                  id="project-path"
                  value={path}
                  onChange={(event) => setPath(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && canSubmit) handleSubmit(event);
                  }}
                  required
                  maxLength={1024}
                  placeholder="C:\\Users\\you\\projects\\shop or /home/you/projects/shop"
                  aria-describedby="project-path-help"
                  className="fg-field font-mono"
                />
                <p id="project-path-help" className="fg-hint">
                  The full path. A browser cannot look it up for you, so it is typed or pasted.
                </p>
              </div>
            </div>
          ) : null}

          {source === "github" ? (
            <div className="space-y-4">
              {/* The panel shows for itself that it is still asking. Taking it away meanwhile made it ask again as soon as
                  it was back, without an end when the answer was an error. */}
              {link.data?.connected !== true ? (
                <div data-testid="project-github-connect" className="space-y-4">
                  {link.data ? (
                    <div className="fg-note">Connect a GitHub account to choose a repository.</div>
                  ) : null}
                  <GitHubConnection />
                </div>
              ) : (
                <div className="space-y-4">
                  <RepositoryPicker selected={repository} onSelect={setRepository} />

                  <div className="space-y-1.5 pt-2">
                    <label htmlFor="project-parent" className="fg-label">
                      Clone into
                    </label>
                    <input
                      id="project-parent"
                      data-testid="project-parent-directory"
                      value={parentDirectory}
                      onChange={(event) => setParentDirectory(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter" && canSubmit) handleSubmit(event);
                      }}
                      placeholder="leave blank to use the agent's workspace root"
                      aria-describedby="project-parent-help"
                      className="fg-field font-mono"
                    />
                    <p
                      id="project-parent-help"
                      data-testid="project-parent-help"
                      className="fg-hint"
                    >
                      A folder on the machine <strong>your agent runs on</strong>, not on this
                      server. The repository goes to{" "}
                      <code data-testid="project-clone-target" className="fg-tag">
                        {(parentDirectory.trim() || "<agent workspace root>") +
                          "/" +
                          (repository?.name ?? "<repository>")}
                      </code>{" "}
                      and has to be inside the agent&apos;s <code>AGENT_WORKSPACE_ROOT</code>.
                    </p>
                  </div>

                  <div className="fg-note">
                    The project is there straight away and says <strong>awaiting clone</strong>{" "}
                    until the agent has fetched it.
                  </div>
                </div>
              )}
            </div>
          ) : null}

          <div className="flex flex-wrap items-center gap-3 pt-2">
            <Button type="button" disabled={!canSubmit} onClick={() => handleSubmit()}>
              {create.isPending ? "Creating…" : "Create project"}
            </Button>
            {create.isSuccess ? (
              <p role="status" className="text-sm text-ink font-medium">
                Added.{" "}
                <Link href="/pairing" className="underline underline-offset-4">
                  Connect your computer to it
                </Link>{" "}
                next, so that I can read it.
              </p>
            ) : null}
          </div>

          {unconfigured ? (
            <div role="alert" className="fg-note">
              <p className="font-medium">GitHub import is not configured on this deployment.</p>
              <p className="mt-1 text-xs text-muted-foreground">
                Set <code>GITHUB_APP_ID</code> and <code>GITHUB_APP_PRIVATE_KEY</code> in the
                backend&apos;s environment and restart it. Both ship unset, so this is the state of
                a fresh install rather than a fault. Until then, choose{" "}
                <strong>In a folder on my computer</strong> — that path needs no credentials at all.
              </p>
            </div>
          ) : (
            <GovernanceRefusal
              error={create.error}
              action={source === "github" ? "import this repository" : "create this project"}
            />
          )}
        </div>
      </CardContent>
    </Card>
  );
}
