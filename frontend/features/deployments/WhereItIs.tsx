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
    <section aria-labelledby="where-it-is" data-testid="run-places" className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="where-it-is" className="fg-h2">
          Where it is
        </h2>
        <p className="fg-mono text-ink-2">
          {there} of {places.length} {places.length === 1 ? "place" : "places"} done
        </p>
      </div>
      <ul className="divide-y divide-rule border-t border-rule">
        {places.map((place) => (
          <li
            key={place.stage}
            data-testid={`place-${place.kind}`}
            data-status={place.state === "working" ? "running" : place.state}
            className="flex items-start gap-3 py-3.5"
          >
            <Mark state={place.state} />
            <div className="min-w-0 flex-1 space-y-1">
              <p className="flex flex-wrap items-baseline gap-x-2 text-sm">
                <span className="font-medium first-letter:uppercase">{place.place}</span>
                <span
                  className={cn("text-xs", place.state === "failed" ? "text-bad" : "text-ink-2")}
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
                <p className="line-clamp-3 whitespace-pre-wrap break-words text-xs text-ink-2">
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
    return <CircleCheck aria-hidden className={cn(look, "text-ink")} />;
  if (state === "failed") return <CircleX aria-hidden className={cn(look, "text-bad")} />;
  if (state === "working")
    return <Loader2 aria-hidden className={cn(look, "animate-spin text-hot-ink")} />;
  if (state === "waiting") return <Circle aria-hidden className={cn(look, "text-rule-2")} />;
  return <Minus aria-hidden className={cn(look, "text-ink-2")} />;
}
