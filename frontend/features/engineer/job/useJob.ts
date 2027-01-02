// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { api, ApiProblemError } from "@/lib/api";
import { useCurrentProjectStore } from "@/lib/current-project";
import { getAccessToken } from "@/lib/session";
import { readSSEResponse } from "@/lib/sse-reader";
import { problemText } from "../useEngineerStream";
import { forgetTyped, point, present, pressMenu, putAway } from "./hand";
import { over, type Call, type Did, type Job, type Now } from "./types";

/** How often is asked whether something that takes time has happened. */
const LOOK_AGAIN_MS = 1200;
/** How long the user's own clicking and typing on the page holds a job. */
const HOLD_MS = 4000;
const PATIENCE_MS = 900_000;
const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

interface State {
  job: Job | null;
  /** What the step that is being done says while it goes on. */
  note: string;
  /** The user is working on the page, so the job keeps its hands off it. */
  holding: boolean;
  /** Raised to have the job looked at again, after a button for example. */
  turn: number;
  set: (job: Job | null) => void;
}

export const useJobStore = create<State>()((set) => ({
  job: null,
  note: "",
  holding: false,
  turn: 0,
  set: (job) => set((now) => ({ job, note: "", turn: now.turn + 1 })),
}));

/** Whether the pages follow what is being done. The user's choice, kept in this browser. */
export const useShowMe = create<{ on: boolean; set: (on: boolean) => void }>()(
  persist((set) => ({ on: true, set: (on) => set({ on }) }), { name: "forgeops.engineer-shows" }),
);

/** This tab. One tab does the work of a job, and the others watch. */
const TAB = Math.random().toString(36).slice(2, 12).padEnd(10, "0");
const go = (id: string, body: { word?: string; said?: string; did?: Did } = {}) =>
  api.post<Job>(`/engineer/jobs/${id}/go`, { by: TAB, ...body }, { timeoutMs: 60_000 });

/** What the user pressed: start, pause, resume, stop, skip, or an answer that was offered. `said` is what they typed instead. */
export async function sayToJob(word: string, said = ""): Promise<void> {
  const { job, set } = useJobStore.getState();
  if (!job) return;
  try {
    set(await go(job.id, said ? { said } : { word }));
  } catch (error) {
    useJobStore.setState({ note: problemText(error) });
  }
}

/**
 * A new job of the user's. One that is working is finished first, and this one comes after it. One that only waits for the
 * user is dropped: somebody who asks for something else has moved on.
 */
export async function takeUp(next: Job): Promise<void> {
  const { job, set } = useJobStore.getState();
  if (job && !over(job)) {
    const working = job.status === "running" && job.now?.kind !== "user" && job.now?.kind !== "ask";
    if (working) return;
    await go(job.id, { word: "stop" }).catch(() => undefined);
  }
  set(next);
}

/** Whether something is typed for them, such as the name of a value whose secret part they enter themselves. */
const fills = (now: Now) => now.spots.some((spot) => spot.text !== "");

/** What went wrong, by the last part of its type. That is what a remedy is looked up by. */
function failure(token: string, error: unknown): Did {
  if (error instanceof ApiProblemError) {
    const { type, status } = error.problem;
    return {
      token,
      ok: false,
      code: /[^/:]+$/.exec(type ?? "")?.[0] ?? "",
      status,
      detail: problemText(error),
    };
  }
  return { token, ok: false, code: "transport-error", status: 0, detail: problemText(error) };
}

class Refused extends Error {}

/** One call. A stream tells on the way what it is doing, and its last word is the answer. */
async function make(call: Call, path: string): Promise<Record<string, unknown>> {
  const body = call.body ?? undefined;
  const patient = { timeoutMs: PATIENCE_MS };
  type Answer = Record<string, unknown> | null | undefined;
  if (call.method === "POST") return (await api.post<Answer>(path, body, patient)) ?? {};
  if (call.method === "PUT") return (await api.put<Answer>(path, body, patient)) ?? {};
  if (call.method === "PATCH") return (await api.patch<Answer>(path, body, patient)) ?? {};
  if (call.method === "DELETE") {
    const gone = body === undefined ? api.delete<Answer>(path) : api.deleteWith<Answer>(path, body);
    return (await gone) ?? {};
  }
  const response = await api.stream(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  for await (const { event, data } of readSSEResponse<Record<string, unknown>>(response)) {
    if (event === "progress" && data.state === "note")
      useJobStore.setState({ note: String(data.text ?? "") });
    if (event === "error") throw new Refused(String(data.detail ?? "It did not work."));
    if (event === "complete") return data;
  }
  throw new Error("The connection broke off before the answer was complete.");
}

async function makeAll(now: Now): Promise<Did> {
  const kept: Record<string, string> = {};
  try {
    for (const call of now.calls) {
      const answer = await make(
        call,
        call.path.replace(/\{(\w+)\}/g, (_, name) => encodeURIComponent(kept[name] ?? "")),
      );
      for (const [from, name] of Object.entries(call.keep)) {
        const found = from
          .split(".")
          .reduce<unknown>((at, part) => (at as Record<string, unknown> | null)?.[part], answer);
        kept[name] = found === null || found === undefined ? "" : String(found);
      }
    }
    return { token: now.token, ok: true, kept };
  } catch (error) {
    if (error instanceof Refused)
      return { token: now.token, ok: false, code: "engineer-failed", detail: error.message };
    return failure(now.token, error);
  }
}

/**
 * Carries the user's job out. Asks the server what comes next, does it with the user's own rights, shows it, and says what
 * came of it. Everything that has to be known is on the server, so a page that is loaded again goes on where it was.
 */
export function useJob(onEnd: (job: Job) => void): Job | null {
  const router = useRouter();
  const queryClient = useQueryClient();
  const job = useJobStore((state) => state.job);
  const turn = useJobStore((state) => state.turn);
  const ended = useRef(onEnd);
  const goTo = useRef(router.push);
  useEffect(() => {
    ended.current = onEnd;
    goTo.current = router.push;
  }, [onEnd, router]);

  // A job from before the page was loaded, or from another tab.
  useEffect(() => {
    let gone = false;
    const look = async () => {
      for (let tries = 0; tries < 20 && !gone && getAccessToken() === null; tries += 1)
        await pause(500);
      if (gone || getAccessToken() === null || useJobStore.getState().job) return;
      const found = await api.get<{ jobs: Job[] }>("/engineer/jobs?active=true").catch(() => null);
      const first = found?.jobs?.find((one) => one.status !== "proposed");
      if (first && !gone && !useJobStore.getState().job) useJobStore.getState().set(first);
    };
    void look();
    return () => {
      gone = true;
    };
  }, []);

  // The user's own hand on the page comes first.
  const touched = useRef(0);
  useEffect(() => {
    const touch = (event: Event) => {
      const at = event.target;
      if (event.isTrusted && !(at instanceof Element && at.closest("[data-engineer]")))
        touched.current = Date.now();
    };
    window.addEventListener("pointerdown", touch, true);
    window.addEventListener("keydown", touch, true);
    return () => {
      window.removeEventListener("pointerdown", touch, true);
      window.removeEventListener("keydown", touch, true);
    };
  }, []);

  const id = job && !over(job) && job.status === "running" ? job.id : null;
  useEffect(() => {
    if (!id) return;
    let stopped = false;
    let shown = "";
    let pointed = "";
    const quiet = async () => {
      while (!stopped && Date.now() - touched.current < HOLD_MS) {
        useJobStore.setState({ holding: true });
        await pause(250);
      }
      useJobStore.setState({ holding: false });
    };
    const showing = () => useShowMe.getState().on;
    const visit = async (path: string, always = false) => {
      if (!path || path === shown || (!always && !showing())) return;
      shown = path;
      if (path === window.location.pathname + window.location.search) return;
      if (showing()) await pressMenu(path);
      if (!stopped) goTo.current(path);
    };
    /** Everything of a step that can be seen: the way to its page, and what is pressed and typed there. */
    const show = async (now: Now) => {
      forgetTyped();
      await visit(now.path);
      if (showing()) await point(now.spots, () => stopped);
    };

    const drive = async () => {
      let did: Did | undefined;
      let silent = 0;
      while (!stopped) {
        let view: Job;
        try {
          view = await go(id, did ? { did } : {});
          silent = 0;
        } catch (error) {
          // The server restarts, or the network is away. What was done is told as soon as somebody listens.
          silent += 1;
          useJobStore.setState({ note: problemText(error) });
          if (silent > 60 || (error instanceof ApiProblemError && error.problem.status === 404))
            return;
          await pause(2000);
          continue;
        }
        did = undefined;
        if (stopped) return;
        useJobStore.setState({ job: view, note: "" });
        if (view.project_id && view.project_id !== useCurrentProjectStore.getState().projectId)
          useCurrentProjectStore.getState().setProjectId(view.project_id);
        const now = view.now;
        if (over(view)) {
          putAway();
          if (view.status === "done") await visit(view.show);
          void queryClient.invalidateQueries();
          ended.current(view);
          // Whatever was asked for in the meantime is next.
          const more = await api
            .get<{ jobs: Job[] }>("/engineer/jobs?active=true")
            .catch(() => null);
          const next = more?.jobs?.find((one) => one.id !== view.id);
          if (next && !stopped) useJobStore.getState().set(next);
          return;
        }
        if (!now || view.status !== "running") return;
        if (now.kind === "do") {
          await quiet();
          if (stopped) return;
          // What takes long is begun at once, and seen meanwhile. The rest happens when its button is pressed.
          if (now.calls.some((call) => call.method === "STREAM")) {
            // Pressed once, and then the page shows by itself how it is being written.
            const watched = show(now).then(putAway);
            [did] = await Promise.all([makeAll(now), watched]);
          } else {
            await show(now);
            if (stopped) return;
            did = await makeAll(now);
          }
          void queryClient.invalidateQueries();
        } else if (now.kind === "solve") {
          putAway();
          await api
            .post(`/engineer/jobs/${id}/solve`, undefined, { timeoutMs: 300_000 })
            .catch(() => pause(LOOK_AGAIN_MS));
        } else {
          if (now.kind === "wait") {
            // It runs by itself. The page that shows it is opened once, and from then on it is left alone: nothing points,
            // nothing scrolls and nothing glows, so that the user can read along.
            await visit(now.path);
            putAway();
            await pause(LOOK_AGAIN_MS);
            continue;
          }
          // Something else on the same page is new as well: the next answers, or the files they became.
          const where = now.path + JSON.stringify(now.spots);
          if (pointed !== where) {
            pointed = where;
            await quiet();
            forgetTyped();
            await visit(now.path, true);
            // What was chosen for them is really ticked. What only they may press is shown, and never pressed for them.
            if (showing()) {
              if (now.spots.length > 0)
                await point(now.spots, () => stopped, now.kind === "user" && !fills(now));
              if (stopped) return;
              if (now.spots.length > 0) present("Your turn");
              // The answers are on the card, and an arrow on top of them would only be in the way.
              else putAway();
            }
          }
          if (now.kind === "ask") return;
          await pause(LOOK_AGAIN_MS);
        }
      }
    };
    void drive();
    return () => {
      stopped = true;
      putAway();
    };
    // `turn` starts it again after a button was pressed.
  }, [id, turn, queryClient]);
  return job;
}
