// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDownToLine, Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { RunLogLine } from "./run-types";

function clock(at: string | null | undefined): string {
  const date = new Date(at ?? "");
  return Number.isNaN(date.getTime()) ? "" : date.toTimeString().slice(0, 8);
}

/** Commands and raw tool output read in mono; plain sentences from the engineer read in sans. */
function isTechnicalLine(message: string, level: string): boolean {
  if (level === "ERROR") return true;
  const t = message.trim();
  if (
    /^(\$|>|#|\[|\/|\+|-|\||\{|\}|Step \d|Traceback|Error:|npm |pnpm |docker |kubectl |tofu |git )/i.test(
      t,
    )
  ) {
    return true;
  }
  if (/(--[a-z]+|\bexit code\b|\bstdout\b|\bstderr\b|:\d+:\d+)/i.test(t)) return true;
  return false;
}

/** Everything the run said, of one step or of all. It follows the newest line until the reader scrolls up. */
export function RunLog({
  lines,
  titleOf,
  stage,
  onStage,
}: {
  lines: readonly RunLogLine[];
  /** The name of a step in words. */
  titleOf: (stage: string) => string;
  /** Only this step, or all with `null`. */
  stage: string | null;
  onStage: (stage: string | null) => void;
}) {
  const box = useRef<HTMLDivElement | null>(null);
  const [follow, setFollow] = useState(true);
  // What was said before the page was opened is there at once. What comes while somebody reads arrives.
  const [opened] = useState(() => Date.now());
  const [search, setSearch] = useState("");
  const [copied, setCopied] = useState<"Copied" | "Your browser did not allow it" | null>(null);
  const stages = useMemo(() => [...new Set(lines.map((line) => line.stage_name))], [lines]);
  const shown = useMemo(() => {
    const wanted = search.trim().toLowerCase();
    return lines.filter(
      (line) =>
        (stage === null || line.stage_name === stage) &&
        (wanted === "" || line.message.toLowerCase().includes(wanted)),
    );
  }, [lines, stage, search]);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [follow, shown]);

  const copy = async () => {
    const text = shown.map((l) => `${l.created_at ?? ""} ${l.level} ${l.message}`).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopied("Copied");
    } catch {
      setCopied("Your browser did not allow it");
    }
    setTimeout(() => setCopied(null), 2500);
  };

  return (
    <section aria-labelledby="run-log" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="run-log" className="fg-h2">
          Log{" "}
          <span className="fg-mono ml-1.5 font-normal tabular-nums text-ink-2">
            {shown.length} {shown.length === 1 ? "line" : "lines"}
          </span>
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Step"
            value={stage ?? ""}
            onChange={(event) => onStage(event.target.value || null)}
            className="fg-field w-44"
          >
            <option value="">All steps</option>
            {stages.map((name) => (
              <option key={name} value={name}>
                {titleOf(name)}
              </option>
            ))}
          </select>
          <Input
            aria-label="Search the log"
            placeholder="Search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="w-40"
          />
          <Button
            variant="outline"
            size="sm"
            disabled={shown.length === 0}
            onClick={() => void copy()}
          >
            <Copy /> <span aria-live="polite">{copied ?? "Copy"}</span>
          </Button>
        </div>
      </div>
      <div className="relative border-t border-rule">
        <div
          ref={box}
          data-testid="run-log"
          tabIndex={0}
          role="log"
          aria-live="off"
          aria-label="What the run said"
          onScroll={(event) => {
            const { scrollTop, scrollHeight, clientHeight } = event.currentTarget;
            setFollow(scrollHeight - scrollTop - clientHeight < 40);
          }}
          className="max-h-[38rem] min-h-40 overflow-y-auto py-2 text-sm leading-relaxed text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {shown.length === 0 ? (
            <p className="py-2 text-sm text-ink-2">
              {lines.length === 0 ? "Nothing yet." : "No line matches that."}
            </p>
          ) : (
            shown.map((line) => {
              const mono = isTechnicalLine(line.message, line.level);
              const fresh = Date.parse(line.created_at ?? "") > opened;
              return (
                <div
                  key={line.log_seq}
                  className={cn(
                    "grid grid-cols-[68px_minmax(0,1fr)] items-baseline gap-3 py-1",
                    fresh
                      ? "fg-arrive"
                      : "[contain-intrinsic-size:auto_1.75rem] [content-visibility:auto]",
                  )}
                >
                  <button
                    type="button"
                    tabIndex={-1}
                    data-tip={titleOf(line.stage_name)}
                    aria-label={`${clock(line.created_at)}, ${titleOf(line.stage_name)}`}
                    onClick={() => onStage(line.stage_name)}
                    className="fg-mono select-none text-left tabular-nums text-ink-2 hover:text-ink hover:underline"
                  >
                    {clock(line.created_at)}
                  </button>
                  <span
                    className={cn(
                      "min-w-0 whitespace-pre-wrap break-words",
                      mono ? "fg-mono leading-relaxed" : "font-sans text-[0.9rem]",
                      line.level === "ERROR" && "text-bad",
                      line.level === "WARN" &&
                        "text-ink underline decoration-rule-2 underline-offset-2",
                    )}
                  >
                    {line.level === "ERROR" || line.level === "WARN" ? (
                      <span className="font-semibold">{line.level} </span>
                    ) : null}
                    {fresh && !mono
                      ? line.message.split(" ").map((word, i) => (
                          <span
                            key={i}
                            className="fg-arrive"
                            style={{ animationDelay: `${Math.min(i, 30) * 28}ms` }}
                          >
                            {word}{" "}
                          </span>
                        ))
                      : line.message}
                  </span>
                </div>
              );
            })
          )}
        </div>
        {follow ? null : (
          <Button
            size="sm"
            variant="secondary"
            className="absolute bottom-3 right-3 border border-rule-2 shadow-sm"
            onClick={() => setFollow(true)}
          >
            <ArrowDownToLine /> Newest
          </Button>
        )}
      </div>
    </section>
  );
}
