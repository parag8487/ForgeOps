// SPDX-License-Identifier: Apache-2.0
"use client";

import { Section } from "@/components/ui/page";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Loader2, Pause, Play, RefreshCw, RotateCw } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { untilDone } from "@/features/cloud/useCloud";
import { Confirm } from "@/features/engineer/Confirm";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { dollars } from "@/lib/money";
import { ago } from "@/lib/when";
import type { Deployment } from "./DeploymentDashboard";
import type { Started } from "./useDeliverAgain";
import { thing } from "./states";

interface Part {
  /** What its log is asked for by. */
  address?: string;
  name: string;
  type: string;
  state: string;
  healthy: boolean | null;
  detail?: string;
  console?: string;
  /** False for something in AWS that writes none, such as a load balancer. */
  has_log?: boolean;
  figures?: Record<string, number>;
}

interface Bill {
  months: { from: string; dollars: number; services: { name: string; dollars: number }[] }[];
  waiting?: string;
}

interface Now {
  kind: string;
  parts: Part[] | null;
  others?: Record<string, number>;
  /** Somebody has stopped it. A container on this computer only shows that it is stopped. */
  paused?: boolean;
  address?: string;
  answers?: string;
  silent?: string;
  notes?: string[];
  bill?: Bill;
  observed_at: string | null;
}

const nowKey = (id: string) => [...queryKeys.deployments.one(id), "now"] as const;

/** Whether something was stopped on purpose, which is no fault. */
const STOPPED = /paus|exited|stopped|created/i;

/** `processor 3 %, at most 11 %`: how busy a part was in the last two weeks. */
export function busyness(figures: Record<string, number> | undefined): string {
  if (!figures) return "";
  const percent = (what: string, name: string) =>
    figures[`${name}_average`] === undefined
      ? ""
      : `${what} ${Math.round(figures[`${name}_average`])} %, at most ${Math.round(figures[`${name}_most`] ?? figures[`${name}_average`])} %`;
  const count = (name: string, what: string) =>
    figures[name] === undefined ? "" : `${Math.round(figures[name]).toLocaleString()} ${what}`;
  return [
    percent("processor", "cpu"),
    percent("memory", "memory"),
    count("calls", "calls"),
    count("errors", "errors"),
    count("connections_most", "connections at most"),
    figures.cpu_percent === undefined ? "" : `processor ${figures.cpu_percent.toFixed(1)} % now`,
  ]
    .filter(Boolean)
    .join("; ");
}

/** How it is doing at this moment, asked of the agent, and what can be done with it. */
export function LookAfter({
  projectId,
  deployment,
}: {
  projectId: string;
  deployment: Deployment;
}) {
  const client = useQueryClient();
  const base = `/projects/${projectId}/deployments/${deployment.id}`;
  const [logOf, setLogOf] = useState<Part | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<string[]>([]);
  const now = useQuery({
    queryKey: nowKey(deployment.id),
    queryFn: () => api.get<Now>(`${base}/now?busy=true`, { timeoutMs: 100_000 }),
    retry: false,
    staleTime: 30_000,
  });
  const act = useMutation({
    mutationFn: async (action: "restart" | "pause" | "resume") => {
      setUnconfirmed([]); // what was asked before is not what is meant now
      const { asked } = await api.post<{ asked: { change_set_id: string; status: string }[] }>(
        `${base}/actions`,
        { action },
      );
      const waiting = asked.filter((one) => one.status === "pending_approval");
      setUnconfirmed(waiting.map((one) => one.change_set_id));
      for (const one of asked) {
        if (one.status !== "pending_approval") await untilDone(projectId, one.change_set_id);
      }
    },
    onSettled: () =>
      client.invalidateQueries({ queryKey: queryKeys.deployments.one(deployment.id) }),
  });
  const parts = now.data?.parts ?? [];
  const stopped =
    now.data?.paused ?? (parts.length > 0 && parts.every((one) => STOPPED.test(one.state)));
  const cluster = now.data?.kind === "kubernetes" || now.data?.kind === "helm";
  // A website on a platform has no container to restart, and nothing to pause.
  const hosted = ["vercel", "cloudflare"].includes(String(deployment.delivery?.kind));
  return (
    <Section title="How it is doing" data-testid="deployment-now">
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={now.isFetching}
            onClick={() => void now.refetch()}
          >
            {now.isFetching ? <Loader2 className="animate-spin" /> : <RefreshCw />} Look again
          </Button>
          {stopped || hosted ? null : (
            <Button
              size="sm"
              variant="outline"
              data-testid="act-restart"
              disabled={act.isPending || parts.length === 0}
              onClick={() => act.mutate("restart")}
            >
              <RotateCw /> Restart
            </Button>
          )}
          {hosted ? null : (
            <Button
              size="sm"
              variant="outline"
              data-testid={`act-${stopped ? "resume" : "pause"}`}
              disabled={act.isPending || parts.length === 0}
              onClick={() => act.mutate(stopped ? "resume" : "pause")}
            >
              {stopped ? <Play /> : <Pause />} {stopped ? "Start it again" : "Pause"}
            </Button>
          )}
        </div>
        {act.isPending ? (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />{" "}
            {act.variables === "pause"
              ? "Stopping it. What is stored stays."
              : "Starting it, and waiting until it runs. That can take some minutes."}
          </p>
        ) : null}
        {act.error ? <Problem text={problemText(act.error)} /> : null}
        {unconfirmed.map((id) => (
          <Confirm key={id} changeSetId={id} projectId={projectId} paid={false} />
        ))}
        {now.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            Asking the agent…
          </p>
        ) : now.error ? (
          <Problem text={problemText(now.error)} />
        ) : (
          <>
            {now.data.silent ? (
              <Problem text={`${now.data.address} does not answer: ${now.data.silent}`} />
            ) : null}
            <Parts parts={parts} onLog={cluster ? undefined : setLogOf} />
            {cluster ? (
              <p className="text-xs text-muted-foreground">
                This is how it was when it was delivered. The project&apos;s Kubernetes section
                shows the cluster live.
              </p>
            ) : null}
            {(now.data.notes ?? []).map((note) => (
              <p key={note} className="text-xs text-muted-foreground">
                {note}
              </p>
            ))}
            {now.data.observed_at ? (
              <p className="text-xs text-muted-foreground">
                Looked at {ago(now.data.observed_at)}
                {now.data.answers ? `. ${now.data.address} answers with ${now.data.answers}` : ""}.
              </p>
            ) : null}
          </>
        )}
        {logOf ? (
          <PartLog
            key={logOf.address ?? logOf.name}
            base={base}
            part={logOf}
            onClose={() => setLogOf(null)}
          />
        ) : null}
      </div>
    </Section>
  );
}

function Parts({ parts, onLog }: { parts: Part[]; onLog?: (part: Part) => void }) {
  if (parts.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        Nothing of it is there any more, or nothing of it runs by itself.
      </p>
    );
  }
  return (
    <ul className="fg-rows">
      {parts.map((part) => {
        const busy = busyness(part.figures);
        const paused = STOPPED.test(part.state);
        return (
          <li
            key={part.address ?? part.name}
            data-testid={`part-${part.name}`}
            className="flex flex-wrap items-start justify-between gap-3 p-3 text-sm"
          >
            <div className="min-w-0 space-y-0.5">
              <p className="flex flex-wrap items-center gap-2 font-medium">
                {part.name}
                <span className="text-xs font-normal text-muted-foreground">
                  {thing(part.type)}
                </span>
                <Badge
                  variant={
                    paused
                      ? "outline"
                      : part.healthy === null
                        ? "outline"
                        : part.healthy
                          ? "success"
                          : "destructive"
                  }
                >
                  {part.state}
                </Badge>
              </p>
              {part.detail ? <p className="text-muted-foreground">{part.detail}</p> : null}
              {busy ? (
                <p className="text-xs text-muted-foreground" data-testid={`busy-${part.name}`}>
                  {part.figures?.cpu_percent === undefined ? "Last two weeks: " : ""}
                  {busy}
                </p>
              ) : null}
            </div>
            <div className="flex items-center gap-3 text-xs">
              {onLog && part.has_log !== false ? (
                <button
                  type="button"
                  data-testid={`log-${part.name}`}
                  className="underline underline-offset-4"
                  onClick={() => onLog(part)}
                >
                  Its log
                </button>
              ) : null}
              {part.console ? (
                <a
                  href={part.console}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 underline underline-offset-4"
                >
                  In AWS <ExternalLink className="size-3" />
                </a>
              ) : null}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function PartLog({ base, part, onClose }: { base: string; part: Part; onClose: () => void }) {
  const name = part.address ?? part.name;
  const log = useQuery({
    queryKey: [...queryKeys.deployments.all, "log", base, name],
    queryFn: () =>
      api.get<{ log: string }>(`${base}/log?part=${encodeURIComponent(name)}`, {
        timeoutMs: 100_000,
      }),
    retry: false,
  });
  return (
    <figure className="space-y-2" data-testid="part-log">
      <figcaption className="flex flex-wrap items-center gap-3 text-sm font-medium">
        What {part.name} has written lately
        <button
          type="button"
          className="text-xs font-normal underline underline-offset-4"
          onClick={() => void log.refetch()}
        >
          {log.isFetching ? "Reading…" : "Read it again"}
        </button>
        <button
          type="button"
          className="text-xs font-normal underline underline-offset-4"
          onClick={onClose}
        >
          Close
        </button>
      </figcaption>
      {log.error ? (
        <Problem text={problemText(log.error)} />
      ) : (
        <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-xl border border-stage-rule bg-stage p-3 font-mono text-xs text-stage-ink">
          {log.isPending ? "Reading…" : log.data.log || "It has written nothing."}
        </pre>
      )}
    </figure>
  );
}

/** What AWS has really charged, which is only asked for on purpose because that costs a cent. */
export function RealCosts({
  projectId,
  deployment,
}: {
  projectId: string;
  deployment: Deployment;
}) {
  const look = useMutation({
    mutationFn: () =>
      api.get<Now>(`/projects/${projectId}/deployments/${deployment.id}/now?costs=true`, {
        timeoutMs: 100_000,
      }),
  });
  const bill = look.data?.bill;
  return (
    <div className="space-y-3 text-sm" data-testid="real-costs">
      <div className="flex flex-wrap items-center gap-3">
        <Button
          size="sm"
          variant="outline"
          data-testid="look-at-bill"
          disabled={look.isPending}
          onClick={() => look.mutate()}
        >
          {look.isPending ? "Asking AWS…" : "What did it really cost?"}
        </Button>
        <span className="text-xs text-muted-foreground">AWS charges one cent for the answer.</span>
      </div>
      {look.error ? <Problem text={problemText(look.error)} /> : null}
      {look.data && !bill ? (
        <p>{look.data.notes?.join(" ") || "AWS did not say what it cost."}</p>
      ) : null}
      {bill?.waiting ? <p>{bill.waiting}</p> : null}
      {bill && !bill.waiting ? (
        <ul className="grid gap-3 sm:grid-cols-3">
          {bill.months.map((month) => (
            <li key={month.from} className="fg-note">
              <p className="text-xs text-muted-foreground">
                {new Date(`${month.from}T00:00:00Z`).toLocaleDateString(undefined, {
                  month: "long",
                  year: "numeric",
                  timeZone: "UTC",
                })}
              </p>
              <p className="text-lg font-semibold tabular-nums">{dollars(month.dollars)}</p>
              <ul className="mt-1 text-xs text-muted-foreground">
                {month.services.slice(0, 5).map((one) => (
                  <li key={one.name} className="flex justify-between gap-2">
                    <span className="truncate">{one.name}</span>
                    <span className="tabular-nums">{dollars(one.dollars)}</span>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** The one thing that cannot be undone, so the environment's name has to be typed. In AWS its plan is shown as well. */
export function TakeDown({
  projectId,
  deployment,
  environment,
  inAws,
  kind,
  onStarted,
}: {
  projectId: string;
  deployment: Pick<Deployment, "id">;
  environment: string;
  inAws: boolean;
  kind?: string | null;
  onStarted: (started: Started) => void;
}) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const go = useMutation({
    mutationFn: () =>
      api.post<Started>(`/projects/${projectId}/deployments/${deployment.id}/take-down`, {
        confirm: typed.trim(),
      }),
    onSuccess: onStarted,
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.deployments.all }),
  });
  if (!open) {
    return (
      <Button
        size="sm"
        variant="outline"
        data-testid="take-down"
        className="text-bad"
        onClick={() => setOpen(true)}
      >
        Take it down
      </Button>
    );
  }
  return (
    <form
      className="fg-note is-bad w-full space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        go.mutate();
      }}
    >
      <p>
        {inAws
          ? `Everything ForgeOps has made for ${environment} in AWS is deleted, databases and buckets included. First I show you exactly what that is.`
          : kind === "vercel" || kind === "cloudflare"
            ? `The website is removed from ${kind === "vercel" ? "Vercel" : "Cloudflare Pages"}, and its address stops working.`
            : kind === "docker" || kind === "compose"
              ? "Its containers on this computer are stopped and removed. What is stored in volumes stays."
              : `What runs in ${environment} is removed. What is stored in volumes stays.`}
      </p>
      <label className="block max-w-xs space-y-1.5">
        <span className="font-medium">Type {environment} to go on</span>
        <Input
          autoComplete="off"
          data-testid="take-down-name"
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
        />
      </label>
      {go.error ? <Problem text={problemText(go.error)} /> : null}
      <div className="flex gap-2">
        <Button
          type="submit"
          size="sm"
          variant="destructive"
          data-testid="take-down-go"
          disabled={go.isPending || typed.trim() !== environment}
        >
          {go.isPending ? "Starting…" : inAws ? "Show me what is deleted" : "Take it down"}
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => setOpen(false)}>
          Keep it
        </Button>
      </div>
    </form>
  );
}
