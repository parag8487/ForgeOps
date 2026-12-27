// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { Check, CircleDashed, Loader2, Minus, Pause, Play, Square, Wrench, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { ConnectCommand } from "@/features/agent/ConnectCommand";
import { Switch } from "../parts";
import { Said } from "../Said";
import { over, type Job, type JobStep } from "./types";
import { sayToJob, useJobStore, useShowMe } from "./useJob";

const STATES: Record<Job["status"], string> = {
  proposed: "Press Start, and I do all of this.",
  running: "",
  paused: "Paused. Nothing happens until you go on.",
  done: "Done.",
  stopped: "Stopped.",
  failed: "I could not finish this.",
};

function Mark({ step, active }: { step: JobStep; active: boolean }) {
  const size = "mt-0.5 size-4 shrink-0";
  if (step.state === "done")
    return <Check aria-label="Done" className={cn(size, "text-emerald-600")} />;
  if (step.state === "failed")
    return <X aria-label="Failed" className={cn(size, "text-destructive")} />;
  if (step.state === "changed")
    return <Wrench aria-label="Solved in another way" className={cn(size, "text-amber-600")} />;
  if (step.state === "skipped")
    return <Minus aria-label="Left out" className={cn(size, "text-muted-foreground")} />;
  if (active)
    return <Loader2 aria-label="In progress" className={cn(size, "animate-spin text-sky-600")} />;
  return <CircleDashed aria-label="To come" className={cn(size, "text-muted-foreground/60")} />;
}

/** A job of the engineer: what is to be reached, each step with what came of it, and the buttons to steer it. */
export function JobCard({ job }: { job: Job }) {
  const note = useJobStore((state) => state.note);
  const holding = useJobStore((state) => state.holding);
  const showMe = useShowMe();
  // One press is one answer, however quickly somebody presses twice.
  const [pressed, setPressed] = useState("");
  const press = (word: string) => {
    if (pressed) return;
    setPressed(word);
    void sayToJob(word).finally(() => setPressed(""));
  };
  const { now } = job;
  const running = job.status === "running";
  const asks = running && (now?.kind === "ask" || now?.kind === "user");
  const doing = holding
    ? "You are working on this page, so I wait a moment."
    : note || (running ? (now?.say ?? "") : "");
  return (
    <section
      aria-label={`Job: ${job.goal}`}
      data-testid="engineer-job"
      data-engineer
      className={cn(
        "space-y-3 rounded-xl border bg-card p-4 text-sm",
        asks || job.status === "proposed" ? "border-sky-500/60" : "border-border",
      )}
    >
      <h3 className="font-semibold">{job.goal}</h3>
      <ol className="space-y-2">
        {job.steps.map((step, index) => {
          const active = index === job.at && running;
          return (
            <li key={step.id} data-testid={`job-step-${index}`} className="flex items-start gap-2">
              <Mark step={step} active={active} />
              <div className="min-w-0 flex-1">
                <p
                  className={cn(
                    "break-words",
                    step.state === "todo" && !active && "text-muted-foreground",
                  )}
                >
                  {step.label}
                  {step.care === "alone" && step.state === "todo" ? (
                    <span className="ml-1.5 whitespace-nowrap rounded bg-amber-500/15 px-1.5 text-xs text-amber-700 dark:text-amber-400">
                      I ask you first
                    </span>
                  ) : null}
                </p>
                {step.because && step.state === "todo" ? (
                  <p className="text-xs text-muted-foreground">{step.because}</p>
                ) : null}
                {step.say && !active && step.state !== "todo" ? (
                  <div className="break-words text-xs text-muted-foreground [&_p]:text-xs">
                    <Said text={step.say} />
                  </div>
                ) : null}
                {step.solved.length > 0 && step.state === "done" ? (
                  <p className="text-xs text-muted-foreground">
                    {step.solved.length === 1 ? "One error" : `${step.solved.length} errors`} on the
                    way, solved.
                  </p>
                ) : null}
                {step.link && step.state === "done" ? (
                  <Link
                    href={step.link.path}
                    className="text-xs font-medium underline underline-offset-4"
                  >
                    {step.link.label}
                  </Link>
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>

      <div role="status" className="space-y-1">
        {STATES[job.status] && !over(job) ? (
          <p className="text-muted-foreground">{STATES[job.status]}</p>
        ) : null}
        {job.elsewhere && running ? (
          <p className="text-muted-foreground">Another tab is doing this. You can watch it here.</p>
        ) : doing ? (
          <p className={cn("break-words", asks ? "font-medium" : "text-muted-foreground")}>
            {doing}
          </p>
        ) : null}
        {over(job) && job.status !== "done" ? (
          <div className={job.status === "failed" ? "text-destructive" : "text-muted-foreground"}>
            <Said text={`${STATES[job.status]} ${job.said}`} />
          </div>
        ) : null}
      </div>

      {running && now?.pair && !job.elsewhere ? (
        <ConnectCommand
          projectId={now.pair.project_id}
          folder={now.pair.folder}
          installed={now.pair.installed}
        />
      ) : null}

      {over(job) ? null : (
        <div className="flex flex-wrap items-center gap-2">
          {job.status === "proposed" ? (
            <Button size="sm" disabled={pressed !== ""} onClick={() => press("start")}>
              <Play /> Start
            </Button>
          ) : null}
          {running && now?.kind === "ask"
            ? now.choices.map((choice, index) => (
                <Button
                  key={choice.word}
                  size="sm"
                  variant={index === 0 ? "default" : "outline"}
                  disabled={pressed !== ""}
                  onClick={() => press(choice.word)}
                >
                  {choice.label}
                </Button>
              ))
            : null}
          {running && now?.kind === "user" ? (
            <Button
              size="sm"
              variant="outline"
              disabled={pressed !== ""}
              onClick={() => press("skip")}
            >
              Leave this out
            </Button>
          ) : null}
          {running && now?.kind !== "ask" ? (
            <Button
              size="sm"
              variant="outline"
              disabled={pressed !== ""}
              onClick={() => press("pause")}
            >
              <Pause /> Pause
            </Button>
          ) : null}
          {job.status === "paused" ? (
            <Button size="sm" disabled={pressed !== ""} onClick={() => press("resume")}>
              <Play /> Go on
            </Button>
          ) : null}
          {now?.kind === "ask" && now.choices.some((choice) => choice.word === "stop") ? null : (
            <Button
              size="sm"
              variant="ghost"
              disabled={pressed !== ""}
              onClick={() => press("stop")}
            >
              {job.status === "proposed" ? (
                "No"
              ) : (
                <>
                  <Square /> Stop
                </>
              )}
            </Button>
          )}
        </div>
      )}
      {over(job) ? null : (
        <div className="flex items-center justify-between gap-3 border-t border-border pt-2.5 text-xs text-muted-foreground">
          <span>Show me each step on its page</span>
          <Switch checked={showMe.on} onChange={showMe.set} label="Show me each step on its page" />
        </div>
      )}
    </section>
  );
}
