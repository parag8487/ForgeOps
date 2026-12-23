// SPDX-License-Identifier: Apache-2.0

/**
 * What the user's page just changed, for the engineer who works beside them: the method, the path and the status of a
 * call that changes something. Never a body, never a query, and nothing about signing in.
 */
export interface Activity {
  method: string;
  path: string;
  status: number;
}

type Listener = (activity: Activity) => void;

const listeners = new Set<Listener>();
/** Signing in is nobody's business, and the engineer does not watch itself or the plan it is making with the user. */
const PRIVATE = /^\/(auth|engineer|plans)(\/|$)|\/plans$/;

export function onActivity(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function reportActivity(method: string, path: string, status: number): void {
  const verb = method.toUpperCase();
  const plain = path.split("?")[0];
  if (verb === "GET" || PRIVATE.test(plain)) return;
  for (const listener of listeners) listener({ method: verb, path: plain, status });
}
