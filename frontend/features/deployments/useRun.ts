// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { readSSEResponse } from "@/lib/sse-reader";
import { isActive, type AutonomousRunPublicResponse, type RunLogLine } from "./run-types";

/** How often to look while nothing is heard. */
const LOOK_MS = 4000;
/** Events come in bunches. One look answers all of them. */
const GATHER_MS = 400;
const RETRY_MS = 3000;

const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * An automatic deployment as it happens. The server's own record is the only source: what comes over the stream says
 * no more than that there is something new, so a lost, late or repeated message cannot make the page wrong.
 */
export function useRun(projectId: string, runId: string) {
  const queryClient = useQueryClient();
  const base = `/projects/${projectId}/autonomous-deploy/${runId}`;
  const [lost, setLost] = useState(false);
  const run = useQuery({
    queryKey: queryKeys.runs.record(projectId, runId),
    queryFn: () => api.get<AutonomousRunPublicResponse>(base),
    refetchInterval: (query) => (isActive(query.state.data?.status) ? LOOK_MS : false),
    enabled: projectId !== "" && runId !== "",
    retry: false,
  });
  const active = isActive(run.data?.status);
  const log = useQuery({
    queryKey: queryKeys.runs.log(projectId, runId),
    queryFn: async () => {
      // Only what is new is asked for, because a build writes thousands of lines.
      let lines =
        queryClient.getQueryData<RunLogLine[]>(queryKeys.runs.log(projectId, runId)) ?? [];
      for (;;) {
        const page = await api.get<{ logs: RunLogLine[]; has_more: boolean }>(
          `${base}/logs?since_log_seq=${lines.at(-1)?.log_seq ?? 0}&limit=1000`,
        );
        if (page.logs.length > 0) lines = [...lines, ...page.logs];
        if (!page.has_more || page.logs.length === 0) return lines;
      }
    },
    refetchInterval: active ? LOOK_MS : false,
    enabled: run.data !== undefined,
    retry: false,
  });

  useEffect(() => {
    if (!active) return;
    let gone = false;
    let wanted = false;
    let looking = false;
    let seen = 0;
    const listening = new AbortController();
    const look = async () => {
      wanted = true;
      if (looking) return;
      looking = true;
      while (wanted && !gone) {
        wanted = false;
        await queryClient.refetchQueries({ queryKey: queryKeys.runs.one(projectId, runId) });
        await pause(GATHER_MS);
      }
      looking = false;
    };
    const listen = async () => {
      while (!gone) {
        try {
          const response = await api.stream(`${base}/events?since_event_seq=${seen}`, {
            method: "GET",
            signal: listening.signal,
          });
          if (gone) return;
          setLost(false);
          for await (const { data } of readSSEResponse<{ event_seq?: number; event_type?: string }>(
            response,
          )) {
            if (gone) return;
            seen = Math.max(seen, data.event_seq ?? 0);
            // What was wrong and what was done about it is kept with the plan.
            if (data.event_type === "recovery_attempted") {
              void queryClient.invalidateQueries({ queryKey: queryKeys.plans.all });
            }
            void look();
          }
          // The server ends the stream when the run is over, so this look usually ends the listening too.
          void look();
        } catch {
          if (!gone) setLost(true);
        }
        await pause(RETRY_MS);
      }
    };
    void listen();
    return () => {
      gone = true;
      listening.abort();
    };
  }, [active, base, projectId, runId, queryClient]);

  return { run, log: log.data ?? [], lost: active && lost };
}
