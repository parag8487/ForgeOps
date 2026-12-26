// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiProblemError } from "@/lib/api";
import { readSSEResponse } from "@/lib/sse-reader";

export interface StreamState {
  running: boolean;
  /** What the engineer is doing, one line each, in order. */
  notes: string[];
  /** The model's own reasoning, as it arrives. */
  thinking: string;
  error: string | null;
}

const IDLE: StreamState = { running: false, notes: [], thinking: "", error: null };

export function problemText(error: unknown): string {
  if (error instanceof ApiProblemError) return error.problem.detail ?? error.problem.title;
  return error instanceof Error ? error.message : "The request failed.";
}

type Data = Record<string, unknown>;

const BROKE_OFF =
  "The connection broke off before the answer was complete. Reload in a moment to see what became of it.";

/**
 * One piece of the engineer's work, streamed. Resolves with the data of `complete`, or null when it failed.
 *
 * Leaving the page stops the reading and not the work: the server finishes it and keeps the result on the plan.
 */
export function useEngineerStream() {
  const [state, setState] = useState<StreamState>(IDLE);
  const mounted = useRef(true);
  /** Why the last piece of work failed, for somebody who is about to replace the form that shows it. */
  const failure = useRef<string | null>(null);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const run = useCallback(
    async (
      path: string,
      body?: unknown,
      onEvent?: (event: string, data: Data) => void,
    ): Promise<Data | null> => {
      const set = (change: (current: StreamState) => StreamState) => {
        if (mounted.current) setState(change);
      };
      const fail = (reason: string) => {
        failure.current ??= reason;
        set((s) => ({ ...s, error: s.error ?? reason }));
      };
      failure.current = null;
      set(() => ({ ...IDLE, running: true }));
      let result: Data | null = null;
      let begun = false;
      try {
        const response = await api.stream(path, {
          method: "POST",
          body: body === undefined ? undefined : JSON.stringify(body),
        });
        begun = true;
        for await (const message of readSSEResponse<Data>(response)) {
          if (!mounted.current) break;
          const { event, data } = message;
          onEvent?.(event, data);
          if (event === "progress") {
            const text = String(data.text ?? "");
            if (data.state === "thinking") {
              set((s) => ({ ...s, thinking: (s.thinking + text).slice(-20_000) }));
            } else if (text) {
              set((s) => (s.notes.at(-1) === text ? s : { ...s, notes: [...s.notes, text] }));
            }
          } else if (event === "complete") {
            result = data;
          } else if (event === "error") {
            fail(String(data.detail ?? "It did not work, and no reason was given."));
          }
        }
        if (result === null && mounted.current) {
          fail(BROKE_OFF);
        }
      } catch (error) {
        // Once an answer has begun, all that can go wrong here is the line it comes through.
        fail(begun ? BROKE_OFF : problemText(error));
      }
      set((s) => ({ ...s, running: false }));
      return result;
    },
    [],
  );

  const reset = useCallback(() => setState(IDLE), []);
  const lastFailure = useCallback(() => failure.current, []);
  return { ...state, run, reset, lastFailure };
}
