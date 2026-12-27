// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import type { Job } from "./types";
import { useShowMe } from "./useJob";

/** The glow around the screen while the engineer is at work, so that nobody wonders who is moving the mouse. */
export function Stage({ job }: { job: Job | null }) {
  const showing = useShowMe((state) => state.on);
  const works = job?.status === "running" && !job.elsewhere;
  useEffect(() => {
    if (!works) return;
    document.body.dataset.engineerWorks = "true";
    return () => {
      delete document.body.dataset.engineerWorks;
    };
  }, [works]);
  if (!works || !showing) return null;
  const yours = job.now?.kind === "ask" || job.now?.kind === "user";
  return (
    <div
      aria-hidden
      data-testid="engineer-glow"
      data-mood={yours ? "yours" : "works"}
      className="engineer-glow"
    />
  );
}
