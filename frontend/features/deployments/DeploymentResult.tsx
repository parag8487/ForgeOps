// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { EngineerFix } from "@/features/engineer/EngineerFix";
import { api, queryKeys } from "@/lib/api";
import { readSSEResponse } from "@/lib/sse-reader";

export type WorkloadHealth = {
  kind?: string;
  name?: string;
  ready?: boolean;
  detail?: string;
  waited_seconds?: number;
};

/** What the agent reported. `phase`, `error` and `output` are the tools' own words, and a diagnosis is made from them. */
export type DeploymentReport = {
  kind?: string;
  address?: string;
  applied?: string[];
  workloads?: WorkloadHealth[];
  healthy?: boolean;
  phase?: string;
  error?: string;
  output?: string;
  /** The last words of the containers that do not work, by service. */
  logs?: Record<string, string>;
  detail?: string;
  message?: string;
};

/** Words for a workload's readiness, keeping "no entry" apart from "not ready". */
export function readinessWord(workload: WorkloadHealth): string {
  if (workload.ready === undefined) return "not reported";
  return workload.ready ? "ready" : "not ready";
}

/** The exact output, first thing. A diagnosis is worth more to somebody who can check it. */
export function Failure({ report }: { report: DeploymentReport }) {
  const logs = Object.entries(report.logs ?? {});
  const error = report.error ?? report.detail ?? report.message;
  return (
    <details
      open
      data-testid="deployment-failure"
      className="rounded-lg border border-destructive/40 bg-destructive/5"
    >
      <summary className="cursor-pointer px-3 py-2 text-sm font-medium">
        {/* What broke later was noticed by the watchman, and no step of a deployment failed. */}
        {report.phase === "running"
          ? "It worked, and stopped working"
          : `It failed${report.phase ? ` in: ${report.phase}` : ""}`}
      </summary>
      <div className="space-y-3 px-3 pb-3 text-sm">
        <p className="whitespace-pre-wrap">
          {error || (report.output ? "" : "The agent gave no reason.")}
        </p>
        {logs.map(([name, said]) => (
          <figure key={name} className="space-y-1">
            <figcaption className="text-muted-foreground">
              What {name === "all services" ? "the services" : name} said
            </figcaption>
            <Output text={said} />
          </figure>
        ))}
        {report.output && logs.length > 0 ? (
          <details>
            <summary className="cursor-pointer text-muted-foreground">
              Everything the tool printed
            </summary>
            <Output text={report.output} />
          </details>
        ) : report.output ? (
          <Output text={report.output} />
        ) : null}
      </div>
    </details>
  );
}

const Output = ({ text }: { text: string }) => (
  <pre className="max-h-72 overflow-auto whitespace-pre-wrap font-mono text-xs">{text}</pre>
);

export function DeploymentResult({
  report,
  status,
  projectId,
  deploymentId,
  onRetryDeploy,
}: {
  report: DeploymentReport | null;
  status: string;
  projectId?: string;
  deploymentId?: string;
  onRetryDeploy?: () => Promise<void> | void;
}) {
  const failed = status === "failed" || status === "degraded";
  const applied = report?.applied ?? [];
  const workloads = report?.workloads ?? [];
  return (
    <div data-testid="deployment-result" className="space-y-3 text-sm">
      {report === null && !failed ? (
        <p data-testid="deployment-result-absent" className="text-muted-foreground">
          {status === "pending_approval"
            ? "It waits for somebody to confirm it, so there is no result yet."
            : "The agent has not reported a result yet."}
        </p>
      ) : null}
      {report?.address && !failed ? (
        <p>
          It runs at{" "}
          <a
            data-testid="deployment-address"
            href={report.address}
            target="_blank"
            rel="noreferrer"
            className="font-medium underline underline-offset-4"
          >
            {report.address}
          </a>
        </p>
      ) : null}
      {workloads.length > 0 ? (
        <ul data-testid="deployment-result-workloads" className="space-y-1">
          {workloads.map((workload, index) => (
            <li
              key={`${workload.kind}/${workload.name}-${index}`}
              data-testid={`workload-${workload.name}`}
              className="flex flex-wrap items-center gap-2 text-xs"
            >
              <Badge variant={workload.ready ? "success" : "destructive"}>
                {readinessWord(workload)}
              </Badge>
              <span className="font-mono">
                {workload.kind}/{workload.name}
              </span>
              {workload.detail ? (
                <span className="text-muted-foreground">{workload.detail}</span>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {status === "applied" && report && !report.healthy && workloads.length === 0 ? (
        <p data-testid="deployment-result-unverified" className="text-muted-foreground">
          Nothing was looked at after it was delivered, so this does not say that it runs.
        </p>
      ) : null}
      {applied.length > 0 ? (
        <details className="text-xs text-muted-foreground">
          <summary data-testid="deployment-result-applied" className="cursor-pointer">
            {applied.length} {applied.length === 1 ? "thing" : "things"} applied
          </summary>
          <ul data-testid="deployment-result-objects" className="mt-1 space-y-0.5 pl-4 font-mono">
            {applied.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      ) : null}
      {failed ? (
        <>
          <Failure report={report ?? {}} />
          {projectId && deploymentId ? (
            <EngineerFix
              projectId={projectId}
              source={{ deployment_id: deploymentId }}
              onRetry={onRetryDeploy ? () => void onRetryDeploy() : undefined}
            />
          ) : null}
        </>
      ) : null}
    </div>
  );
}

const RETRY_MS = 2000;

/** What the agent says while it works, from the moment this is opened until the deployment has ended. */
export function DeploymentLogStream({
  projectId,
  deploymentId,
  deliverable,
}: {
  projectId: string;
  deploymentId: string;
  /** False for one that was never sent to an agent: there is nothing to listen to. */
  deliverable: boolean;
}) {
  const queryClient = useQueryClient();
  const [lines, setLines] = useState<string[]>([]);
  const [state, setState] = useState<"open" | "closed" | "error">("open");
  const box = useRef<HTMLPreElement | null>(null);

  useEffect(() => {
    if (!deliverable) return;
    let gone = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const listening = new AbortController();
    const settle = () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.deployments.list(projectId) });
    const listen = async () => {
      let ended = false;
      try {
        const response = await api.stream(
          `/projects/${projectId}/deployments/${deploymentId}/logs`,
          { method: "GET", signal: listening.signal },
        );
        if (!gone) setState("open");
        for await (const { event, data } of readSSEResponse<Record<string, unknown>>(response)) {
          if (gone) return;
          if (event === "log") {
            const line = String(data.message ?? "").trim();
            if (line) setLines((now) => (now.at(-1) === line ? now : [...now.slice(-2000), line]));
          } else if (event === "complete") {
            ended = true;
          }
        }
      } catch {
        // Said below. The deployment does not depend on anybody listening.
      }
      if (gone) return;
      setState(ended ? "closed" : "error");
      void settle();
      if (!ended) timer = setTimeout(() => void listen(), RETRY_MS);
    };
    void listen();
    return () => {
      gone = true;
      clearTimeout(timer);
      listening.abort();
    };
  }, [projectId, deploymentId, deliverable, queryClient]);

  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines]);

  if (!deliverable) {
    return (
      <p data-testid="deployment-log-undeliverable" className="text-xs text-muted-foreground">
        This deployment has not been sent to an agent, so it has no output yet.
      </p>
    );
  }
  return (
    <div
      data-testid="deployment-log"
      className="rounded-xl border border-stage-rule bg-stage p-3 text-xs text-stage-ink"
    >
      <p data-testid="deployment-log-state" className="pb-2 text-stage-ink-2">
        {state === "open"
          ? "Live from the agent"
          : state === "closed"
            ? "It has ended"
            : "The connection was lost and is being restored. The deployment goes on."}
      </p>
      {lines.length === 0 ? (
        <p data-testid="deployment-log-empty" className="font-mono text-stage-ink-2">
          Nothing yet.
        </p>
      ) : (
        <pre
          ref={box}
          data-testid="deployment-log-lines"
          className="max-h-64 overflow-y-auto whitespace-pre-wrap font-mono leading-relaxed"
        >
          {lines.join("\n")}
        </pre>
      )}
    </div>
  );
}
