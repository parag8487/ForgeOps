// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import {
  Check,
  ChevronDown,
  ChevronUp,
  CircleDashed,
  Loader2,
  Minus,
  Pause,
  Play,
  Square,
  Wrench,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { ConnectCommand } from "@/features/agent/ConnectCommand";
import { Switch } from "../parts";
import { Said } from "../Said";
import { needsUser, over, type Job, type JobStep, type Now } from "./types";
import { OwnWords } from "./OwnWords";
import { Understood } from "./Understood";
import { sayToJob, useJobStore, useShowMe } from "./useJob";

const STATES: Record<Job["status"], string> = {
  proposed: "This is what I understood. Shall I start?",
  running: "",
  paused: "Paused. Nothing happens until you go on.",
  done: "Done.",
  stopped: "Stopped.",
  failed: "I could not finish this.",
};

/** Stands for the field in the place of a button's word. */
const TYPED = " typed";

function Mark({ step, active }: { step: JobStep; active: boolean }) {
  const size = "mt-[3px] size-4 shrink-0";
  if (step.state === "done") return <Check aria-label="Done" className={cn(size, "text-ink")} />;
  if (step.state === "failed") return <X aria-label="Failed" className={cn(size, "text-bad")} />;
  if (step.state === "changed")
    return <Wrench aria-label="Solved in another way" className={cn(size, "text-ink-2")} />;
  if (step.state === "skipped")
    return <Minus aria-label="Left out" className={cn(size, "text-ink-2")} />;
  if (active)
    return <Loader2 aria-label="In progress" className={cn(size, "animate-spin text-hot-ink")} />;
  return <CircleDashed aria-label="To come" className={cn(size, "text-rule-2")} />;
}

const WAYS = [
  { word: "itself", label: "Automatic", detail: "It goes to the end by itself." },
  { word: "steps", label: "Step by step", detail: "I show each choice and wait for your yes." },
] as const;

/**
 * The job over a page. It opens by itself only when there is something to read or to press for the user: before it begins,
 * when it needs them, and at the end. In between it is one line, and the page below it is left alone.
 */
export function JobOverPage({ job }: { job: Job }) {
  const note = useJobStore((state) => state.note);
  const holding = useJobStore((state) => state.holding);
  // Opened by hand, for as long as it is about the same: what needs the user closes again when that is done.
  const own = job.status !== "running" || needsUser(job);
  const [opened, setOpened] = useState(false);
  const [was, setWas] = useState(own);
  if (was !== own) {
    setWas(own);
    setOpened(false);
  }
  if (own)
    return (
      <div className="max-h-[72vh] overflow-y-auto rounded-[16px] shadow-lg">
        {/* The button it speaks of is on the page below, so it takes no more room than its words need. */}
        <JobCard job={job} folded={needsUser(job)} />
      </div>
    );
  const says = holding ? "You are working on this page, so I wait." : note || job.now?.say;
  const count = `${Math.min(job.at + 1, job.steps.length)} / ${job.steps.length}`;
  return (
    <div className="flex flex-col items-end gap-2">
      {opened ? (
        <div className="max-h-[62vh] w-full overflow-y-auto rounded-[16px]">
          <JobCard job={job} />
        </div>
      ) : null}
      <button
        type="button"
        data-testid="engineer-job-small"
        aria-expanded={opened}
        aria-label={`The engineer is at work, step ${count}. ${opened ? "Show less" : "Show the steps"}`}
        onClick={() => setOpened(!opened)}
        className="fg-job-small"
      >
        <i aria-hidden />
        <span>{says || job.steps[job.at]?.label}</span>
        <span className="fg-mono text-stage-ink-2">{count}</span>
        {opened ? <ChevronDown className="size-4" /> : <ChevronUp className="size-4" />}
      </button>
    </div>
  );
}

/**
 * A job of the engineer. At the top is the one thing that counts now: what it understood, what it is doing, or what it needs
 * from the user, with the buttons for it. Below are the steps, for whoever wants to see them.
 */
export function JobCard({ job, folded = false }: { job: Job; folded?: boolean }) {
  const note = useJobStore((state) => state.note);
  const holding = useJobStore((state) => state.holding);
  const showMe = useShowMe();
  // One press is one answer, however quickly somebody presses twice.
  const [pressed, setPressed] = useState("");
  // On a phone the card lies over the page that is being worked on, so there it stays small until somebody wants to see more.
  const [wide] = useState(() => window.matchMedia?.("(min-width: 700px)").matches ?? true);
  const [unfolded, setUnfolded] = useState<boolean | null>(null);
  const press = (word: string) => {
    if (pressed) return;
    setPressed(word);
    void sayToJob(word).finally(() => setPressed(""));
  };
  const type = (said: string) => {
    if (pressed) return;
    setPressed(TYPED);
    void sayToJob("", said).finally(() => setPressed(""));
  };
  const { now, understood } = job;
  const running = job.status === "running";
  const proposed = job.status === "proposed";
  const asks = running && now?.kind === "ask";
  const theirs = asks || (running && now?.kind === "user");
  const ended = over(job);
  const way = understood?.way;
  const ends = ended ? `${STATES[job.status]} ${job.status === "done" ? "" : job.said}`.trim() : "";
  const doing = job.elsewhere
    ? "Another tab is doing this. You can watch it here."
    : holding
      ? "You are working on this page, so I wait a moment."
      : note || (running ? (now?.say ?? "") : STATES[job.status]);
  const done = job.steps.filter((step) => step.state !== "todo" && step.state !== "doing").length;
  return (
    <section
      aria-label={`Job: ${job.goal}`}
      data-testid="engineer-job"
      data-engineer
      data-mood={theirs || proposed ? "yours" : running ? "works" : job.status}
      className="fg-job"
    >
      <header className="fg-job-head">
        <div className="flex items-start justify-between gap-4">
          <h3>{job.goal}</h3>
          {ended || proposed ? null : (
            <p className="fg-mono shrink-0 pt-0.5 text-stage-ink-2">
              <span className="sr-only">Step </span>
              {Math.min(job.at + 1, job.steps.length)} / {job.steps.length}
            </p>
          )}
        </div>
        {proposed ? null : (
          <div aria-hidden className="fg-job-line">
            {job.steps.map((step, index) => (
              <i key={step.id} data-state={index === job.at && running ? "doing" : step.state} />
            ))}
          </div>
        )}
        <div role="status" className="fg-job-now">
          {ended ? <Said text={ends} /> : <Said text={doing} />}
        </div>

        {asks && !job.elsewhere ? (
          <Answers
            key={now.say}
            choices={now.choices}
            many={now.many}
            pressed={pressed}
            onPress={press}
            onType={type}
          />
        ) : null}
      </header>

      <div className="fg-job-body">
        {running && now?.pair && !job.elsewhere ? (
          <ConnectCommand
            projectId={now.pair.project_id}
            folder={now.pair.folder}
            installed={now.pair.installed}
            version={now.pair.version}
          />
        ) : null}

        {understood && proposed ? (
          <>
            <Understood what={understood} />
            <div role="radiogroup" aria-label="How I go about it" className="fg-job-ways">
              {WAYS.map((one) => (
                <button
                  key={one.word}
                  type="button"
                  role="radio"
                  aria-checked={way === one.word}
                  disabled={pressed !== ""}
                  onClick={() => (way === one.word ? undefined : press(one.word))}
                >
                  <span>{one.label}</span>
                  <span>{one.detail}</span>
                </button>
              ))}
            </div>
          </>
        ) : null}

        <details
          className="fg-job-steps"
          open={unfolded ?? (wide && !folded && !(proposed && understood))}
          onToggle={(event) => setUnfolded(event.currentTarget.open)}
        >
          <summary>
            {proposed
              ? `The ${job.steps.length} steps`
              : done === 0
                ? "Steps"
                : `Steps, ${done} of ${job.steps.length} done`}
          </summary>
          <ol>
            {job.steps.map((step, index) => (
              <Step key={step.id} step={step} index={index} active={index === job.at && running} />
            ))}
          </ol>
        </details>

        {ended ? null : (
          <div className="flex flex-wrap items-center gap-2">
            {proposed ? (
              <Button disabled={pressed !== ""} onClick={() => press("start")}>
                <Play /> Start
              </Button>
            ) : null}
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
            {running && !asks ? (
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
            {asks && now.choices.some((choice) => choice.word === "stop") ? null : (
              <Button
                size={proposed ? "default" : "sm"}
                variant="ghost"
                disabled={pressed !== ""}
                onClick={() => press("stop")}
              >
                {proposed ? (
                  "No"
                ) : (
                  <>
                    <Square /> Stop
                  </>
                )}
              </Button>
            )}
            {proposed && understood ? (
              <p className="basis-full text-[13px] text-ink-2">
                Something is not right? Say it in your own words, and I put it right.
              </p>
            ) : null}
          </div>
        )}
        {ended ? null : (
          <div className="flex items-center justify-between gap-3 border-t border-rule pt-3 text-[13px] text-ink-2">
            <span>Show me each step on its page</span>
            <Switch
              checked={showMe.on}
              onChange={showMe.set}
              label="Show me each step on its page"
            />
          </div>
        )}
      </div>
    </section>
  );
}

/** One button for each answer, or a list to tick when several can be true. */
function Answers({
  choices,
  many = false,
  pressed,
  onPress,
  onType,
}: {
  choices: Now["choices"];
  many?: boolean;
  pressed: string;
  onPress: (word: string) => void;
  onType: (said: string) => void;
}) {
  const places = many ? choices.filter((one) => one.word !== "decide" && one.word !== "stop") : [];
  const rest = many ? choices.filter((one) => !places.includes(one)) : choices;
  // The first one is what the engineer would take.
  const [chosen, setChosen] = useState<string[]>(places.slice(0, 1).map((one) => one.word));
  const turn = (word: string) =>
    setChosen((now) => (now.includes(word) ? now.filter((one) => one !== word) : [...now, word]));
  return (
    <div className="fg-job-answers">
      {places.map((one) => (
        <label key={one.word}>
          <input
            type="checkbox"
            checked={chosen.includes(one.word)}
            onChange={() => turn(one.word)}
          />
          {one.label}
        </label>
      ))}
      {many ? (
        <button
          type="button"
          data-first
          disabled={pressed !== "" || chosen.length === 0}
          onClick={() => onPress(chosen.join("+"))}
        >
          Go on with {chosen.length === 1 ? "this one" : `these ${chosen.length}`}
        </button>
      ) : null}
      {rest.map((choice, index) => (
        <button
          key={choice.word}
          type="button"
          data-first={(!many && index === 0) || undefined}
          aria-busy={pressed === choice.word || undefined}
          disabled={pressed !== ""}
          onClick={() => onPress(choice.word)}
        >
          {choice.label}
        </button>
      ))}
      <OwnWords busy={pressed === TYPED} disabled={pressed !== ""} onSay={onType} />
    </div>
  );
}

function Step({ step, index, active }: { step: JobStep; index: number; active: boolean }) {
  return (
    <li data-testid={`job-step-${index}`} className="flex items-start gap-2.5">
      <Mark step={step} active={active} />
      <div className="min-w-0 flex-1">
        <p
          className={cn(
            "break-words",
            active && "font-medium",
            (step.state === "changed" || (step.state === "todo" && !active)) && "text-ink-2",
          )}
        >
          {step.label}
          {step.care === "alone" && step.state === "todo" ? (
            <span className="ml-1.5 whitespace-nowrap rounded bg-sunk px-1.5 text-[13px] text-ink">
              I ask you first
            </span>
          ) : null}
        </p>
        {step.because && (step.state === "todo" || active) ? (
          <p className="text-[13px] text-ink-2">{step.because}</p>
        ) : null}
        {step.say && !active && step.state !== "todo" ? (
          <div className="break-words text-ink-2 [&_p]:text-[13px]">
            <Said text={step.say} />
          </div>
        ) : null}
        {step.solved.length > 0 && step.state === "done" ? (
          <p className="text-[13px] text-ink-2">
            {step.solved.length === 1 ? "One error" : `${step.solved.length} errors`} on the way,
            solved.
          </p>
        ) : null}
        {step.link && step.state === "done" ? (
          <Link
            href={step.link.path}
            className="text-[13px] font-medium underline underline-offset-4"
          >
            {step.link.label}
          </Link>
        ) : null}
      </div>
    </li>
  );
}
