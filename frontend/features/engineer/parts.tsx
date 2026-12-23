// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Check, HardHat, Loader2, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { Evidence } from "./types";
import type { StreamState } from "./useEngineerStream";

/** One step of the flow. A finished one folds to a line that says what was decided, and can be opened again. */
export function Section({
  number,
  title,
  state,
  summary,
  onChange,
  changeLabel = "Change",
  children,
}: {
  number: number;
  title: string;
  state: "waiting" | "open" | "done";
  summary?: React.ReactNode;
  /** Offered on a finished step. Absent when it cannot be changed any more. */
  onChange?: () => void;
  changeLabel?: string;
  children?: React.ReactNode;
}) {
  const headingId = useId();
  return (
    <section
      aria-labelledby={headingId}
      data-testid={`step-${number}`}
      data-state={state}
      className={cn(
        "rounded-xl border bg-card transition-colors",
        state === "open" ? "border-border shadow-sm" : "border-border/60",
      )}
    >
      <header className="flex items-start gap-4 p-5">
        <span
          aria-hidden
          className={cn(
            "mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold",
            state === "done" && "bg-emerald-600 text-white",
            state === "open" && "bg-primary text-primary-foreground",
            state === "waiting" && "border border-border text-muted-foreground",
          )}
        >
          {state === "done" ? <Check className="size-4" /> : number}
        </span>
        <div className="min-w-0 flex-1">
          <h2
            id={headingId}
            className={cn(
              "text-base font-semibold",
              state === "waiting" && "text-muted-foreground",
            )}
          >
            {title}
          </h2>
          {state !== "open" && summary ? (
            <div className="mt-1 text-sm text-muted-foreground">{summary}</div>
          ) : null}
        </div>
        {state === "done" && onChange ? (
          <Button type="button" variant="ghost" size="sm" onClick={onChange}>
            {changeLabel}
          </Button>
        ) : null}
      </header>
      {state === "open" ? <div className="space-y-5 px-5 pb-6 sm:pl-16">{children}</div> : null}
    </section>
  );
}

/** Something the engineer says, told apart from what the page says. */
export function EngineerSays({
  children,
  tone = "plain",
}: {
  children: React.ReactNode;
  tone?: "plain" | "warning";
}) {
  return (
    <div className="flex gap-3">
      <span
        aria-hidden
        className={cn(
          "flex size-8 shrink-0 items-center justify-center rounded-full",
          tone === "warning"
            ? "bg-amber-500/15 text-amber-700 dark:text-amber-400"
            : "bg-sky-500/15 text-sky-700 dark:text-sky-400",
        )}
      >
        <HardHat className="size-4" />
      </span>
      <div className="min-w-0 flex-1 space-y-2 pt-1 text-sm leading-relaxed">{children}</div>
    </div>
  );
}

/** After this long without a word from the model, the user is told what is being waited for. */
const QUIET_SECONDS = 25;

/** Seconds since `running` became true. */
function useSeconds(running: boolean): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!running) return;
    const began = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - began) / 1000)), 1000);
    return () => {
      clearInterval(timer);
      setSeconds(0);
    };
  }, [running]);
  return seconds;
}

/** What the engineer is doing right now, and its own reasoning for whoever wants to follow it. */
export function Thinking({ stream, idle }: { stream: StreamState; idle?: string }) {
  const box = useRef<HTMLPreElement | null>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [stream.thinking]);
  const seconds = useSeconds(stream.running);
  if (!stream.running && stream.error === null) return null;
  const current = stream.notes.at(-1) ?? idle ?? "Working";
  return (
    <div className="space-y-3" data-testid="engineer-working">
      {stream.running ? (
        <div role="status" aria-live="polite" className="flex items-center gap-2.5 text-sm">
          <Loader2 className="size-4 shrink-0 animate-spin text-sky-600" />
          <span className="font-medium">{current}</span>
          {seconds >= 5 ? (
            <span aria-hidden className="text-xs tabular-nums text-muted-foreground">
              {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
            </span>
          ) : null}
        </div>
      ) : null}
      {stream.running && !stream.thinking && seconds >= QUIET_SECONDS ? (
        <p className="pl-6 text-xs text-muted-foreground">
          The AI provider is busy and has not begun to answer. I ask another model as well when this
          goes on. You can leave this page; the plan is kept.
        </p>
      ) : null}
      {stream.running && stream.notes.length > 1 ? (
        <ul className="space-y-1 pl-6 text-xs text-muted-foreground">
          {stream.notes.slice(0, -1).map((note, index) => (
            <li key={`${index}-${note}`} className="flex gap-1.5">
              <Check className="mt-0.5 size-3 shrink-0 text-emerald-600" /> {note}
            </li>
          ))}
        </ul>
      ) : null}
      {stream.running && stream.thinking ? (
        <details open className="rounded-lg border border-border/70 bg-muted/30">
          <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-muted-foreground">
            What it is thinking
          </summary>
          <pre
            ref={box}
            className="max-h-44 overflow-y-auto whitespace-pre-wrap px-3 pb-3 font-sans text-xs leading-relaxed text-muted-foreground"
          >
            {stream.thinking.replaceAll("**", "")}
          </pre>
        </details>
      ) : null}
      {stream.error ? <Problem text={stream.error} /> : null}
    </div>
  );
}

/** Something went wrong, in the words of whoever knows why. Links to where a known cause is put right. */
export function Problem({ text }: { text: string }) {
  const cure = /api key|models page|no ai model/i.test(text)
    ? { href: "/models", label: "Open the Models page" }
    : /agent/i.test(text) && /pair|connected|start/i.test(text)
      ? { href: "/pairing", label: "Connect the agent" }
      : /github account/i.test(text)
        ? { href: "/settings/integrations", label: "Connect GitHub" }
        : /AWS (?:sign-in|login)|access key/i.test(text)
          ? { href: "/settings/integrations", label: "Open the AWS account" }
          : null;
  return (
    <div
      role="alert"
      className="flex gap-2.5 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm"
    >
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-destructive" />
      <div className="min-w-0 space-y-1">
        <p className="whitespace-pre-wrap break-words">{text}</p>
        {cure ? (
          <Link className="font-medium underline underline-offset-4" href={cure.href}>
            {cure.label}
          </Link>
        ) : null}
      </div>
    </div>
  );
}

/** The lines of the project a statement comes from. */
export function Seen({ evidence }: { evidence: readonly Evidence[] }) {
  const found = evidence.filter((item) => item.line !== null);
  if (found.length === 0) return null;
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label="Seen in">
      {found.map((item) => (
        <li key={`${item.path}:${item.line}`}>
          <code
            title={item.quote}
            className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground"
          >
            {item.path}:{item.line}
          </code>
        </li>
      ))}
    </ul>
  );
}

export function Switch({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-50",
        checked ? "bg-emerald-600" : "bg-muted-foreground/30",
      )}
    >
      <span
        aria-hidden
        className={cn(
          "inline-block size-4 rounded-full bg-white shadow transition-transform",
          checked ? "translate-x-[18px]" : "translate-x-0.5",
        )}
      />
    </button>
  );
}

export interface ModelChoice {
  endpoint_id: string | null;
  model: string;
  provider: string;
  available: boolean;
  reason: string | null;
}

/** Every model this installation can use, as the server lists them. */
export const useModels = () =>
  useQuery({
    queryKey: queryKeys.plans.models(),
    queryFn: () => api.get<ModelChoice[]>("/generation/models"),
    staleTime: 60_000,
    retry: false,
  });

/** Which model thinks. The automatic choice says what it is, and one that cannot be called says why. */
export function ModelSelect({
  value,
  onChange,
  disabled,
}: {
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const models = useModels();
  const chosen = models.data?.find((m) => (m.endpoint_id ?? "") === value);
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium">
        AI model
      </label>
      <select
        id={id}
        value={value}
        disabled={disabled || !models.data}
        onChange={(event) => onChange(event.target.value)}
        className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {(models.data ?? []).map((model) => (
          <option key={model.endpoint_id ?? ""} value={model.endpoint_id ?? ""}>
            {model.endpoint_id === null ? `Automatic (${model.model})` : model.model}
            {model.available ? "" : " — not ready"}
          </option>
        ))}
      </select>
      {chosen && !chosen.available ? (
        <p className="text-xs text-amber-700 dark:text-amber-400">
          {chosen.reason ?? "This model is not ready."}{" "}
          <Link href="/models" className="underline underline-offset-2">
            Add its key
          </Link>
        </p>
      ) : null}
    </div>
  );
}
