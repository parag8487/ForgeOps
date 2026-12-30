// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import { useRunSignalStore } from "@/components/forge/RunSignal";
import type { Place } from "@/features/deployments/Everywhere";
import type { AutonomousRunPublicResponse } from "@/features/deployments/run-types";
import { NOT_ENDED } from "@/features/deployments/states";

/** Says to the bar and to the browser's tab how the current deployment stands. */
export function useRunSignalOf(run: AutonomousRunPublicResponse | null, place: Place | null) {
  const set = useRunSignalStore((state) => state.set);
  const clear = useRunSignalStore((state) => state.clear);
  const status = run?.status ?? (place?.newest ?? place?.running)?.status ?? "";
  const progress = run ? run.progress_pct : status === "applied" ? 100 : 0;
  useEffect(() => {
    if (status === "running" || status === "pending" || status === "cancelling") {
      set("hot", progress);
    } else if (status === "planned" || status === "pending_approval") set("ask", 0);
    else if (NOT_ENDED.includes(status)) set("hot", 0);
    else if (status === "failed" || status === "degraded") set("bad", progress);
    else if (status === "succeeded" || status === "applied") set("done", 100);
    else clear();
  }, [status, progress, set, clear]);
}
