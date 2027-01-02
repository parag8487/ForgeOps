// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AutomaticStep, ManualStep, type ProjectBrief } from "./DeliverStep";
import { FilesStep, type FileDecision } from "./FilesStep";
import { Obstacles } from "./Obstacles";
import { Problem, Section, Thinking } from "./parts";
import { PromptStep } from "./PromptStep";
import { QuestionsStep } from "./QuestionsStep";
import { Remembered } from "./Remembered";
import { ScoreStep } from "./ScoreStep";
import { reached, type Answer, type Plan, type PlanMode } from "./types";
import { problemText, useEngineerStream } from "./useEngineerStream";
import { useWriting, WriteStep } from "./WriteStep";

type StepName = "score" | "questions" | "files" | "prompt" | "write" | "deliver";

/** Two ways to carry out the same plan. */
export const MODES: { id: PlanMode; title: string; detail: string }[] = [
  { id: "manual", title: "Step by step", detail: "You see every file and start every step." },
  { id: "automatic", title: "Automatic", detail: "You decide, then it runs to the end by itself." },
];

/** The step a plan is at. The user may go back to an earlier one, never past what has been decided. */
function currentStep(plan: Plan | null, mode: PlanMode, inPlace: boolean): StepName {
  if (!reached(plan, "consulted")) return "score";
  if (!reached(plan, "answered")) return "questions";
  if (!reached(plan, "chosen")) return "files";
  if (!plan?.files.some((f) => f.include)) return "deliver";
  if (!reached(plan, "briefed")) return "prompt";
  if (mode === "automatic") return "deliver";
  return inPlace ? "deliver" : "write";
}

const ORDER: StepName[] = ["score", "questions", "files", "prompt", "write", "deliver"];

/** One flow for both ways of working: score, questions, files, prompt. Only who presses the buttons afterwards differs. */
export function PlanFlow({
  project,
  startMode,
  startWish,
}: {
  project: ProjectBrief;
  /** The way somebody asked for by the link they came with. Otherwise the plan knows. */
  startMode?: PlanMode;
  /** What a new plan is to be about, for somebody who comes from an idea of the engineer's. */
  startWish?: string;
}) {
  const queryClient = useQueryClient();
  const key = queryKeys.plans.list(project.id);
  const [picked, setPicked] = useState<PlanMode | null>(startMode ?? null);
  // The engineer opens this page in the way it goes. When the page is open already, the address alone changes.
  const [asked, setAsked] = useState(startMode);
  if (asked !== startMode) {
    setAsked(startMode);
    if (startMode) setPicked(startMode);
  }
  const [fresh, setFresh] = useState(Boolean(startWish));
  const plans = useQuery({
    queryKey: key,
    queryFn: () => api.get<{ plans: Plan[] }>(`/projects/${project.id}/plans?limit=1`),
    refetchInterval: (query) => (query.state.data?.plans[0]?.working ? 3000 : false),
  });
  const plan = fresh ? null : (plans.data?.plans[0] ?? null);
  const mode = picked ?? plans.data?.plans[0]?.mode ?? "manual";
  const setPlan = (next: Plan) => {
    setFresh(false);
    queryClient.setQueryData(key, { plans: [next] });
  };

  if (plans.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Looking for a plan…
      </p>
    );
  }
  if (plans.error) return <Problem text={problemText(plans.error)} />;
  return (
    <div className="space-y-6">
      <div
        role="radiogroup"
        aria-label="How it is carried out"
        data-side={mode === "automatic" ? "right" : "left"}
        className="fg-choice max-w-xl"
      >
        {MODES.map((one) => (
          <button
            key={one.id}
            type="button"
            role="radio"
            aria-checked={mode === one.id}
            data-testid={`mode-${one.id}`}
            onClick={() => setPicked(one.id)}
            className="text-center focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <span className="block text-sm font-medium">{one.title}</span>
            <span className="mt-0.5 block text-xs text-ink-2">{one.detail}</span>
          </button>
        ))}
      </div>
      <Steps
        // A new plan, or a step taken elsewhere, starts the forms from what is stored.
        key={plan?.id ?? "none"}
        project={project}
        plan={plan}
        mode={mode}
        setPlan={setPlan}
        onNew={() => setFresh(true)}
        startWish={startWish}
      />
      {fresh && plans.data?.plans[0] ? (
        <button
          type="button"
          className="text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground"
          onClick={() => setFresh(false)}
        >
          Go back to the plan I have
        </button>
      ) : null}
      <Remembered projectId={project.id} />
    </div>
  );
}

function Steps({
  project,
  plan,
  mode,
  setPlan,
  onNew,
  startWish,
}: {
  project: ProjectBrief;
  plan: Plan | null;
  mode: PlanMode;
  setPlan: (plan: Plan) => void;
  onNew: () => void;
  startWish?: string;
}) {
  const stream = useEngineerStream();
  const [asking, setAsking] = useState<StepName | null>(null);
  const [back, setBack] = useState<StepName | null>(null);

  const think = async (planId: string, step: "consult" | "files" | "prompt", shown: StepName) => {
    setAsking(shown);
    setBack(null);
    const done = await stream.run(`/plans/${planId}/${step}`);
    if (done?.plan) setPlan(done.plan as Plan);
    setAsking(null);
    return done !== null;
  };
  const start = useMutation({
    mutationFn: (body: { wish: string; endpoint_id: string | null }) =>
      api.post<Plan>(`/projects/${project.id}/plans`, { ...body, mode }),
  });
  const answer = useMutation({
    mutationFn: (body: { answers: Record<string, Answer>; decide_for_me: boolean }) =>
      api.put<Plan>(`/plans/${plan?.id}/answers`, body, { timeoutMs: 60_000 }),
  });
  const decide = useMutation({
    mutationFn: (body: FileDecision) => api.put<Plan>(`/plans/${plan?.id}/files`, body),
  });
  const save = useMutation({
    mutationFn: (text: string) => api.put<Plan>(`/plans/${plan?.id}/prompt`, { text }),
  });

  const begin = async (wish: string, endpointId: string | null) => {
    const made = await start.mutateAsync({ wish, endpoint_id: endpointId }).catch(() => null);
    if (!made) return;
    // The plan is shown once the engineer has something to say about it; until then this step keeps its place.
    setAsking("score");
    const done = await stream.run(`/plans/${made.id}/consult`);
    setAsking(null);
    // The new plan gets a form of its own, so what went wrong goes there with it.
    setPlan(
      done?.plan ? (done.plan as Plan) : { ...made, problem: made.problem ?? stream.lastFailure() },
    );
  };

  if (!plan || plan.stage === "created") {
    return (
      <>
        {plan?.working && !stream.running ? <StillWorking on={plan.working} /> : null}
        <ScoreStep
          projectId={project.id}
          plan={null}
          saidBefore={plan?.wish ?? startWish}
          open
          stream={failed(stream, start.error ? problemText(start.error) : (plan?.problem ?? null))}
          onStart={(wish, endpointId) => void begin(wish, endpointId)}
          onReopen={() => undefined}
        />
        <Later from={2} mode={mode} />
      </>
    );
  }
  return (
    <Planned
      {...{ project, plan, mode, stream, asking, back, setBack, setPlan, onNew }}
      think={think}
      busy={answer.isPending || decide.isPending || save.isPending}
      problems={{
        questions: answer.error ? problemText(answer.error) : null,
        files: decide.error ? problemText(decide.error) : null,
        prompt: save.error ? problemText(save.error) : null,
      }}
      onStart={(wish, endpointId) => void begin(wish, endpointId)}
      onAnswer={async (answers, decideForMe) => {
        const next = await answer
          .mutateAsync({ answers, decide_for_me: decideForMe })
          .catch(() => null);
        if (!next) return;
        setPlan(next);
        await think(next.id, "files", "files");
      }}
      onDecide={async (decision) => {
        const next = await decide.mutateAsync(decision).catch(() => null);
        if (!next) return;
        setBack(null);
        setPlan(next);
      }}
      onSave={async (text) => {
        const next = await save.mutateAsync(text).catch(() => null);
        if (!next) return;
        setBack(null);
        setPlan(next);
      }}
    />
  );
}

/** The stream with a reason from before it, unless it has one of its own or is trying again. */
function failed(stream: ReturnType<typeof useEngineerStream>, reason: string | null) {
  return reason && !stream.running && !stream.error ? { ...stream, error: reason } : stream;
}

const AT_WORK: Record<string, string> = {
  consulting: "reading your project",
  choosing_files: "working out the files",
  writing_prompt: "writing the prompt",
  writing_files: "writing the files",
  diagnosing: "looking for the cause of a failure",
  improving: "thinking about what could be better",
};

function StillWorking({ on }: { on: string }) {
  return (
    <p role="status" className="border-l-2 border-ink pl-4 text-sm">
      The engineer is still {AT_WORK[on] ?? "at work"}. This page picks it up by itself.
    </p>
  );
}

function Planned({
  project,
  plan,
  mode,
  stream,
  asking,
  back,
  setBack,
  setPlan,
  onNew,
  think,
  busy,
  problems,
  onStart,
  onAnswer,
  onDecide,
  onSave,
}: {
  project: ProjectBrief;
  plan: Plan;
  mode: PlanMode;
  stream: ReturnType<typeof useEngineerStream>;
  asking: StepName | null;
  back: StepName | null;
  setBack: (step: StepName | null) => void;
  setPlan: (plan: Plan) => void;
  onNew: () => void;
  think: (
    planId: string,
    step: "consult" | "files" | "prompt",
    shown: StepName,
  ) => Promise<boolean>;
  busy: boolean;
  problems: { questions: string | null; files: string | null; prompt: string | null };
  onStart: (wish: string, endpointId: string | null) => void;
  onAnswer: (answers: Record<string, Answer>, decideForMe: boolean) => void;
  onDecide: (decision: FileDecision) => void;
  onSave: (text: string) => void;
}) {
  const [confirmed, setConfirmed] = useState(plan.stage === "generated");
  // Files that were just written stay open until the user has looked at them.
  const [seen, setSeen] = useState(plan.stage === "generated");
  const writing = useWriting(plan, () => undefined);
  const wroteNothing = !plan.files.some((f) => f.include);
  // A correction is read and put in place beside the failure it corrects, so it does not lead back to the files.
  const correcting =
    plan.generation_run_id !== null && plan.history.at(-1)?.corrected_by === plan.generation_run_id;
  let at = asking ?? back ?? currentStep(plan, mode, correcting || (writing.inPlace && seen));
  // A prompt that was just written is shown to be read before anything is made of it.
  if (
    at !== "prompt" &&
    back === null &&
    asking === null &&
    plan.stage === "briefed" &&
    !confirmed
  ) {
    at = "prompt";
  }
  const index = ORDER.indexOf(at);
  const past = (step: StepName) => ORDER.indexOf(step) < index;
  // The answers exist and the files do not: the engineer was interrupted, or could not do it.
  const interrupted = plan.stage === "answered" && !stream.running && asking === null;
  return (
    <div className="space-y-4">
      {/* Said right after the answers, before anything is written for a place that cannot be used. */}
      {reached(plan, "answered") && at !== "deliver" ? <Obstacles planId={plan.id} early /> : null}
      {plan.stale && !stream.running ? (
        <p className="border-l-2 border-rule-2 pl-4 text-sm">
          Your project changed after this plan was made. It may still be right, and you can{" "}
          <button
            type="button"
            className="font-medium underline underline-offset-4"
            onClick={onNew}
          >
            plan it again
          </button>
          .
        </p>
      ) : null}
      {plan.working && !stream.running && !writing.stream.running ? (
        <StillWorking on={plan.working} />
      ) : null}

      <ScoreStep
        projectId={project.id}
        plan={plan}
        open={false}
        stream={stream}
        onStart={onStart}
        onReopen={onNew}
      />

      {past("questions") || at === "questions" ? (
        <QuestionsStep
          // The forms start from what is stored, and start again when that changes.
          key={JSON.stringify(plan.answers)}
          plan={plan}
          open={at === "questions"}
          saving={busy || stream.running}
          problem={problems.questions}
          onAnswer={onAnswer}
          onReopen={() => setBack("questions")}
        />
      ) : null}

      {at === "files" && (asking === "files" || interrupted) ? (
        <Section number={3} title="Which files, and what goes into them?" state="open">
          <Thinking stream={stream} idle="Working out which files this needs" />
          {interrupted ? (
            <>
              {plan.problem && !stream.error ? <Problem text={plan.problem} /> : null}
              <button
                type="button"
                className="text-sm font-medium underline underline-offset-4"
                onClick={() => void think(plan.id, "files", "files")}
              >
                Work out the files
              </button>
            </>
          ) : null}
        </Section>
      ) : past("files") || at === "files" ? (
        <FilesStep
          key={JSON.stringify(plan.files)}
          plan={plan}
          open={at === "files"}
          saving={busy || stream.running}
          problem={problems.files}
          onDecide={onDecide}
          onReopen={() => setBack("files")}
        />
      ) : null}

      {wroteNothing && index >= ORDER.indexOf("prompt") ? null : past("prompt") ||
        at === "prompt" ? (
        <PromptStep
          key={plan.brief ?? ""}
          plan={plan}
          open={at === "prompt"}
          stream={stream}
          saving={busy}
          problem={problems.prompt}
          onGenerate={() => {
            setConfirmed(false);
            setSeen(false);
            writing.reset();
            void think(plan.id, "prompt", "prompt");
          }}
          onSave={(text) => {
            setConfirmed(true);
            if (text !== plan.brief) onSave(text);
            else setBack(null);
          }}
          onReopen={() => setBack("prompt")}
        />
      ) : null}

      {mode === "manual" && !wroteNothing && index >= ORDER.indexOf("write") ? (
        <WriteStep
          plan={plan}
          open={at === "write"}
          writing={writing}
          onReopen={() => setBack("write")}
          onDone={() => {
            setSeen(true);
            setBack(null);
          }}
        />
      ) : null}

      {at === "deliver" ? (
        mode === "automatic" ? (
          <AutomaticStep project={project} plan={plan} open onPlan={setPlan} />
        ) : (
          <ManualStep project={project} plan={plan} open onPlan={setPlan} />
        )
      ) : (
        <Later from={index + 2} mode={mode} />
      )}
    </div>
  );
}

/** What comes next, so nobody has to guess how long this takes. */
function Later({ from, mode }: { from: number; mode: PlanMode }) {
  const names =
    mode === "manual"
      ? [
          "",
          "",
          "What do you want?",
          "Which files, and what goes into them?",
          "The prompt",
          "The files",
          "Deliver it",
        ]
      : [
          "",
          "",
          "What do you want?",
          "Which files, and what goes into them?",
          "The prompt",
          "Deploy it",
        ];
  return (
    <>
      {names.map((name, number) =>
        number >= Math.max(from, 2) ? (
          <Section key={name} number={number} title={name} state="waiting" />
        ) : null,
      )}
    </>
  );
}
