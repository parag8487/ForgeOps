// SPDX-License-Identifier: Apache-2.0

/** Something the engineer says without having been asked. */
export interface Remark {
  kind: "advice" | "warning" | "next_step" | "well_done";
  text: string;
  because: string;
  open: { path: string; label: string } | null;
}

type Listener = (remark: Remark) => void;
const listeners = new Set<Listener>();

export function onTold(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Has the engineer say it now, wherever the user is. */
export function tellUser(remark: Remark): void {
  for (const listener of listeners) listener(remark);
}
