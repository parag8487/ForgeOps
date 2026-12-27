// SPDX-License-Identifier: Apache-2.0
"use client";

import { Check, Loader2, Minus, X } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Gate } from "./run-types";

const LOOK: Record<Gate["status"], { box: string; word: string }> = {
  pending: { box: "border-border text-muted-foreground", word: "to come" },
  running: { box: "border-sky-500 bg-sky-500/10", word: "in progress" },
  succeeded: { box: "border-emerald-600/50 bg-emerald-500/10", word: "passed" },
  failed: { box: "border-rose-600/60 bg-rose-500/10", word: "failed" },
  skipped: { box: "border-dashed border-border text-muted-foreground", word: "not done" },
};

/** The eight gates every deployment goes through, on one line. The steps below them are this plan's own. */
export function Gates({ gates }: { gates: Gate[] }) {
  if (gates.length === 0) return null;
  return (
    <ol
      aria-label="The gates of the pipeline"
      data-testid="run-gates"
      className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8"
    >
      {gates.map((gate) => {
        // The repair has a turn only when something fails, so "to come" would be wrong for it.
        const idle = gate.id === "G8" && gate.status === "pending";
        return (
          <li
            key={gate.id}
            data-testid={`gate-${gate.id}`}
            data-status={gate.status}
            title={gate.note ? `${gate.what}. ${gate.note}.` : gate.what}
            className={cn("rounded-lg border px-3 py-2", LOOK[gate.status].box)}
          >
            <span className="flex items-center justify-between text-xs font-semibold">
              {gate.id}
              <Sign status={gate.status} />
            </span>
            <span className="block truncate text-sm font-medium">{gate.name}</span>
            <span className="block text-xs text-muted-foreground">
              {idle ? "if needed" : LOOK[gate.status].word}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function Sign({ status }: { status: Gate["status"] }) {
  const size = "size-3.5";
  if (status === "running")
    return <Loader2 aria-hidden className={cn(size, "animate-spin text-sky-600")} />;
  if (status === "succeeded") return <Check aria-hidden className={cn(size, "text-emerald-600")} />;
  if (status === "failed") return <X aria-hidden className={cn(size, "text-rose-600")} />;
  if (status === "skipped") return <Minus aria-hidden className={size} />;
  return null;
}
