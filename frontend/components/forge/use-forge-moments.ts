// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef, type RefObject } from "react";
import type { LineNodeState, LineStatus } from "./DeployLine";
import type { ForgeSurfaceHandle } from "./ForgeSurface";

/**
 * Sparks where something has just failed or arrived, and one pass of cool light over what is finished. Only what happens
 * while somebody looks is shown: a page that is opened afterwards stays quiet.
 */
export function useForgeMoments(
  stage: RefObject<HTMLElement | null>,
  forge: RefObject<ForgeSurfaceHandle | null>,
  key: string,
  states: Readonly<Record<string, LineNodeState>>,
  placeIds: readonly string[],
  finished: boolean,
) {
  const seen = useRef<{ key: string; states: Record<string, LineStatus>; finished: boolean }>(null);
  useEffect(() => {
    const now = Object.fromEntries(Object.entries(states).map(([id, one]) => [id, one.st]));
    const was = seen.current;
    seen.current = { key, states: now, finished };
    if (!was || was.key !== key) return;
    const at = (id: string): [number, number] | null => {
      const box = stage.current?.getBoundingClientRect();
      const dot = stage.current?.querySelector(`.nd[data-id="${CSS.escape(id)}"] .dot`);
      if (!box || !dot) return null;
      const r = dot.getBoundingClientRect();
      return [r.left + r.width / 2 - box.left, r.top + r.height / 2 - box.top];
    };
    for (const [id, st] of Object.entries(now)) {
      const before = was.states[id];
      if (before === undefined || before === st) continue;
      const point = st === "bad" || (st === "done" && placeIds.includes(id)) ? at(id) : null;
      if (point) forge.current?.burst(point[0], point[1], st === "bad" ? 34 : 9, st === "bad");
    }
    if (finished && !was.finished) forge.current?.finish();
  }, [stage, forge, key, states, placeIds, finished]);
}
