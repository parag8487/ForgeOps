// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { EngineerSays, Problem, Section, Thinking } from "./parts";
import { filesInBrief, type Plan } from "./types";
import type { StreamState } from "./useEngineerStream";

/**
 * The prompt, written when the user asks for it and never before: from the score, the answers and the switches. It is
 * theirs to read and to change, and it is all the writer is told, so what it names is what gets written.
 */
export function PromptStep({
  plan,
  open,
  stream,
  saving,
  problem,
  onGenerate,
  onSave,
  onReopen,
}: {
  plan: Plan;
  open: boolean;
  stream: StreamState;
  saving: boolean;
  problem: string | null;
  onGenerate: () => void;
  onSave: (text: string) => void;
  onReopen: () => void;
}) {
  const [draft, setDraft] = useState(plan.brief ?? "");
  const wanted = plan.files.filter((f) => f.include).map((f) => f.path);
  const asked = filesInBrief(draft);
  const dropped = wanted.filter((p) => !asked.includes(p));
  const extra = asked.filter((p) => !wanted.includes(p));
  const edited = plan.brief !== null && draft !== plan.brief;

  return (
    <Section
      number={4}
      title="The prompt"
      state={open ? "open" : "done"}
      onChange={onReopen}
      summary={
        plan.brief
          ? `Written for ${wanted.length} ${wanted.length === 1 ? "file" : "files"}${plan.brief_edited ? ", and changed by you" : ""}.`
          : null
      }
    >
      {plan.brief === null || stream.running ? (
        <>
          <EngineerSays>
            <p>
              I have what I need. The prompt is made of your project, its score, your answers and
              the switches you set, for{" "}
              {wanted.length === 1 ? "this one file" : `these ${wanted.length} files`} and no other.
              You can read and change it before anything is written.
            </p>
          </EngineerSays>
          {!stream.running ? (
            <Button data-testid="generate-prompt" onClick={onGenerate}>
              Generate the prompt
            </Button>
          ) : null}
          <Thinking stream={stream} idle="Writing the prompt" />
        </>
      ) : (
        <>
          <div className="space-y-2">
            <label htmlFor="plan-prompt" className="block text-sm font-medium">
              This is exactly what the files will be written from
            </label>
            <Textarea
              id="plan-prompt"
              data-testid="prompt-text"
              rows={22}
              spellCheck={false}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              className="font-mono text-xs leading-relaxed"
            />
            <p className="text-xs text-muted-foreground" role="status">
              It asks for {asked.length} {asked.length === 1 ? "file" : "files"}
              {asked.length > 0 ? `: ${asked.join(", ")}` : ""}.
              {dropped.length > 0 ? ` ${dropped.join(", ")} would no longer be written.` : ""}
              {extra.length > 0 ? ` ${extra.join(", ")} would be written as well.` : ""}
            </p>
          </div>
          {problem ? <Problem text={problem} /> : null}
          <Thinking stream={stream} />
          <div className="flex flex-wrap gap-3 border-t border-border pt-5">
            <Button
              data-testid="prompt-done"
              disabled={saving || asked.length === 0}
              onClick={() => onSave(draft)}
            >
              {edited ? "Save my changes and continue" : "Use this prompt"}
            </Button>
            <Button variant="outline" disabled={saving} onClick={onGenerate}>
              Write it again
            </Button>
            {edited ? (
              <Button variant="ghost" onClick={() => setDraft(plan.brief ?? "")}>
                Undo my changes
              </Button>
            ) : null}
          </div>
        </>
      )}
    </Section>
  );
}
