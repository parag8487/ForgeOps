// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { getSession, subscribe } from "@/lib/session";
import type { Place } from "@/features/deployments/Everywhere";
import { isActive, type AutonomousRunPublicResponse } from "@/features/deployments/run-types";
import { NOT_ENDED } from "@/features/deployments/states";
import { useLiveRunsStore } from "./live-runs-store";

/** What `GET /deployments` says: what runs in every environment, and the automatic runs that are on their way. */
export interface Overview {
  places: Place[];
  /** The newest first. Absent on a server from before it said so. */
  runs?: { id: string; project_id: string; project: string; status: string }[];
}

export function useSignedIn(): boolean {
  const [yes, setYes] = useState(() => getSession().isAuthenticated);
  useEffect(() => subscribe(() => setYes(getSession().isAuthenticated)), []);
  return yes;
}

export function useOverview() {
  return useQuery({
    queryKey: queryKeys.deployments.everywhere(),
    queryFn: () => api.get<Overview>("/deployments"),
    enabled: useSignedIn(),
    retry: false,
    refetchInterval: (query) => {
      const seen = query.state.data;
      const busy =
        (seen?.runs?.length ?? 0) > 0 ||
        (seen?.places ?? []).some((one) => NOT_ENDED.includes(one.newest?.status ?? ""));
      return busy ? 4_000 : 30_000;
    },
  });
}

/**
 * The automatic run to show: the one the server heard of last, or the one that is on its way when a page is opened in the
 * middle of it. One that has ended stays until something else is on its way.
 */
export function useCurrentRun(): {
  run: AutonomousRunPublicResponse | null;
  place: Place | null;
  overview: ReturnType<typeof useOverview>;
} {
  const overview = useOverview();
  const heard = useLiveRunsStore((state) => state.latest);
  const under = overview.data?.runs?.[0];
  const wanted = under
    ? { projectId: under.project_id, runId: under.id }
    : heard
      ? { projectId: heard.projectId, runId: heard.runId }
      : null;
  const known = useQuery({
    // The very record the page of the run shows, so that page is there at once when somebody goes on to it.
    queryKey: queryKeys.runs.record(wanted?.projectId ?? "", wanted?.runId ?? ""),
    queryFn: () =>
      api.get<AutonomousRunPublicResponse>(
        `/projects/${wanted!.projectId}/autonomous-deploy/${wanted!.runId}`,
      ),
    enabled: wanted !== null,
    retry: false,
    refetchInterval: (query) => (isActive(query.state.data?.status) ? 2_000 : false),
  });

  const places = overview.data?.places ?? [];
  const busy = places.find((one) => NOT_ENDED.includes(one.newest?.status ?? "")) ?? null;
  const run = known.data ?? null;
  return {
    run: run && (isActive(run.status) || !busy) ? run : null,
    place: busy ?? places[0] ?? null,
    overview,
  };
}
