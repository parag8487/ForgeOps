// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { dollars } from "@/lib/money";
import { ago } from "@/lib/when";
import { TakeDown } from "./LookAfter";
import { NOT_ENDED, stateOf } from "./states";

interface One {
  id: string;
  status: string;
  healthy: boolean | null;
  kind: string | null;
  title: string | null;
  address: string | null;
  monthly: number | null;
  error: string | null;
  created_at: string;
  completed_at: string | null;
}

/** Something that is deployed to one environment: what is there now, and the newest attempt when that is another. */
export interface Place {
  project_id: string;
  project: string;
  environment_id: string;
  environment: string;
  environment_kind: string;
  account: string | null;
  region: string | null;
  deployments: number;
  running: One | null;
  newest: One | null;
}

const WHERE: Record<string, string> = {
  docker: "on your computer",
  compose: "on your computer",
  kubernetes: "in a Kubernetes cluster",
  helm: "in a Kubernetes cluster",
  opentofu: "in a cloud account",
  vercel: "on Vercel",
  cloudflare: "on Cloudflare Pages",
};

/** Everything that runs, in every project. The page somebody opens in the morning. */
export function Everywhere() {
  const everything = useQuery({
    queryKey: queryKeys.deployments.everywhere(),
    queryFn: () => api.get<{ places: Place[] }>("/deployments"),
    refetchInterval: (query) =>
      (query.state.data?.places ?? []).some((one) => NOT_ENDED.includes(one.newest?.status ?? ""))
        ? 3000
        : 30_000,
  });
  if (everything.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading…
      </p>
    );
  }
  if (everything.error) return <Problem text={problemText(everything.error)} />;
  const places = everything.data.places;
  if (places.length === 0) {
    return (
      <div className="space-y-4 rounded-lg border border-dashed border-border p-8 text-center text-sm">
        <p className="text-muted-foreground">Nothing has been deployed yet.</p>
        <Button asChild>
          <Link href="/deploy">Deploy a project</Link>
        </Button>
      </div>
    );
  }
  const monthly = places.reduce((sum, one) => sum + (one.running?.monthly ?? 0), 0);
  const projects = [...new Set(places.map((one) => one.project_id))];
  return (
    <div className="space-y-8">
      {monthly > 0 ? (
        <p className="text-sm" data-testid="all-costs">
          Together they cost about{" "}
          <strong className="text-base tabular-nums">{dollars(monthly)}</strong> a month in AWS, by
          its price list and before traffic.
        </p>
      ) : null}
      {projects.map((id) => {
        const mine = places.filter((one) => one.project_id === id);
        return (
          <section key={id} aria-label={mine[0].project} className="space-y-3">
            <h2 className="text-base font-semibold">
              <Link href={`/projects/${id}`} className="underline-offset-4 hover:underline">
                {mine[0].project}
              </Link>
            </h2>
            <ul className="divide-y divide-border rounded-xl border border-border bg-card">
              {mine.map((one) => (
                <PlaceRow
                  key={`${one.environment_id}-${(one.running ?? one.newest)?.id}`}
                  place={one}
                />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

function PlaceRow({ place }: { place: Place }) {
  const main = place.running ?? place.newest;
  if (!main) return null;
  const other = place.newest && place.newest.id !== main.id ? place.newest : null;
  // Without anything that runs, the newest is what took it down or never got there.
  const removed = !place.running && main.status === "applied";
  const state = stateOf(main.status, removed);
  const href = (one: One) => `/projects/${place.project_id}/deployments/${one.id}`;
  const where =
    main.kind === "aws"
      ? `in ${place.region ?? "AWS"}${place.account ? ` of ${place.account}` : ""}`
      : (WHERE[main.kind ?? ""] ?? "");
  return (
    <li
      className="flex flex-wrap items-start justify-between gap-4 p-4 text-sm"
      data-testid={`place-${place.project}-${place.environment}`}
    >
      <div className="min-w-0 space-y-1">
        <p className="flex flex-wrap items-center gap-2">
          <Link href={href(main)} className="font-medium underline-offset-4 hover:underline">
            {place.environment}
          </Link>
          <Badge variant={state.variant}>{state.label}</Badge>
        </p>
        <p className="text-muted-foreground">
          {[main.title, removed ? "" : where].filter(Boolean).join(", ")}
        </p>
        {main.address && !removed ? (
          <a
            href={main.address}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 underline underline-offset-4"
          >
            {main.address} <ExternalLink className="size-3" />
          </a>
        ) : null}
        {main.status === "failed" || main.status === "degraded" ? (
          <p className="text-rose-700 dark:text-rose-400">{main.error?.split("\n")[0]}</p>
        ) : null}
        {other ? (
          <p>
            <Link href={href(other)} className="underline underline-offset-4">
              The newest change
            </Link>
            : {stateOf(other.status).label.toLowerCase()}
            {other.error ? `. ${other.error.split("\n")[0].slice(0, 200)}` : ""}
          </p>
        ) : null}
      </div>
      <div className="shrink-0 space-y-1 text-right">
        {main.monthly && !removed ? (
          <p className="font-medium tabular-nums">{dollars(main.monthly)} a month</p>
        ) : null}
        <p className="text-xs text-muted-foreground">
          {ago(main.completed_at ?? main.created_at)}
          {place.deployments > 1 ? `, ${place.deployments} deployments` : ""}
        </p>
      </div>
      <PlaceActions place={place} main={main} />
    </li>
  );
}

/** Taking down what runs, and clearing away what does not. */
function PlaceActions({ place, main }: { place: Place; main: One }) {
  const client = useQueryClient();
  const router = useRouter();
  const forget = useMutation({
    mutationFn: () => api.post(`/projects/${place.project_id}/deployments/${main.id}/forget`),
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.deployments.all }),
  });
  if ([main, place.newest].some((one) => NOT_ENDED.includes(one?.status ?? ""))) return null;
  return (
    <div className="flex basis-full flex-wrap items-center gap-3">
      {place.running ? (
        <TakeDown
          projectId={place.project_id}
          deployment={place.running}
          environment={place.environment}
          inAws={place.running.kind === "aws"}
          kind={place.running.kind}
          onStarted={({ deployment }) => {
            // In a cloud somebody has to look at what goes first. Elsewhere the list shows it at once.
            if (deployment && place.running?.kind === "aws") {
              router.push(`/projects/${place.project_id}/deployments/${deployment.id}`);
            }
          }}
        />
      ) : null}
      {!place.running || ["vercel", "cloudflare"].includes(place.running.kind ?? "") ? (
        <button
          type="button"
          className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
          disabled={forget.isPending}
          title={
            place.running ? "It stays online, and ForgeOps no longer looks after it" : undefined
          }
          onClick={() => forget.mutate()}
        >
          {place.running ? "Keep it online and remove it from this list" : "Remove from this list"}
        </button>
      ) : null}
      {forget.error ? <Problem text={problemText(forget.error)} /> : null}
    </div>
  );
}
