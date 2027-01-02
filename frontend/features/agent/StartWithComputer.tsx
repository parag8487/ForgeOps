// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

/** The first agent that can start by itself. An earlier one stops at a flag it does not know. */
const SINCE = [0, 3, 0];

/** Whether an agent of this version knows the flag. None is there yet: then the newest one is about to be downloaded. */
export function startsByItself(version: string | undefined): boolean {
  if (!version) return true;
  const numbers = /^v?(\d+)\.(\d+)\.(\d+)/.exec(version)?.slice(1).map(Number);
  if (!numbers) return true;
  const at = numbers.findIndex((n, i) => n !== SINCE[i]);
  return at === -1 || numbers[at] > SINCE[at];
}

/**
 * Whether the agent starts when somebody signs in to the computer. It can be seen in the command, and is theirs to
 * leave out.
 */
export function useStartWithComputer(version: string | undefined) {
  const [wanted, setWanted] = useState(true);
  const offered = startsByItself(version);
  return { offered, on: offered && wanted, setWanted };
}

export function StartWithComputer({
  on,
  onChange,
  id,
}: {
  on: boolean;
  onChange: (on: boolean) => void;
  id: string;
}) {
  return (
    <label htmlFor={id} className="flex items-start gap-2 text-sm text-ink-2">
      <input
        id={id}
        type="checkbox"
        checked={on}
        onChange={(event) => onChange(event.target.checked)}
        className="mt-1"
      />
      <span>
        Start it whenever I sign in to this computer, without a window, so that it is always
        connected. <code>forgeops-agent autostart off</code> ends that.
      </span>
    </label>
  );
}
