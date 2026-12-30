// SPDX-License-Identifier: Apache-2.0
"use client";

import { Loader2, Minus, X } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Gate } from "./run-types";

/** The eight gates (G1 to G8) as a hairline checklist matching the Hot Metal language. */
export function Gates({ gates }: { gates: Gate[] }) {
  if (gates.length === 0) return null;
  return (
    <ol
      aria-label="The gates of the pipeline"
      data-testid="run-gates"
      className="divide-y divide-rule border-t border-rule"
    >
      {gates.map((gate) => {
        const idle = gate.id === "G8" && gate.status === "pending";
        const word = idle
          ? "if needed"
          : {
              pending: "to come",
              running: "in progress",
              succeeded: "passed",
              failed: "failed",
              skipped: "not done",
            }[gate.status];
        return (
          <li
            key={gate.id}
            data-testid={`gate-${gate.id}`}
            data-status={gate.status}
            title={gate.note ? `${gate.what}. ${gate.note}.` : gate.what}
            className={cn(
              "grid grid-cols-[22px_36px_minmax(0,1fr)_auto] items-baseline gap-3 py-2.5 text-sm",
              gate.status === "succeeded"
                ? "text-ink"
                : gate.status === "failed"
                  ? "text-bad"
                  : "text-ink-2",
            )}
          >
            <span className="self-center">
              <Sign status={gate.status} />
            </span>
            <span className="fg-mono text-xs">{gate.id}</span>
            <span className="truncate font-medium">{gate.name}</span>
            <span className="text-xs text-ink-2">{word}</span>
          </li>
        );
      })}
    </ol>
  );
}

function Sign({ status }: { status: Gate["status"] }) {
  const size = "size-4";
  if (status === "running") {
    return <Loader2 aria-hidden className={cn(size, "animate-spin text-hot-ink")} />;
  }
  if (status === "succeeded")
    return (
      <svg viewBox="0 0 16 16" aria-hidden className={cn(size, "text-ink")}>
        <path
          className="fg-tick"
          pathLength={1}
          d="M3 8.5l3.4 3.4L13 4.6"
          fill="none"
          stroke="currentColor"
          strokeWidth={2}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  if (status === "failed") return <X aria-hidden className={cn(size, "text-bad")} />;
  if (status === "skipped") return <Minus aria-hidden className={size} />;
  return null;
}
