// SPDX-License-Identifier: Apache-2.0
"use client";

import { canAsk, useAnswers, useAsking } from "@/features/answers/answers";
import { AnswerSpark } from "@/features/answers/AnswerChart";
import { Empty } from "@/components/ui/page";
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
import { nameOf } from "@/features/projects/lanes";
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
  /** Says which place it is, also after something newer was delivered there. */
  key?: string;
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
      <Empty
        title="Nothing has been deployed yet."
        action={
          <Button asChild>
            <Link href="/deploy">Deploy a project</Link>
          </Button>
        }
      >
        What you deploy is listed here with its address, its state and what it costs.
      </Empty>
    );
  }
  const monthly = places.reduce((sum, one) => sum + (one.running?.monthly ?? 0), 0);
  const projects = [...new Set(places.map((one) => one.project_id))];
  return (
    <div className="space-y-12">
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
          <section key={id} aria-label={mine[0].project}>
            <h2 className="fg-h2 mb-3">
              <Link href={`/projects/${id}`} className="underline-offset-4 hover:underline">
                {mine[0].project}
              </Link>
            </h2>
            <ul className="fg-rows">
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

/** One place of a project: where it is, how it stands, and the button that removes it. */
export function PlaceRow({ place }: { place: Place }) {
  const main = place.running ?? place.newest;
  if (!main) return null;
  const other = place.newest && place.newest.id !== main.id ? place.newest : null;
  // Without anything that runs, the newest is what took it down or never got there.
  const removed = !place.running && main.status === "applied";
  const state = stateOf(main.status, removed);
  const href = (one: One) => `/projects/${place.project_id}/deployments/${one.id}`;
  // The name says which place it is. In AWS there are many of it.
  const where =
    main.kind === "aws"
      ? `in ${place.region ?? "AWS"}${place.account ? ` of ${place.account}` : ""}`
      : "";
  return (
    <li className="fg-place" data-testid={`place-${place.project}-${place.environment}`}>
      <div className="flex flex-wrap items-center gap-2 self-start">
        <Link
          href={href(main)}
          className="basis-full font-medium underline-offset-4 hover:underline"
        >
          {nameOf(place)}
        </Link>
        <span className="text-ink-2">{place.environment}</span>
        <Badge variant={state.variant}>{state.label}</Badge>
      </div>
      <div className="min-w-0 space-y-1">
        {main.address && !removed ? (
          <a
            href={main.address}
            target="_blank"
            rel="noreferrer"
            className="inline-flex max-w-full items-center gap-1.5 font-medium underline underline-offset-4"
          >
            <span className="truncate">{main.address}</span>
            <ExternalLink className="size-3.5 shrink-0" />
          </a>
        ) : null}
        <p className="text-ink-2">
          {[main.title, removed ? "" : where].filter(Boolean).join(", ")}
        </p>
        {main.status === "failed" || main.status === "degraded" ? (
          <p className="text-bad">{main.error?.split("\n")[0]}</p>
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
        <PlaceActions place={place} main={main} />
      </div>
      <div className="space-y-1 md:text-right">
        {place.running?.status === "applied" && canAsk(main.address) && !removed ? (
          <Speed address={main.address} />
        ) : null}
        {main.monthly && !removed ? (
          <p className="font-medium tabular-nums">{dollars(main.monthly)} a month</p>
        ) : null}
        <p className="text-sm text-ink-2">
          {ago(main.completed_at ?? main.created_at)}
          {place.deployments > 1 ? `, ${place.deployments} deployments` : ""}
        </p>
      </div>
    </li>
  );
}

/** How fast it answers right now, and how it did before. Asked seldom here: the list may be long. */
function Speed({ address }: { address: string }) {
  useAsking(address, 15_000);
  const last = useAnswers(address).at(-1);
  if (!last) return null;
  return (
    <p className="fg-place-speed md:justify-end">
      <AnswerSpark address={address} />
      {last.ms === null ? (
        <span className="text-bad">no answer</span>
      ) : (
        <span>
          <span className="font-medium">{last.ms}</span> ms
        </span>
      )}
    </p>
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
    <div className="flex flex-wrap items-center gap-3 pt-2">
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
      {/* In AWS it costs money, so nothing that runs there may be lost sight of. */}
      {!place.running || place.running.kind !== "aws" ? (
        <button
          type="button"
          className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
          disabled={forget.isPending}
          title={
            place.running ? "It stays as it is, and ForgeOps no longer looks after it" : undefined
          }
          onClick={() => forget.mutate()}
        >
          {!place.running
            ? "Remove from this list"
            : ["vercel", "cloudflare"].includes(place.running.kind ?? "")
              ? "Keep it online and remove it from this list"
              : "Let it run and remove it from this list"}
        </button>
      ) : null}
      {forget.error ? <Problem text={problemText(forget.error)} /> : null}
    </div>
  );
}
