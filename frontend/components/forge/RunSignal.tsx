// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import { create } from "zustand";

export type RunMood = "idle" | "hot" | "ask" | "bad" | "done";

interface RunSignalState {
  mood: RunMood;
  progress: number;
  set: (mood: RunMood, progress: number) => void;
  clear: () => void;
}

export const useRunSignalStore = create<RunSignalState>()((set) => ({
  mood: "idle",
  progress: 0,
  set: (mood, progress) =>
    set({ mood, progress: Math.max(0, Math.min(100, Math.round(progress))) }),
  clear: () => set({ mood: "idle", progress: 0 }),
}));

/** Mirrors the active deployment's state onto the document root so the top bar shows live heat. */
export function RunSignal() {
  const mood = useRunSignalStore((s) => s.mood);
  const progress = useRunSignalStore((s) => s.progress);

  useEffect(() => {
    const root = document.documentElement;
    if (mood === "idle") {
      delete root.dataset.run;
      root.style.removeProperty("--run");
      return;
    }
    root.dataset.run = mood;
    root.style.setProperty("--run", String(progress / 100));
  }, [mood, progress]);

  return null;
}
