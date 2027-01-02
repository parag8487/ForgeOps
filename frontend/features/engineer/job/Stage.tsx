// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import { needsUser, runsByItself, type Job } from "./types";
import { useShowMe } from "./useJob";

/**
 * The glow around the screen while the engineer presses something, or needs the user to. So nobody wonders who is moving the
 * mouse. While something runs by itself there is none: then the page belongs to whoever is watching it.
 */
export function Stage({ job }: { job: Job | null }) {
  const showing = useShowMe((state) => state.on);
  const works = job?.status === "running" && !job.elsewhere && !runsByItself(job);
  useEffect(() => {
    if (!works) return;
    document.body.dataset.engineerWorks = "true";
    return () => {
      delete document.body.dataset.engineerWorks;
    };
  }, [works]);
  if (!works || !showing) return null;
  const yours = needsUser(job);
  return (
    <div
      aria-hidden
      data-testid="engineer-glow"
      data-mood={yours ? "yours" : "works"}
      className="engineer-glow"
    />
  );
}
