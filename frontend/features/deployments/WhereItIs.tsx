// SPDX-License-Identifier: Apache-2.0
import { Circle, CircleCheck, CircleX, ExternalLink, Loader2, Minus } from "lucide-react";
import { cn } from "@/lib/utils";
import type { DeliveredPlace } from "./run-types";

const STATES: Record<DeliveredPlace["state"], string> = {
  waiting: "Has its turn later",
  working: "On its way",
  online: "Online",
  sent: "Sent",
  failed: "Did not work",
  stopped: "Stopped",
  skipped: "Not tried",
};

/** Every place a deployment goes to, with its links as soon as they are there. */
export function WhereItIs({ places }: { places: DeliveredPlace[] }) {
  if (places.length === 0) return null;
  const there = places.filter((one) => one.state === "online" || one.state === "sent").length;
  return (
    <section
      aria-labelledby="where-it-is"
      data-testid="run-places"
      className="overflow-hidden rounded-xl border border-border bg-card"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-border px-5 py-3">
        <h2 id="where-it-is" className="text-base font-semibold">
          Where it is
        </h2>
        <p className="text-sm tabular-nums text-muted-foreground">
          {there} of {places.length} {places.length === 1 ? "place" : "places"} done
        </p>
      </div>
      <ul>
        {places.map((place) => (
          <li
            key={place.stage}
            data-testid={`place-${place.kind}`}
            data-status={place.state === "working" ? "running" : place.state}
            className="flex items-start gap-3 border-b border-border px-5 py-3.5 last:border-b-0"
          >
            <Mark state={place.state} />
            <div className="min-w-0 flex-1 space-y-1">
              <p className="flex flex-wrap items-baseline gap-x-2 text-sm">
                <span className="font-medium first-letter:uppercase">{place.place}</span>
                <span
                  className={cn(
                    "text-xs",
                    place.state === "failed"
                      ? "text-rose-700 dark:text-rose-400"
                      : "text-muted-foreground",
                  )}
                >
                  {STATES[place.state]}
                </span>
              </p>
              {place.links.length > 0 ? (
                <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
                  {place.links.map((link) => (
                    <a
                      key={link.url}
                      href={link.url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex min-w-0 items-center gap-1 break-all font-medium underline underline-offset-4"
                    >
                      {link.label} <ExternalLink aria-hidden className="size-3.5 shrink-0" />
                    </a>
                  ))}
                </p>
              ) : null}
              {place.error ? (
                <p className="line-clamp-3 whitespace-pre-wrap break-words text-xs text-muted-foreground">
                  {place.error}
                </p>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Mark({ state }: { state: DeliveredPlace["state"] }) {
  const look = "mt-0.5 size-4 shrink-0";
  if (state === "online" || state === "sent")
    return <CircleCheck aria-hidden className={cn(look, "text-emerald-600")} />;
  if (state === "failed") return <CircleX aria-hidden className={cn(look, "text-rose-600")} />;
  if (state === "working")
    return <Loader2 aria-hidden className={cn(look, "animate-spin text-sky-600")} />;
  if (state === "waiting")
    return <Circle aria-hidden className={cn(look, "text-muted-foreground/50")} />;
  return <Minus aria-hidden className={cn(look, "text-muted-foreground")} />;
}
