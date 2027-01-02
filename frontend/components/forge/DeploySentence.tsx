// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useRef, useState } from "react";
import { DeployLine, type LineNodeState } from "./DeployLine";
import {
  PIPELINE_STEPS,
  PLACE_IDS,
  PLACE_NODES,
  SUPPORTED_PLACES,
  destinationOf,
  joinList,
  rewriteSentence,
  suggestSuffix,
  understandSentence,
  type SentenceProject,
} from "./sentence";
import { Button } from "@/components/ui/button";

/** Every place can be pressed, and the area to press is 44 pixels high. Closer together one would be hit for another. */
const LINE_HEIGHT = (PLACE_NODES.length - 1) * 52 + 84;

/**
 * Natural-sentence deployment composer backed only by real projects and real ForgeOps places.
 * With a matched or selected project, opens PlanFlow with the wish pre-filled.
 * Without a known project, hands the exact sentence to the engineer panel as a job request.
 */
export function DeploySentence({
  projects,
  selectedProjectId,
  mode,
  onSelectProject,
  onModeChange,
  onSubmit,
  onAskEngineer,
}: {
  projects: readonly SentenceProject[];
  selectedProjectId: string;
  mode: "manual" | "automatic";
  onSelectProject: (id: string) => void;
  onModeChange: (mode: "manual" | "automatic") => void;
  onSubmit: (projectId: string, wish: string, mode: "manual" | "automatic") => void;
  onAskEngineer?: (wish: string) => void;
}) {
  const [text, setText] = useState("");
  const [caretAtEnd, setCaretAtEnd] = useState(true);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);

  const understood = useMemo(() => understandSentence(text, projects), [text, projects]);
  const goes = useMemo(
    () => destinationOf(text, understood, projects.find((p) => p.id === selectedProjectId) ?? null),
    [text, understood, projects, selectedProjectId],
  );
  const effectiveProject = goes.project;
  const toEngineer = goes.engineer && Boolean(onAskEngineer);
  const suffix = caretAtEnd ? suggestSuffix(text, projects, understood.project) : "";

  const lineStates = useMemo(() => {
    const out: Record<string, LineNodeState> = {};
    for (const step of PIPELINE_STEPS) out[step.id] = { st: "wait", p: 0 };
    for (const place of SUPPORTED_PLACES) {
      const included = understood.places.includes(place.id);
      out[place.id] = included ? { st: "wait", p: 0 } : { st: "off", p: 0, sub: "add" };
    }
    return out;
  }, [understood.places]);

  const highlighted = useMemo(() => {
    const nodes: React.ReactNode[] = [];
    let cursor = 0;
    understood.marks.forEach(([start, end], index) => {
      if (start < cursor) return;
      if (start > cursor) nodes.push(text.slice(cursor, start));
      nodes.push(<mark key={`${start}-${end}-${index}`}>{text.slice(start, end)}</mark>);
      cursor = end;
    });
    if (cursor < text.length) nodes.push(text.slice(cursor));
    return nodes;
  }, [text, understood.marks]);

  const togglePlace = (id: string) => {
    const next = understood.places.includes(id)
      ? understood.places.filter((p) => p !== id)
      : [...understood.places, id];
    if (goes.engineer) {
      // Somebody wrote more than a plain deployment. A place is added to it, and none of it is written anew.
      if (understood.places.includes(id)) return;
      const name = SUPPORTED_PLACES.find((p) => p.id === id)?.name ?? id;
      setText(
        `${text.trimEnd()}, and ${id === "github" ? "push it to GitHub" : `deploy it to ${name}`}`,
      );
      setCaretAtEnd(true);
      return;
    }
    const nextText = rewriteSentence(effectiveProject, next);
    setText(nextText);
    if (effectiveProject && !understood.project) onSelectProject(effectiveProject.id);
    setCaretAtEnd(true);
  };

  const trimmed = text.trim();
  const canStart = trimmed.length > 0 && (Boolean(effectiveProject) || toEngineer);
  const hint = suffix
    ? "Tab finishes the word"
    : !trimmed
      ? "One sentence is enough."
      : toEngineer
        ? "The engineer gets this sentence exactly as it is."
        : !effectiveProject
          ? "Name one of your projects, or pick one below."
          : understood.places.length === 0
            ? "Add a place in your sentence, or click an end of the line."
            : "I read your project and ask before anything is written.";

  const summary =
    effectiveProject && understood.places.length > 0
      ? `${effectiveProject.name} goes to ${joinList(understood.places.map((id) => SUPPORTED_PLACES.find((p) => p.id === id)?.name ?? id))}.`
      : effectiveProject
        ? `${effectiveProject.name} is selected. Pick where it should go.`
        : toEngineer
          ? "The engineer takes this on, step by step."
          : "I draw the way here as you write.";

  // Sentences that would work as they are, with the projects somebody really has.
  const tries = [
    projects[0] ? `Deploy ${projects[0].name} to Docker` : null,
    (projects[1] ?? projects[0])
      ? `Deploy ${(projects[1] ?? projects[0]).name} to Vercel, and push it to a private repo`
      : null,
    projects[2] ? `Deploy ${projects[2].name} to AWS` : null,
  ].filter((one) => one !== null);

  const submit = () => {
    if (!trimmed) return;
    if (toEngineer) onAskEngineer?.(trimmed);
    else if (effectiveProject) onSubmit(effectiveProject.id, trimmed, mode);
  };

  return (
    <div className="space-y-8">
      <form
        className="fg-composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="fg-write">
          <div className="fg-under" aria-hidden="true">
            {highlighted}
            {suffix ? <span className="fg-next">{suffix}</span> : null}
            {"\u200b"}
          </div>
          <textarea
            ref={areaRef}
            data-testid="deploy-sentence-input"
            aria-label="Tell the engineer what to deploy"
            placeholder={
              projects.length > 0
                ? `Deploy ${projects[0].name} to Docker and GitHub`
                : "Describe what to deploy and where"
            }
            spellCheck={false}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCaretAtEnd(e.target.selectionStart === e.target.value.length);
            }}
            onSelect={(e) => {
              const target = e.currentTarget;
              setCaretAtEnd(target.selectionStart === target.value.length);
            }}
            onKeyDown={(e) => {
              if (e.key === "Tab" && !e.shiftKey && suffix) {
                e.preventDefault();
                setText((curr) => curr + suffix);
                setCaretAtEnd(true);
              } else if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
          />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-4 px-6 pb-4 pt-2">
          <span className="text-sm text-ink-2" data-testid="deploy-sentence-hint">
            {suffix ? (
              <>
                <kbd>Tab</kbd> finishes the word
              </>
            ) : (
              hint
            )}
          </span>
          <Button type="submit" disabled={!canStart} data-testid="deploy-sentence-start">
            {toEngineer ? "Ask the engineer" : "Start plan"}
          </Button>
        </div>
      </form>

      {tries.length > 0 ? (
        <div className="-mt-4 flex flex-wrap items-baseline gap-x-5 gap-y-2" data-testid="tries">
          <span className="text-ink-2">Try</span>
          {tries.map((one) => (
            <button
              key={one}
              type="button"
              className="fg-quiet-link text-left"
              onClick={() => {
                setText(one);
                setCaretAtEnd(true);
                areaRef.current?.focus();
              }}
            >
              {one}
            </button>
          ))}
        </div>
      ) : null}

      <section className="space-y-4">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <h2
            className="text-[clamp(1.2rem,2.1vw,1.5rem)] font-semibold tracking-tight"
            aria-live="polite"
          >
            {summary}
          </h2>
          <span className="text-sm text-ink-2">Press an end of the line to add or remove it</span>
        </div>
        <div className="onpaper">
          <DeployLine
            steps={PIPELINE_STEPS}
            places={PLACE_NODES}
            states={lineStates}
            height={LINE_HEIGHT}
            interactiveIds={PLACE_IDS}
            onPick={togglePlace}
          />
        </div>

        <div className="grid gap-8 pt-2 md:grid-cols-2">
          <div className="border-t border-rule pt-4">
            <h3 className="fg-h3">What I understood</h3>
            <p className="mt-1 text-sm text-ink-2">
              {understood.project
                ? `Matched "${understood.typedProject}" to ${understood.project.name}.${toEngineer ? " You ask for more than a deployment, so the engineer takes the whole sentence." : ""}`
                : toEngineer
                  ? "This names no project I have. The engineer looks for it on GitHub and plans the rest with you."
                  : effectiveProject
                    ? `Using selected project ${effectiveProject.name}.`
                    : "Pick one of your projects below, or describe a new repository above."}
            </p>
          </div>
          <div className="border-t border-rule pt-4">
            <h3 className="fg-h3">How should it run?</h3>
            <p className="mt-1 text-sm text-ink-2">
              Step by step pauses for every file and command. Automatic plans once and runs through.
            </p>
            <div
              className="fg-choice mt-3"
              role="radiogroup"
              aria-label="How it is carried out"
              data-side={mode === "automatic" ? "right" : "left"}
            >
              <button
                type="button"
                role="radio"
                aria-checked={mode === "manual"}
                onClick={() => onModeChange("manual")}
              >
                Step by step
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={mode === "automatic"}
                onClick={() => onModeChange("automatic")}
              >
                Automatic
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
