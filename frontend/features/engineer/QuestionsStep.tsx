// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { Star } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { EngineerSays, Problem, Section, Seen } from "./parts";
import {
  applicableQuestions,
  isAnswered,
  type Answer,
  type Plan,
  type Question,
  type Understanding,
} from "./types";

/** The reason the server gives when a recommendation comes from the user's own words. */
const WHAT_YOU_SAID = "That is what you said.";

const SEVERITY = {
  blocker: { label: "Blocks the deployment", variant: "destructive" },
  warning: { label: "Will cause trouble", variant: "warning" },
  note: { label: "Good to know", variant: "outline" },
} as const;

export function describeAnswer(question: Question, answer: Answer | undefined): string {
  if (!answer) return "";
  const labels = question.options.filter((o) => answer.choice.includes(o.id)).map((o) => o.label);
  return [...labels, answer.text.trim()].filter(Boolean).join(", ");
}

/** What the user said before the questions came, as their answer. They see it chosen and can still change it. */
function alreadySaid(questions: Question[]): Record<string, Answer> {
  return Object.fromEntries(
    questions
      .filter((question) => question.because === WHAT_YOU_SAID)
      .map((question) => [question.id, { choice: question.recommended, text: "", by: "user" }]),
  );
}

/** What the engineer understood, what worries it, and what it wants to know. The answers are the user's to give. */
export function QuestionsStep({
  plan,
  open,
  saving,
  problem,
  onAnswer,
  onReopen,
}: {
  plan: Plan;
  open: boolean;
  saving: boolean;
  problem: string | null;
  onAnswer: (answers: Record<string, Answer>, decideForMe: boolean) => void;
  onReopen: () => void;
}) {
  const [answers, setAnswers] = useState<Record<string, Answer>>(() => ({
    ...alreadySaid(plan.questions),
    ...plan.answers,
  }));
  const questions = applicableQuestions(plan.questions, answers);
  // What only the user knows may stay empty: "there is none" is an answer too.
  const missing = questions.filter((q) => q.kind !== "text" && !isAnswered(answers[q.id]));
  const answered = applicableQuestions(plan.questions, plan.answers).filter((q) =>
    isAnswered(plan.answers[q.id]),
  );

  const change = (question: Question, next: Partial<Answer>) =>
    setAnswers((current) => ({
      ...current,
      [question.id]: { ...(current[question.id] ?? { choice: [], text: "" }), ...next, by: "user" },
    }));

  return (
    <Section
      number={2}
      title="What do you want?"
      state={open ? "open" : "done"}
      onChange={onReopen}
      summary={
        <ul className="space-y-0.5">
          {answered.map((q) => (
            <li key={q.id}>
              <span className="text-foreground">{describeAnswer(q, plan.answers[q.id])}</span>
              {plan.answers[q.id]?.by === "engineer" ? " (left to the engineer)" : ""}
            </li>
          ))}
        </ul>
      }
    >
      {plan.understanding ? <Understood understanding={plan.understanding} /> : null}

      {plan.settled.length > 0 ? (
        <details className="rounded-lg border border-border/70 bg-muted/20">
          <summary className="cursor-pointer px-4 py-3 text-sm font-medium">
            {plan.settled.length} {plan.settled.length === 1 ? "thing" : "things"} your project
            already answers, so I will not ask
          </summary>
          <ul className="space-y-3 px-4 pb-4 text-sm">
            {plan.settled.map((item) => (
              <li key={`${item.topic}-${item.decision}`} className="space-y-1">
                <p>{item.decision}</p>
                {item.because ? <p className="text-muted-foreground">{item.because}</p> : null}
                <Seen evidence={item.evidence} />
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      <ol className="space-y-6">
        {questions.map((question, index) => (
          <li key={question.id}>
            <QuestionCard
              number={index + 1}
              question={question}
              answer={answers[question.id]}
              onChange={(next) => change(question, next)}
            />
          </li>
        ))}
      </ol>

      {problem ? <Problem text={problem} /> : null}
      <div className="flex flex-wrap items-center gap-3 border-t border-border pt-5">
        <Button
          data-testid="answers-done"
          disabled={saving || missing.length > 0}
          onClick={() => onAnswer(answers, false)}
        >
          Continue with these answers
        </Button>
        <Button
          variant="outline"
          data-testid="decide-for-me"
          disabled={saving}
          onClick={() => onAnswer(answers, true)}
        >
          {missing.length === questions.length
            ? "Use every recommendation"
            : "Use the recommendations for the rest"}
        </Button>
        {missing.length > 0 ? (
          <p className="text-sm text-muted-foreground" role="status">
            {missing.length} {missing.length === 1 ? "question" : "questions"} left
          </p>
        ) : null}
      </div>
    </Section>
  );
}

function Understood({ understanding }: { understanding: Understanding }) {
  return (
    <div className="space-y-5">
      <EngineerSays>
        <p>{understanding.summary}</p>
        {understanding.services.length > 0 ? (
          <ul className="flex flex-wrap gap-2 pt-1">
            {understanding.services.map((service) => (
              <li
                key={`${service.path}-${service.name}`}
                className="rounded-md border border-border px-2.5 py-1 text-xs"
                title={service.runs_with || undefined}
              >
                <span className="font-medium">{service.name}</span>{" "}
                <span className="text-muted-foreground">
                  {[service.kind.replaceAll("_", " "), service.port ? `port ${service.port}` : ""]
                    .filter((part) => part && part !== service.name.toLowerCase())
                    .join(", ")}
                </span>
              </li>
            ))}
          </ul>
        ) : null}
      </EngineerSays>
      {understanding.concerns.length > 0 ? (
        <div className="space-y-2">
          <h3 className="text-sm font-semibold">What I noticed in the code</h3>
          <ul className="divide-y divide-border rounded-lg border border-border">
            {understanding.concerns.map((concern) => (
              <li key={concern.title} className="space-y-1.5 p-4 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{concern.title}</span>
                  <Badge variant={SEVERITY[concern.severity].variant}>
                    {SEVERITY[concern.severity].label}
                  </Badge>
                </div>
                <p className="text-muted-foreground">{concern.detail}</p>
                <Seen evidence={concern.evidence} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function QuestionCard({
  number,
  question,
  answer,
  onChange,
}: {
  number: number;
  question: Question;
  answer: Answer | undefined;
  onChange: (next: Partial<Answer>) => void;
}) {
  const choice = answer?.choice ?? [];
  const text = answer?.text ?? "";
  const [own, setOwn] = useState(question.kind === "text" || text !== "");
  const [asked, setAsked] = useState(false);
  const pick = (id: string) => {
    if (question.kind === "one") {
      onChange({ choice: choice.includes(id) ? [] : [id] });
    } else {
      onChange({ choice: choice.includes(id) ? choice.filter((c) => c !== id) : [...choice, id] });
    }
  };
  return (
    <fieldset className="space-y-3" data-testid={`question-${question.id}`}>
      <legend className="text-sm font-semibold">
        {number}. {question.ask}
      </legend>
      <p className="text-sm text-muted-foreground">
        {question.why}
        {question.kind === "many" ? " You can choose several." : ""}
      </p>
      <Seen evidence={question.evidence} />
      {question.kind !== "text" ? (
        <div className="grid gap-2 md:grid-cols-2">
          {question.options.map((option) => {
            const on = choice.includes(option.id);
            const recommended = question.recommended.includes(option.id);
            return (
              <label
                key={option.id}
                data-testid={`option-${question.id}-${option.id}`}
                className={cn(
                  "flex cursor-pointer gap-3 rounded-lg border p-3 text-sm transition-colors",
                  "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
                  on ? "border-primary bg-primary/5" : "border-border hover:bg-muted/40",
                )}
              >
                <input
                  type={question.kind === "one" ? "radio" : "checkbox"}
                  name={question.id}
                  checked={on}
                  onChange={() => pick(option.id)}
                  className="mt-1 size-4 shrink-0 accent-current"
                />
                <span className="min-w-0 space-y-1">
                  <span className="flex flex-wrap items-center gap-2 font-medium">
                    {option.label}
                    {recommended ? (
                      <span className="inline-flex items-center gap-1 text-xs font-medium text-sky-700 dark:text-sky-400">
                        <Star className="size-3" /> I recommend this
                      </span>
                    ) : null}
                  </span>
                  {option.detail ? (
                    <span className="block text-muted-foreground">{option.detail}</span>
                  ) : null}
                </span>
              </label>
            );
          })}
        </div>
      ) : null}
      {question.because ? (
        <p className="text-xs text-muted-foreground">
          Why I recommend it: {question.because}
          {question.kind === "text" && question.recommended[0]
            ? ` My suggestion: ${question.recommended[0]}`
            : ""}
        </p>
      ) : null}
      {own ? (
        <Textarea
          aria-label={`Your own words for: ${question.ask}`}
          rows={2}
          maxLength={2000}
          value={text}
          // Only when the user just asked for it: whoever clicks "in my own words" wants to type.
          autoFocus={asked}
          placeholder={
            question.kind === "text"
              ? "Leave it empty if there is none"
              : "In your own words, if none of these fits"
          }
          onChange={(event) => onChange({ text: event.target.value })}
        />
      ) : (
        <button
          type="button"
          onClick={() => {
            setAsked(true);
            setOwn(true);
          }}
          className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
        >
          Say it in my own words
        </button>
      )}
    </fieldset>
  );
}
