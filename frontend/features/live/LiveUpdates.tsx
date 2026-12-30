// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { useCurrentProjectStore } from "@/lib/current-project";
import { getAccessToken } from "@/lib/session";
import { readSSEResponse } from "@/lib/sse-reader";
import { tellUser, type Remark } from "@/lib/told";
import { useLiveRunsStore } from "./live-runs-store";

interface Change {
  topic: string;
  id: string;
  project_id: string | null;
  gone: boolean;
  say: Remark | null;
}

/** What a page may be showing of each part of the server's picture. */
const SHOWN_OF: Record<string, (project: string) => QueryKey[]> = {
  projects: () => [
    queryKeys.projects.all,
    queryKeys.devices.all,
    queryKeys.codebase.all,
    queryKeys.approvals.all,
  ],
  runs: (project) => [["runs", project], queryKeys.deployments.all, queryKeys.incidents],
  deployments: () => [queryKeys.deployments.all, queryKeys.approvals.all],
  plans: () => [queryKeys.plans.all],
  values: () => [queryKeys.secrets.all, queryKeys.environments.all, queryKeys.cloud.all],
  accounts: () => [queryKeys.cloud.all, queryKeys.plans.all],
};

const RETRY_MS = 2000;
const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * Keeps every open page up to date without anybody reloading it. The server says that something is different, and what
 * the page shows of it is asked for again. A sentence that comes with a change is the engineer's to say.
 */
export function LiveUpdates() {
  const queryClient = useQueryClient();
  const forget = useCurrentProjectStore((state) => state.forget);
  const recordRun = useLiveRunsStore((state) => state.record);
  const removeRun = useLiveRunsStore((state) => state.remove);

  useEffect(() => {
    let over = false;
    let listening: AbortController | null = null;
    let missed = false;

    const take = (changes: Change[]) => {
      const keys = new Map<string, QueryKey>();
      for (const change of changes) {
        if (change.topic === "projects" && change.gone) forget(change.id);
        if (change.topic === "runs") {
          if (change.gone) removeRun(change.id);
          else if (change.project_id) recordRun(change.project_id, change.id);
        }
        for (const key of SHOWN_OF[change.topic]?.(change.project_id ?? "") ?? []) {
          keys.set(JSON.stringify(key), key);
        }
        if (change.say) tellUser(change.say);
      }
      for (const queryKey of keys.values()) void queryClient.invalidateQueries({ queryKey });
    };

    const listen = async () => {
      while (!over) {
        // A page nobody looks at does not hold a connection. A browser has only six of them for one server.
        if (document.hidden || getAccessToken() === null) {
          missed ||= document.hidden;
          await pause(500);
          continue;
        }
        listening = new AbortController();
        try {
          const response = await api.stream("/live", { method: "GET", signal: listening.signal });
          for await (const { event, data } of readSSEResponse<{ changes?: Change[] }>(response)) {
            if (over) return;
            if (event === "status") {
              // Whatever changed while nobody listened was not told, so everything on the page is asked for once.
              if (missed) void queryClient.invalidateQueries();
              missed = false;
            } else if (data.changes) take(data.changes);
          }
        } catch {
          // The server restarts, or the network is away. The pages go on asking at their own pace meanwhile.
        }
        missed = true;
        await pause(RETRY_MS);
      }
    };
    const hide = () => {
      if (document.hidden) listening?.abort();
    };
    // Another tab chose or added a project. This one goes on with the same.
    const follow = (event: StorageEvent) => {
      if (event.key === useCurrentProjectStore.persist.getOptions().name) {
        void useCurrentProjectStore.persist.rehydrate();
      }
    };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("storage", follow);
    void listen();
    return () => {
      over = true;
      listening?.abort();
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("storage", follow);
    };
  }, [queryClient, forget, recordRun, removeRun]);
  return null;
}
