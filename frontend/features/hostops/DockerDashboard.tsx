"use client";

/**
 * §2.4's Docker management dashboard.
 *
 * THE ONE THING THIS SCREEN MUST NOT DO. Every panel here shows a number a human will act on — restart
 * that container, remove that image, the host is out of memory — and a measurement this screen could not
 * obtain must never render as a measurement of zero. So three states are distinguished everywhere, and the
 * words are different in each case:
 *
 *   never reported   the agent did not sample this. Rendered as "not measured", never as 0%.
 *   stale            the agent sampled it, and the sample is older than the panel's freshness window.
 *                    Rendered with its age, because a number from four minutes ago is still information —
 *                    it is just not the current information.
 *   healthy/current  sampled within the window.
 *
 * The tri-state comes from the wire, not from this component's imagination: every measured field is
 * `number | null`, and `stats_sampled` says whether a sample was requested at all. A `0` here is a real
 * zero — an idle container — and is shown as one.
 *
 * WHY STATS ARE OPT-IN. `docker stats` costs about a second of wall time per call, so the list asks
 * without it and the measurement panel asks with it. The two answers are cached under different keys,
 * because serving the statless answer to the panel that asked to measure would show every figure as "not
 * measured" on a host that is reporting perfectly well.
 *
 * WHY EVERY ACTION BUTTON REPORTS A GOVERNANCE OUTCOME RATHER THAN A RESULT. A container action is a
 * mutation: it travels the chokepoint, and it can be delivered, held for a human, or blocked. The button
 * therefore reports which of those happened. A spinner that resolved into "restarted" would be a lie in
 * two cases out of three — and the case it would lie about most often is the one where an approver is
 * waiting.
 *
 * WHY `remove` ASKS FOR CONFIRMATION AND `restart` DOES NOT. Removing a container destroys state that
 * nothing here can restore; restarting one is reversible by doing it again. The confirmation is on the
 * irreversible action only, because a confirmation on everything is a dialog people learn to dismiss.
 */

import { Button } from "@/components/ui/button";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { untilDone } from "@/features/cloud/useCloud";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { ContainerLogs } from "@/features/hostops/LogPanel";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { api, queryKeys } from "@/lib/api";

/** How old a sample may be before the panel calls it stale. */
const FRESHNESS_WINDOW_MS = 90_000;

export type DockerContainer = {
  id: string;
  name: string;
  image: string;
  state: string;
  status: string;
  ports: string;
  /**
   * `null` means no sample was taken. NOT zero — an idle container reports 0 and an unmeasured one
   * reports nothing, and a panel that showed both as "0%" would be the defect this file exists to avoid.
   */
  cpu_percent: number | null;
  memory_bytes: number | null;
  memory_limit_bytes: number | null;
  network_rx_bytes: number | null;
  network_tx_bytes: number | null;
  /** The deployment that made it. Removing the container then means taking that down, so that nothing is left of it. */
  deployment?: { id: string; environment: string } | null;
};

export type DockerImage = {
  id: string;
  repository: string;
  tag: string;
  size: string;
  created_at: string;
};

export type DockerNamed = { name: string; driver: string };

export type DockerInventory = {
  containers: DockerContainer[];
  images: DockerImage[];
  volumes: DockerNamed[];
  networks: DockerNamed[];
  docker_version: string;
  /** RFC 3339, from the host that took the reading. Not the time this browser rendered it. */
  observed_at: string;
  stats_sampled: boolean;
};

type ActionAccepted = {
  change_set_id: string;
  status: string;
  outcome: string;
  blast_radius_score: number | null;
  blast_radius_verdict: string | null;
};

/** The three freshness states, derived from the agent's own timestamp. */
export type Freshness =
  | { kind: "never-reported" }
  | { kind: "stale"; ageSeconds: number }
  | { kind: "current"; ageSeconds: number };

/**
 * Classify a reading's age.
 *
 * Exported because the Kubernetes dashboard needs the identical rule and two copies of a freshness
 * threshold is how one panel comes to call four minutes fresh while its neighbour calls it stale.
 */
export function freshnessOf(
  observedAt: string | null | undefined,
  now: number = Date.now(),
): Freshness {
  if (!observedAt) return { kind: "never-reported" };
  const parsed = Date.parse(observedAt);
  // AN UNPARSABLE TIMESTAMP IS "NEVER REPORTED", not "now". Treating it as current would be the one
  // mistake that makes a stale panel look live.
  if (Number.isNaN(parsed)) return { kind: "never-reported" };
  const ageSeconds = Math.max(0, Math.round((now - parsed) / 1000));
  return now - parsed > FRESHNESS_WINDOW_MS
    ? { kind: "stale", ageSeconds }
    : { kind: "current", ageSeconds };
}

/** Render a measured figure, or say plainly that it was not measured. */
export function measurement(value: number | null, render: (value: number) => string): string {
  return value === null ? "not measured" : render(value);
}

function bytes(value: number): string {
  const units = ["B", "KiB", "MiB", "GiB"];
  let scaled = value;
  let unit = 0;
  while (scaled >= 1024 && unit < units.length - 1) {
    scaled /= 1024;
    unit += 1;
  }
  return `${scaled.toFixed(scaled < 10 && unit > 0 ? 1 : 0)} ${units[unit]}`;
}

function FreshnessBadge({ freshness }: { freshness: Freshness }) {
  // THE WORDS ARE DIFFERENT IN EACH STATE, because that is the whole contract. A shared colour with a
  // different shade would not survive a screenshot, a colour-blind reader, or a screen reader.
  if (freshness.kind === "never-reported") {
    return (
      <span data-testid="docker-freshness" className="text-sm text-ink-2">
        never reported
      </span>
    );
  }
  if (freshness.kind === "stale") {
    return (
      <span data-testid="docker-freshness" className="text-sm text-ink-2">
        stale — last reported {freshness.ageSeconds}s ago
      </span>
    );
  }
  return (
    <span data-testid="docker-freshness" className="text-sm text-ink">
      reported {freshness.ageSeconds}s ago
    </span>
  );
}

export function DockerDashboard({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const [withStats, setWithStats] = useState(true);
  const [pendingRemoval, setPendingRemoval] = useState<string | null>(null);
  const [showLogs, setShowLogs] = useState<string | null>(null);
  const [lastOutcome, setLastOutcome] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  const inventory = useQuery<DockerInventory>({
    queryKey: queryKeys.hostops.dockerInventory(projectId, withStats),
    queryFn: () =>
      api.get<DockerInventory>(
        `/projects/${projectId}/docker/inventory?stats=${withStats}&own=true`,
      ),
    refetchInterval: withStats ? 5000 : false,
  });

  // Invalidated rather than optimistically updated: the action may be waiting for a human, and writing the hoped-for state
  // into the cache would show a change that has not happened.
  const lookAgain = () => queryClient.invalidateQueries({ queryKey: queryKeys.hostops.all });
  // What was sent can still fail on the computer, and somebody who pressed a button wants to know that.
  const follow = async (accepted: ActionAccepted) => {
    setLastOutcome(accepted.outcome);
    setFailure(null);
    void lookAgain();
    if (accepted.outcome !== "applying") return;
    try {
      await untilDone(projectId, accepted.change_set_id);
      setLastOutcome("done");
    } catch (error) {
      setLastOutcome(null);
      setFailure(problemText(error));
    }
    void lookAgain();
  };
  const containerAction = useMutation<ActionAccepted, Error, { action: string; container: string }>(
    {
      mutationFn: (body) =>
        api.post<ActionAccepted>(`/projects/${projectId}/docker/containers/actions`, body),
      onSuccess: (accepted) => {
        setPendingRemoval(null);
        void follow(accepted);
      },
      onError: (error) => setFailure(problemText(error)),
    },
  );
  const takeDown = useMutation<unknown, Error, { id: string; environment: string }>({
    mutationFn: ({ id, environment }) =>
      api.post(`/projects/${projectId}/deployments/${id}/take-down`, { confirm: environment }),
    onSuccess: () => {
      setPendingRemoval(null);
      setFailure(null);
      setLastOutcome("taking-down");
    },
    onError: (error) => setFailure(problemText(error)),
    onSettled: () => {
      void lookAgain();
      void queryClient.invalidateQueries({ queryKey: queryKeys.deployments.all });
    },
  });

  // The build form's fields. Local state rather than a form library: three optional strings, and the
  // submit is disabled until the tag is present because a build with no tag produces a dangling image
  // nothing can reference.
  const [buildTag, setBuildTag] = useState("");
  const [buildContext, setBuildContext] = useState("");
  const [buildDockerfile, setBuildDockerfile] = useState("");

  const imageAction = useMutation<
    ActionAccepted,
    Error,
    { action: string; image: string; build_context?: string; dockerfile?: string }
  >({
    mutationFn: (body) =>
      api.post<ActionAccepted>(`/projects/${projectId}/docker/images/actions`, body),
    onSuccess: (accepted) => void follow(accepted),
    onError: (error) => setFailure(problemText(error)),
  });

  if (inventory.isLoading) {
    // LOADING IS NOT EMPTY. Rendering an empty table here would read as "this host runs nothing", and a
    // slow agent would be indistinguishable from a bare machine.
    return (
      <section aria-label="Docker" data-testid="docker-dashboard">
        <p data-testid="docker-loading">Asking the agent what this host is running…</p>
      </section>
    );
  }

  if (inventory.isError) {
    // AND AN ERROR IS NOT EMPTY EITHER. The message says what failed, because "no containers" and "the
    // agent did not answer" send an operator to completely different places.
    return (
      <section aria-label="Docker" data-testid="docker-dashboard" className="fg-panel space-y-3">
        <div className="flex items-center justify-between">
          <h3 id="docker-heading" className="fg-h3">
            Host containers
          </h3>
          <span className="fg-tag">Agent Disconnected</span>
        </div>
        <p data-testid="docker-error" role="alert" className="text-sm text-muted-foreground">
          The agent did not report this host&apos;s containers: {inventory.error.message}. This is
          not the same as the host running nothing.
        </p>
        <Button type="button" onClick={() => void inventory.refetch()} variant="outline" size="sm">
          Ask again
        </Button>
      </section>
    );
  }

  const raw = inventory.data;
  if (!raw) return null;
  const data: DockerInventory = {
    ...raw,
    containers: raw.containers ?? [],
    images: raw.images ?? [],
    volumes: raw.volumes ?? [],
    networks: raw.networks ?? [],
  };
  const freshness = freshnessOf(data.observed_at);

  return (
    <section aria-label="Docker" data-testid="docker-dashboard">
      <Card>
        <header className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 id="docker-heading" className="fg-h2">
                Containers of this project
              </h2>
              <p className="flex items-center gap-2 pt-1 font-mono text-xs text-muted-foreground">
                <span data-testid="docker-version">Docker {data.docker_version}</span>
                <span>•</span>
                <FreshnessBadge freshness={freshness} />
              </p>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={withStats}
                onChange={(event) => setWithStats(event.target.checked)}
                data-testid="docker-stats-toggle"
              />
              Sample CPU, memory and network (adds about a second)
            </label>
          </div>
          {!data.stats_sampled && (
            <p data-testid="docker-stats-absent" className="text-xs text-muted-foreground">
              No resource sample was taken, so the figures below read “not measured” rather than
              zero.
            </p>
          )}
        </header>

        {lastOutcome && (
          <p data-testid="docker-last-outcome" role="status" className="fg-note mt-3">
            {lastOutcome === "applying"
              ? "Sent to the agent."
              : lastOutcome === "done"
                ? "Done."
                : lastOutcome === "taking-down"
                  ? "It is being taken down. Its containers disappear from this list in a moment."
                  : lastOutcome === "approval-required"
                    ? "Waiting for a human to approve it. Nothing has changed on the host yet."
                    : `The governance gate answered: ${lastOutcome}.`}
          </p>
        )}
      </Card>

      {failure ? <Problem text={`That did not work: ${failure}`} /> : null}

      <Card>
        <div className="flex items-center justify-between">
          <h3 className="fg-h3">Containers</h3>
          <Badge variant="outline">{data.containers.length} total</Badge>
        </div>
        {data.containers.length === 0 ? (
          <p data-testid="docker-containers-empty" className="text-ink-2">
            The agent reached the daemon, and there is no container of this project.
          </p>
        ) : (
          <div className="fg-table-wrap">
            <table data-testid="docker-containers" className="fg-table">
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">State</th>
                  <th scope="col">Image</th>
                  <th scope="col">Ports</th>
                  <th scope="col">CPU</th>
                  <th scope="col">Memory</th>
                  <th scope="col">Network in / out</th>
                  <th scope="col" className="text-right">
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.containers.map((container) => {
                  // "0.0.0.0:4173->80/tcp, [::]:4173->80/tcp" is one port, and its address has digits as well.
                  const found = [...(container.ports ?? "").matchAll(/(\d+)->/g)];
                  const hostPorts = [...new Set(found.map(([, port]) => port))];
                  return (
                    <tr key={container.id} data-testid={`docker-container-${container.name}`}>
                      <td className="font-medium font-mono">{container.name}</td>
                      <td data-testid={`docker-state-${container.name}`}>
                        <Badge
                          variant={container.state === "running" ? "success" : "outline"}
                          className="text-xs"
                        >
                          {container.state}
                        </Badge>
                      </td>
                      <td
                        className="font-mono text-muted-foreground truncate max-w-[180px]"
                        title={container.image}
                      >
                        {container.image}
                      </td>
                      <td data-testid={`docker-ports-${container.name}`}>
                        {hostPorts.length > 0 ? (
                          <div className="flex flex-wrap gap-1 items-center">
                            {hostPorts.map((port) => (
                              <a
                                key={port}
                                href={`http://localhost:${port}`}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-primary/10 text-primary hover:bg-primary/20 font-semibold font-mono text-xs transition-colors"
                                title={`Open http://localhost:${port}`}
                              >
                                :{port} ↗
                              </a>
                            ))}
                          </div>
                        ) : (
                          <span
                            className="font-mono text-muted-foreground truncate max-w-[120px] inline-block"
                            title={container.ports || ""}
                          >
                            {container.ports || "—"}
                          </span>
                        )}
                      </td>
                      <td data-testid={`docker-cpu-${container.name}`} className="font-mono">
                        {measurement(container.cpu_percent, (value) => `${value.toFixed(2)}%`)}
                      </td>
                      <td
                        data-testid={`docker-memory-${container.name}`}
                        className="font-mono text-muted-foreground"
                      >
                        {measurement(container.memory_bytes, (value) =>
                          container.memory_limit_bytes === null
                            ? bytes(value)
                            : `${bytes(value)} of ${bytes(container.memory_limit_bytes)}`,
                        )}
                      </td>
                      <td
                        data-testid={`docker-network-${container.name}`}
                        className="font-mono text-muted-foreground"
                      >
                        {measurement(container.network_rx_bytes, bytes)} /{" "}
                        {measurement(container.network_tx_bytes, bytes)}
                      </td>
                      <td className="text-right">
                        <div className="flex flex-wrap items-center justify-end gap-1.5">
                          {(["start", "stop", "restart"] as const).map((action) => (
                            <Button
                              key={action}
                              type="button"
                              data-testid={`docker-${action}-${container.name}`}
                              disabled={containerAction.isPending}
                              onClick={() =>
                                containerAction.mutate({ action, container: container.name })
                              }
                              variant="outline"
                              size="sm"
                            >
                              {action}
                            </Button>
                          ))}
                          {/* The irreversible one, and the only one that asks. */}
                          <Button
                            type="button"
                            data-testid={`docker-logs-${container.name}`}
                            onClick={() =>
                              setShowLogs(showLogs === container.name ? null : container.name)
                            }
                            variant="outline"
                            size="sm"
                          >
                            {showLogs === container.name ? "hide logs" : "logs"}
                          </Button>
                          {showLogs === container.name && (
                            <div className="w-full mt-2 text-left">
                              <ContainerLogs projectId={projectId} container={container.name} />
                            </div>
                          )}
                          {pendingRemoval === container.name ? (
                            <div className="fg-note is-bad flex items-center gap-1.5">
                              <span
                                data-testid={`docker-remove-confirm-${container.name}`}
                                className="text-destructive font-medium px-1"
                              >
                                {container.deployment || container.state !== "running"
                                  ? `Remove ${container.name}? Anything it holds that is not in a volume is lost.`
                                  : `${container.name} still runs, and Docker removes only what was stopped. Stop it first.`}
                              </span>
                              <Button
                                type="button"
                                data-testid={`docker-remove-yes-${container.name}`}
                                disabled={takeDown.isPending || containerAction.isPending}
                                onClick={() =>
                                  container.deployment
                                    ? takeDown.mutate(container.deployment)
                                    : containerAction.mutate({
                                        action: container.state === "running" ? "stop" : "remove",
                                        container: container.name,
                                      })
                                }
                                variant="destructive"
                              >
                                {container.deployment || container.state !== "running"
                                  ? "Remove it"
                                  : "Stop it"}
                              </Button>
                              <Button
                                type="button"
                                onClick={() => setPendingRemoval(null)}
                                variant="outline"
                              >
                                Keep it
                              </Button>
                            </div>
                          ) : (
                            <Button
                              type="button"
                              data-testid={`docker-remove-${container.name}`}
                              onClick={() => setPendingRemoval(container.name)}
                              variant="outline"
                              size="sm"
                              className="text-bad"
                            >
                              remove
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card>
        <div className="flex items-center justify-between">
          <h3 className="fg-h3">Images</h3>
          <Badge variant="outline">{data.images.length} total</Badge>
        </div>
        {data.images.length === 0 ? (
          <p data-testid="docker-images-empty" className="text-ink-2">
            There is no image of this project.
          </p>
        ) : (
          <div className="fg-table-wrap">
            <table data-testid="docker-images" className="fg-table">
              <thead>
                <tr>
                  <th scope="col">Repository</th>
                  <th scope="col">Tag</th>
                  <th scope="col">Size</th>
                  <th scope="col" className="text-right">
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.images.map((image) => {
                  const reference = `${image.repository}:${image.tag}`;
                  return (
                    <tr key={image.id} data-testid={`docker-image-${image.repository}`}>
                      <td className="font-medium font-mono">{image.repository}</td>
                      <td className="font-mono text-muted-foreground">{image.tag}</td>
                      <td className="font-mono text-muted-foreground">{image.size}</td>
                      <td className="text-right">
                        <div className="flex items-center justify-end gap-1.5">
                          <Button
                            type="button"
                            data-testid={`docker-pull-${image.repository}`}
                            onClick={() => imageAction.mutate({ action: "pull", image: reference })}
                            variant="outline"
                            size="sm"
                          >
                            pull
                          </Button>
                          <Button
                            type="button"
                            data-testid={`docker-push-${image.repository}`}
                            onClick={() => imageAction.mutate({ action: "push", image: reference })}
                            variant="outline"
                            size="sm"
                          >
                            push
                          </Button>
                          <Button
                            type="button"
                            data-testid={`docker-rmi-${image.repository}`}
                            onClick={() =>
                              imageAction.mutate({ action: "remove", image: reference })
                            }
                            variant="outline"
                            size="sm"
                            className="text-bad"
                          >
                            remove
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card>
        <div>
          <h3 className="fg-h3">Build an image</h3>
          <p className="text-xs text-muted-foreground">
            A build takes a tag and paths contained in the workspace root.
          </p>
        </div>
        <form
          data-testid="docker-build-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (buildTag.trim() === "") {
              return;
            }
            imageAction.mutate({
              action: "build",
              image: buildTag.trim(),
              ...(buildContext.trim() === "" ? {} : { build_context: buildContext.trim() }),
              ...(buildDockerfile.trim() === "" ? {} : { dockerfile: buildDockerfile.trim() }),
            });
          }}
          className="space-y-4 pt-1"
        >
          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <label htmlFor="docker-build-tag" className="fg-label">
                Tag <span className="text-destructive">*</span>
              </label>
              <input
                id="docker-build-tag"
                data-testid="docker-build-tag"
                value={buildTag}
                onChange={(event) => setBuildTag(event.target.value)}
                placeholder="registry.example.com/app:v1"
                className="fg-field"
              />
            </div>
            <div>
              <label htmlFor="docker-build-context" className="fg-label">
                Context (optional, relative to root)
              </label>
              <input
                id="docker-build-context"
                data-testid="docker-build-context"
                value={buildContext}
                onChange={(event) => setBuildContext(event.target.value)}
                className="fg-field"
              />
            </div>
            <div>
              <label htmlFor="docker-build-dockerfile" className="fg-label">
                Dockerfile (optional, relative to context)
              </label>
              <input
                id="docker-build-dockerfile"
                data-testid="docker-build-dockerfile"
                value={buildDockerfile}
                onChange={(event) => setBuildDockerfile(event.target.value)}
                className="fg-field"
              />
            </div>
          </div>
          <Button
            type="submit"
            data-testid="docker-build-submit"
            disabled={buildTag.trim() === ""}
            size="sm"
          >
            build
          </Button>
        </form>
      </Card>

      <div className="grid gap-x-12 md:grid-cols-2">
        <Card>
          <div className="flex items-center justify-between">
            <h3 className="fg-h3">Volumes</h3>
            <Badge variant="outline">{data.volumes.length}</Badge>
          </div>
          <div className="max-h-56 overflow-y-auto">
            <ul data-testid="docker-volumes" className="divide-y divide-rule">
              {data.volumes.length === 0 ? (
                <li className="text-muted-foreground p-1">No volumes.</li>
              ) : (
                data.volumes.map((volume) => (
                  <li key={volume.name} className="flex items-center justify-between gap-3 py-1.5">
                    <span className="truncate max-w-[240px]" title={volume.name}>
                      {volume.name}
                    </span>
                    <span className="text-xs text-muted-foreground ml-2 shrink-0">
                      ({volume.driver})
                    </span>
                  </li>
                ))
              )}
            </ul>
          </div>
        </Card>

        <Card>
          <div className="flex items-center justify-between">
            <h3 className="fg-h3">Networks</h3>
            <Badge variant="outline">{data.networks.length}</Badge>
          </div>
          <div className="max-h-56 overflow-y-auto">
            <ul data-testid="docker-networks" className="divide-y divide-rule">
              {data.networks.length === 0 ? (
                <li className="text-muted-foreground p-1">No networks.</li>
              ) : (
                data.networks.map((network) => (
                  <li key={network.name} className="flex items-center justify-between gap-3 py-1.5">
                    <span className="font-medium text-foreground">{network.name}</span>
                    <span className="text-xs text-muted-foreground ml-2 shrink-0">
                      ({network.driver})
                    </span>
                  </li>
                ))
              )}
            </ul>
          </div>
        </Card>
      </div>
    </section>
  );
}
