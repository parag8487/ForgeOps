// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";
import { ArrowUpRight } from "lucide-react";
import { useAnswers, useAsking, canAsk } from "@/features/answers/answers";
import { NOT_ENDED, stateOf } from "@/features/deployments/states";
import { ForgeSurface, type ForgeSurfaceHandle } from "./ForgeSurface";

export interface ProjectLane {
  id: string;
  name: string;
  /** What tells it from another lane of the same name, such as its environment. */
  detail?: string;
  address: string | null;
  status: string;
  removes?: boolean;
  /** Something of it runs, also while a newer one is on its way. */
  live: boolean;
  /** Where it leads. Absent on the page that it is about. */
  href?: string;
}

/**
 * Where a project runs, one lane for each place. The dots on a lane are calls this browser makes to the app, and the
 * figure at its end is how long the last one took. A place that cannot be asked shows its state instead.
 */
export function ProjectStageCard({
  title,
  summary,
  lanes,
  selected,
  onSelect,
  actions,
}: {
  title: React.ReactNode;
  summary: React.ReactNode;
  lanes: readonly ProjectLane[];
  /** The lane the page below is about. */
  selected?: string | null;
  onSelect?: (id: string) => void;
  actions?: React.ReactNode;
}) {
  const forge = useRef<ForgeSurfaceHandle | null>(null);
  const active = lanes.some((lane) => NOT_ENDED.includes(lane.status));
  const was = useRef(active);
  useEffect(() => {
    if (was.current && !active) forge.current?.finish();
    was.current = active;
  }, [active]);
  return (
    <section className="stage">
      <ForgeSurface ref={forge} active={active} />
      <div className="fg-stage-head">
        <div className="min-w-0">
          <h1>{title}</h1>
          <div className="fg-now" aria-live="polite">
            {summary}
          </div>
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>

      <div className="px-3 pb-4 pt-4" role="group" aria-label="Where it runs">
        {lanes.length === 0 ? (
          <p className="px-4 py-3 text-stage-ink-2">
            No environment has a recorded deployment yet.
          </p>
        ) : (
          <>
            <div className="fg-lane cap" aria-hidden="true">
              <span />
              <span className="fg-way">
                <span>Visitors</span>
                <span>App</span>
              </span>
              <span className="text-right">Answers in</span>
            </div>
            {lanes.map((lane) => (
              <Lane
                key={lane.id}
                lane={lane}
                pressed={selected === lane.id}
                onPress={onSelect ? () => onSelect(lane.id) : undefined}
              />
            ))}
          </>
        )}
      </div>
    </section>
  );
}

const CALM = "(prefers-reduced-motion: reduce)";

function Lane({
  lane,
  pressed,
  onPress,
}: {
  lane: ProjectLane;
  pressed: boolean;
  onPress?: () => void;
}) {
  const failed = lane.status === "failed" || lane.status === "degraded";
  const active = NOT_ENDED.includes(lane.status);
  const label = stateOf(lane.status, lane.removes ?? false).label;
  const address = lane.live && canAsk(lane.address) ? lane.address : null;
  const { asking } = useAsking(address);
  const last = useAnswers(address).at(-1);
  const way = useRef<HTMLSpanElement | null>(null);
  const dot = useRef<{ el: HTMLElement; far: number } | null>(null);

  // Out when the call goes, back when its answer is there. In between it stands at the app.
  useEffect(() => {
    const line = way.current;
    if (!line || typeof line.animate !== "function" || window.matchMedia(CALM).matches) return;
    if (asking) {
      const el = document.createElement("u");
      const far = Math.max(0, line.clientWidth - 24);
      line.append(el);
      dot.current = { el, far };
      el.animate(
        [
          { transform: "translateX(0)", opacity: 0 },
          { opacity: 1, offset: 0.12 },
          { transform: `translateX(${far}px)`, opacity: 1 },
        ],
        { duration: 620, easing: "cubic-bezier(.4,0,.3,1)", fill: "forwards" },
      );
      return;
    }
    const gone = dot.current;
    dot.current = null;
    if (!gone) return;
    const outward = gone.el.getAnimations()[0];
    const back = () =>
      gone.el
        .animate(
          [
            { transform: `translateX(${gone.far}px)`, opacity: 1 },
            { opacity: 1, offset: 0.88 },
            { transform: "translateX(0)", opacity: 0 },
          ],
          { duration: 620, easing: "cubic-bezier(.4,0,.3,1)", fill: "forwards" },
        )
        .finished.then(
          () => gone.el.remove(),
          () => gone.el.remove(),
        );
    if (outward) void outward.finished.then(back, back);
    else void back();
  }, [asking]);
  useEffect(() => () => dot.current?.el.remove(), []);

  const silent = address !== null && last !== undefined && last.ms === null;
  const inside = (
    <>
      <span className="min-w-0">
        <strong className="block truncate text-[1.2rem] font-medium tracking-[-0.025em] text-stage-ink">
          {lane.name}{" "}
          {lane.detail ? (
            <small className="ml-2 text-[0.85rem] font-normal tracking-normal text-stage-ink-2">
              {lane.detail}
            </small>
          ) : null}
        </strong>
        {lane.address ? (
          <span className="fg-mono block truncate text-stage-ink-2">{lane.address}</span>
        ) : null}
      </span>
      <span className="fg-way" ref={way}>
        <i />
        {failed ? <em>{label}</em> : <i className={active ? "app app-hot" : "app"} />}
      </span>
      <span className="ms text-right text-stage-ink-2">
        {silent ? (
          <span className="text-stage-bad">no answer</span>
        ) : address && last ? (
          <>
            <b>{last.ms}</b> ms
          </>
        ) : failed ? (
          <span className="text-stage-bad">{label}</span>
        ) : active ? (
          <span className="text-hot">{label}</span>
        ) : (
          label
        )}
      </span>
    </>
  );
  const look = `fg-lane${failed || silent ? " off" : ""}${active ? " hot" : ""}`;
  return (
    <div className="relative">
      {onPress ? (
        <button type="button" aria-pressed={pressed} onClick={onPress} className={look}>
          {inside}
        </button>
      ) : (
        <div className={look}>{inside}</div>
      )}
      {lane.href ? (
        <Link
          href={lane.href}
          aria-label={`Open ${lane.name}`}
          data-tip="Open this deployment"
          className="fg-lane-open"
        >
          <ArrowUpRight className="size-4" aria-hidden />
        </Link>
      ) : null}
    </div>
  );
}
