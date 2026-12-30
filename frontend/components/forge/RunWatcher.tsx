// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { ALL_NAV_ROUTES, areaOf } from "@/components/layout/nav-routes";
import { useCurrentRun } from "@/features/live/useCurrentRun";
import { useRunSignalOf } from "@/features/live/useRunSignalOf";
import { useRunSignalStore } from "./RunSignal";

const MARK = "M3 14h8c5 0 4-8 9-8h5M11 14h14M11 14c5 0 4 8 9 8h5";

/** The current deployment shows itself wherever somebody is: in the bar, in the title of the tab and in its icon. */
export function RunWatcher() {
  const { run, place } = useCurrentRun();
  useRunSignalOf(run, place);
  const pathname = usePathname();
  const mood = useRunSignalStore((state) => state.mood);
  const progress = useRunSignalStore((state) => state.progress);

  useEffect(() => {
    const page =
      ALL_NAV_ROUTES.find((one) => one.href === pathname)?.label ?? areaOf(pathname)?.label;
    const state =
      mood === "ask"
        ? "Needs your OK · "
        : mood === "hot" && progress > 0
          ? `${progress} % · `
          : mood === "hot"
            ? "Deploying · "
            : "";
    document.title = `${state}${page ? `${page} · ` : ""}ForgeOps`;
  }, [pathname, mood, progress]);

  useEffect(() => {
    const style = getComputedStyle(document.documentElement);
    const paint = document.createElement("canvas").getContext("2d");
    if (!paint) return;
    // A colour that only this browser may know how to write, as three numbers every icon understands.
    paint.fillStyle = style.getPropertyValue(mood === "hot" ? "--hot" : "--rule-2");
    paint.fillRect(0, 0, 1, 1);
    const [r, g, b] = paint.getImageData(0, 0, 1, 1).data;
    let icon = document.querySelector<HTMLLinkElement>("link[rel=icon]");
    if (!icon) {
      icon = document.createElement("link");
      icon.rel = "icon";
      document.head.append(icon);
    }
    icon.href = `data:image/svg+xml,${encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 28"><path d="${MARK}" fill="none" stroke="rgb(${r},${g},${b})" stroke-width="3.4" stroke-linecap="round"/></svg>`,
    )}`;
  }, [mood]);
  return null;
}
