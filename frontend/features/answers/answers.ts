// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState, useSyncExternalStore } from "react";

/**
 * How fast something that was deployed answers, measured by the browser that shows it: it asks the address and takes the
 * time. A place on the user's own computer can be asked too, which the server could not do. What was measured is kept in
 * this browser for a day. Nobody measured while no page was open, and the chart shows that as a gap.
 */
export interface Answer {
  /** When it was asked, in milliseconds. */
  at: number;
  /** How long it took, or `null` when nothing answered. */
  ms: number | null;
}

const DAY = 24 * 60 * 60 * 1000;
/** Older measurements are kept as one for each of these. */
const STEP = 5 * 60 * 1000;
const GIVE_UP = 10_000;
const PREFIX = "forgeops-answers:";

const kept = new Map<string, readonly Answer[]>();
const listeners = new Set<() => void>();
const NONE: readonly Answer[] = [];

function read(address: string): readonly Answer[] {
  const known = kept.get(address);
  if (known) return known;
  let found: readonly Answer[] = NONE;
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(PREFIX + address) ?? "[]");
    if (Array.isArray(raw)) {
      const oldest = Date.now() - DAY;
      found = raw.filter(
        (one): one is Answer =>
          typeof one?.at === "number" &&
          one.at > oldest &&
          (one.ms === null || typeof one.ms === "number"),
      );
    }
  } catch {
    // Storage that is full, closed or damaged costs the past, not the present.
  }
  kept.set(address, found);
  return found;
}

/** One for each five minutes: the middle one of those that answered, so a single slow call does not stand for all. */
export function condense(answers: readonly Answer[], now: number): Answer[] {
  const recent = answers.filter((one) => one.at > now - STEP);
  const steps = new Map<number, Answer[]>();
  for (const one of answers) {
    if (one.at <= now - DAY || one.at > now - STEP) continue;
    const step = Math.floor(one.at / STEP);
    steps.set(step, [...(steps.get(step) ?? []), one]);
  }
  const older = [...steps.values()].map((some) => {
    const times = some.flatMap((one) => (one.ms === null ? [] : [one.ms])).sort((a, b) => a - b);
    return { at: some[0].at, ms: times.length > 0 ? times[Math.floor(times.length / 2)] : null };
  });
  return [...older, ...recent].sort((a, b) => a.at - b.at);
}

function keep(address: string, answer: Answer): void {
  const next = condense([...read(address), answer], answer.at);
  kept.set(address, next);
  try {
    localStorage.setItem(PREFIX + address, JSON.stringify(next));
  } catch {
    // Then it is known for as long as the page is open.
  }
  for (const tell of listeners) tell();
}

/** Asks once. The content is not looked at and cannot be: only whether and when an answer came. */
export async function ask(address: string): Promise<Answer> {
  const at = Date.now();
  const begun = performance.now();
  try {
    await fetch(address, {
      mode: "no-cors",
      cache: "no-store",
      credentials: "omit",
      redirect: "follow",
      referrerPolicy: "no-referrer",
      signal: AbortSignal.timeout(GIVE_UP),
    });
    return { at, ms: Math.max(1, Math.round(performance.now() - begun)) };
  } catch {
    return { at, ms: null };
  }
}

/** Whether this page may ask it at all: a page that came over https may not ask a plain http address elsewhere. */
export function canAsk(address: string | null | undefined): address is string {
  if (!address || typeof window === "undefined") return false;
  try {
    const url = new URL(address);
    if (url.protocol === "https:") return true;
    return url.protocol === "http:" && window.location.protocol === "http:";
  } catch {
    return false;
  }
}

export function useAnswers(address: string | null): readonly Answer[] {
  return useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => (address ? read(address) : NONE),
    () => NONE,
  );
}

/** Asks again and again while somebody looks. `asking` is true from the call until its answer. */
export function useAsking(address: string | null, everyMs = 4000): { asking: boolean } {
  const [asking, setAsking] = useState(false);
  useEffect(() => {
    if (!canAsk(address)) return;
    let over = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const round = async () => {
      if (over) return;
      if (!document.hidden) {
        setAsking(true);
        const answer = await ask(address);
        if (over) return;
        setAsking(false);
        keep(address, answer);
      }
      timer = setTimeout(round, everyMs * (0.8 + Math.random() * 0.4));
    };
    timer = setTimeout(round, 300 + Math.random() * 500);
    return () => {
      over = true;
      clearTimeout(timer);
    };
  }, [address, everyMs]);
  return { asking };
}
