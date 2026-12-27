// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback } from "react";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

/** One thing the engineer does for the user. The server made it from a closed list, and each call is one a page makes too. */
export interface Action {
  id: string;
  label: string;
  calls: { method: string; path: string; body: unknown; keep?: string }[];
  go: string;
  /** The user presses a button first. */
  ask: boolean;
  done: string;
}

/** Carries an action out with the user's own rights. Resolves with what to say about it, and throws what went wrong. */
export function useActions() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useCallback(
    async (action: Action): Promise<string> => {
      const kept: Record<string, string> = {};
      const fill = (path: string) => path.replace(/\{(\w+)\}/g, (_, name) => kept[name] ?? "");
      for (const call of action.calls) {
        const path = fill(call.path);
        const patient = { timeoutMs: 900_000 };
        const body = call.body ?? undefined;
        const answer =
          call.method === "PUT"
            ? await api.put<Record<string, unknown> | null>(path, body, patient)
            : await api.post<Record<string, unknown> | null>(path, body, patient);
        if (call.keep) kept[call.keep] = String(answer?.[call.keep] ?? "");
      }
      if (action.calls.length > 0) void queryClient.invalidateQueries();
      if (action.go) router.push(fill(action.go));
      return action.done;
    },
    [router, queryClient],
  );
}
