// SPDX-License-Identifier: Apache-2.0
"use client";

import { create } from "zustand";

export interface LiveRunRef {
  projectId: string;
  runId: string;
  updatedAt: number;
}

interface LiveRunsState {
  latest: LiveRunRef | null;
  record: (projectId: string, runId: string) => void;
  remove: (runId: string) => void;
  clear: () => void;
}

/**
 * Remembers the newest automatic run ID announced by `/live` (`topic: "runs"`) so Dashboard can
 * load that real run and render its exact stages, places, and progress without inventing anything.
 */
export const useLiveRunsStore = create<LiveRunsState>()((set) => ({
  latest: null,
  record: (projectId, runId) => {
    if (!projectId || !runId) return;
    set({ latest: { projectId, runId, updatedAt: Date.now() } });
  },
  remove: (runId) => set((curr) => (curr.latest?.runId === runId ? { latest: null } : curr)),
  clear: () => set({ latest: null }),
}));
