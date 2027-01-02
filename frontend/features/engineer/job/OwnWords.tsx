// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

/** What is offered may not have what somebody means, so below it there is always room for an answer of their own. */
export function OwnWords({
  disabled,
  busy = false,
  onSay,
}: {
  disabled: boolean;
  busy?: boolean;
  onSay: (said: string) => void;
}) {
  const [text, setText] = useState("");
  const said = text.trim();
  return (
    <form
      className="fg-own-words"
      onSubmit={(event) => {
        event.preventDefault();
        if (said && !disabled) onSay(said);
      }}
    >
      <input
        value={text}
        maxLength={500}
        autoComplete="off"
        aria-label="Type your own answer"
        placeholder="Or type it yourself"
        onChange={(event) => setText(event.target.value)}
      />
      <button type="submit" disabled={disabled || said === ""} aria-busy={busy || undefined}>
        {busy ? "Looking…" : "Send"}
      </button>
    </form>
  );
}
