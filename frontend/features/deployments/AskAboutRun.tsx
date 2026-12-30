// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { askEngineer } from "@/features/engineer/EngineerPanel";

/** Questions about this run. The engineer answers them beside the page, with the run in front of it. */
export function AskAboutRun({ projectId, failed }: { projectId: string; failed: boolean }) {
  const [text, setText] = useState("");
  const ask = (question: string) => askEngineer({ text: question, projectId });
  const ready = [
    ...(failed ? ["Why did it fail?"] : []),
    "What is it doing right now?",
    "What does it cost?",
    "Can I undo this?",
  ];
  return (
    <div>
      <form
        className="mt-4 flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (!text.trim()) return;
          ask(text.trim());
          setText("");
        }}
      >
        <input
          aria-label="Ask about this run"
          placeholder="Ask about this run"
          autoComplete="off"
          value={text}
          onChange={(event) => setText(event.target.value)}
          className="fg-field min-w-0 flex-1"
        />
        <Button type="submit" disabled={!text.trim()}>
          Ask
        </Button>
      </form>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-2">
        {ready.map((question) => (
          <button
            key={question}
            type="button"
            className="fg-quiet-link"
            onClick={() => ask(question)}
          >
            {question}
          </button>
        ))}
      </div>
    </div>
  );
}
