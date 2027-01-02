// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import {
  STATUS_WORDS,
  computeGeometry,
  computeLoopPath,
  measureLightsAgainstStage,
  seekOf,
  type ForgeLight,
  type LineLoopState,
  type LineNodeDef,
  type LineNodeState,
  type LineStatus,
} from "./deploy-line-geometry";

export type { ForgeLight, LineLoopState, LineNodeDef, LineNodeState, LineStatus };

const NONE: readonly LineNodeDef[] = [];
const WAITS: LineNodeState = { st: "wait", p: 0 };
/** A time under a place grows from "9s" to "1h 12m 34s", and the line must not move while it does. */
const LETTERS_OF_A_TIME = 10;

/**
 * The flat deployment line: one trunk through the stages that splits to the places it delivers to.
 * Shared across Dashboard (compact), Deploy (interactive on paper), and Pipeline (full on stage).
 */
export function DeployLine({
  steps,
  places,
  after = NONE,
  states,
  loop = null,
  compact = false,
  selectedId = null,
  interactiveIds,
  onPick,
  height,
  className,
  onLightsRef,
  ariaLabel = "Steps and places of this deployment",
}: {
  steps: readonly LineNodeDef[];
  places: readonly LineNodeDef[];
  /** What happens once it is at its places: the lines meet again and go on to it. */
  after?: readonly LineNodeDef[];
  states: Readonly<Record<string, LineNodeState>>;
  loop?: LineLoopState | null;
  compact?: boolean;
  selectedId?: string | null;
  interactiveIds?: readonly string[];
  onPick?: (id: string) => void;
  height?: number;
  className?: string;
  onLightsRef?: React.MutableRefObject<() => ForgeLight[]>;
  ariaLabel?: string;
}) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const segRefs = useRef<Record<string, SVGPathElement | null>>({});
  const heatRefs = useRef<Record<string, SVGPathElement | null>>({});
  const prevRef = useRef<Record<string, LineStatus>>({});
  const [width, setWidth] = useState(800);
  const rawId = useId().replaceAll(":", "");
  const filterId = `fg-soft-${rawId}`;

  useEffect(() => {
    const node = boxRef.current;
    if (!node) return;
    if (node.clientWidth > 0) setWidth(node.clientWidth);
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect.width ?? node.clientWidth;
      if (next > 0) setWidth((curr) => (Math.abs(curr - next) > 1 ? next : curr));
    });
    ro.observe(node);
    return () => ro.disconnect();
  }, []);

  const letters = Math.max(
    compact ? 0 : LETTERS_OF_A_TIME,
    ...places.map((one) => one.name.length),
  );
  const loopOver = !compact && after.some((one) => one.id === loop?.fromId);
  const g = useMemo(
    () =>
      computeGeometry(width, steps.length, places.length, {
        compact,
        height,
        after: after.length,
        letters,
        loopOver,
      }),
    [width, steps.length, places.length, compact, height, after.length, letters, loopOver],
  );

  // Track previous statuses inside an effect and add the cooling animation class on run -> done.
  useEffect(() => {
    const ids = [...steps, ...places, ...after].map((one) => one.id);
    const nextPrev: Record<string, LineStatus> = {};
    for (const id of ids) {
      const curr = states[id]?.st ?? "wait";
      const heatEl = heatRefs.current[id];
      if (heatEl) {
        if (prevRef.current[id] === "run" && curr === "done") {
          heatEl.classList.add("cooling");
        } else if (curr !== "done") {
          heatEl.classList.remove("cooling");
        }
      }
      const base = segRefs.current[id];
      if (base) {
        const added = prevRef.current[id] === "off" && curr === "wait";
        if (added) base.classList.add("fg-grow");
        else if (curr !== "wait") base.classList.remove("fg-grow");
      }
      nextPrev[id] = curr;
    }
    prevRef.current = nextPrev;
  }, [steps, places, after, states]);

  useEffect(() => {
    if (!onLightsRef) return;
    onLightsRef.current = () =>
      measureLightsAgainstStage(
        svgRef.current,
        boxRef.current,
        { ...g, pl: [...g.pl, ...g.ends] },
        steps,
        [...places, ...after],
        states,
        loop,
        segRefs.current,
      );
  }, [onLightsRef, steps, places, after, states, loop, g]);

  const loopPath = useMemo(
    () => computeLoopPath(loop, steps, g, compact, after),
    [loop, steps, g, compact, after],
  );

  const canPick = (id: string) =>
    Boolean(onPick) && (!interactiveIds || interactiveIds.includes(id));

  interface Segment {
    id: string;
    d: string;
    st: LineStatus;
    p: number;
    /** From a place to where the lines meet again. */
    onward?: boolean;
  }

  const segments: Segment[] = [
    ...steps.map((step, idx) => {
      const from = g.pts[idx];
      const to = g.pts[idx + 1] ?? (places.length > 0 ? g.split : from);
      const info = states[step.id] ?? WAITS;
      return { id: step.id, d: `M${from[0]} ${from[1]}L${to[0]} ${to[1]}`, st: info.st, p: info.p };
    }),
    ...places.map((place, idx) => {
      const info = states[place.id] ?? WAITS;
      return { id: place.id, d: g.branch(g.pl[idx]), st: info.st, p: info.p };
    }),
    // It goes on from a place only when something has arrived there.
    ...(g.back ? places : []).map((place, idx): Segment => {
      const there = states[place.id]?.st === "done";
      return {
        id: `${place.id} on`,
        d: g.back!(g.pl[idx]),
        st: there ? "done" : "wait",
        p: there ? 1 : 0,
        onward: true,
      };
    }),
    ...g.ends.map((_, idx) => {
      const info = states[after[idx].id] ?? WAITS;
      return { id: after[idx].id, d: g.onward(idx), st: info.st, p: info.p };
    }),
  ];
  const loopSegment: Segment | null =
    loop && loopPath
      ? { id: "__loop__", d: loopPath.d, st: loop.p >= 1 ? "done" : "run", p: loop.p }
      : null;

  /**
   * In layers and not one segment after the other: the ways to the places share their beginning and their end, and a grey one
   * must not cut through one that glows. Every path stays where it is for good and only its figures change, because a path that
   * is put in or taken out jumps, and one that changes its figures glides.
   */
  const renderLayers = (all: readonly Segment[]) => {
    const seen = all.map((one) => {
      const hot = one.st === "run" && one.p > 0.01;
      const far = one.st === "done" ? 1 : Math.max(0, one.p);
      const tail = Math.max(0, far - 0.16);
      return {
        ...one,
        hot,
        seeking: one.st === "run" && !hot,
        visible: one.st === "done" || one.p > 0.01,
        // A little more than the whole, so that rounding leaves no gap at its end.
        heat: `${one.st === "done" ? 1.05 : far} 2`,
        head: `0 ${tail} ${Math.max(0.01, far - tail)} 2`,
      };
    });
    return (
      <>
        {seen.map((one) => (
          <path
            key={one.id}
            ref={(el) => {
              segRefs.current[one.id] = el;
            }}
            d={one.d}
            pathLength={1}
            className={cn("ln-base", one.st === "off" && "ghost")}
          />
        ))}
        {seen.map((one) => (
          <g key={one.id} filter={`url(#${filterId})`}>
            <path
              d={one.d}
              pathLength={1}
              className={cn("ln-glow", one.hot && "on")}
              strokeDasharray={one.head}
            />
            <path d={one.d} pathLength={1} className={cn("ln-seek glow", one.seeking && "on")} />
          </g>
        ))}
        {seen.map((one) => (
          <path
            key={one.id}
            ref={(el) => {
              heatRefs.current[one.id] = el;
            }}
            d={one.d}
            pathLength={1}
            className={cn("ln-heat", one.visible && "on", one.hot && "hot", one.onward && "onward")}
            strokeDasharray={one.heat}
          />
        ))}
        {seen.map((one) => (
          <g key={one.id}>
            {/* The whole way to what is worked on stays warm, also while no heat is under way on it. */}
            <path d={one.d} pathLength={1} className={cn("ln-way", one.st === "run" && "on")} />
            <path d={one.d} pathLength={1} className={cn("ln-seek", one.seeking && "on")} />
            <path
              ref={(el) => {
                segRefs.current[seekOf(one.id)] = el;
              }}
              d={one.d}
              pathLength={1}
              className={cn("ln-seek core", one.seeking && "on")}
            />
            <path
              d={one.d}
              pathLength={1}
              className={cn("ln-core", one.hot && "on")}
              strokeDasharray={one.head}
            />
          </g>
        ))}
      </>
    );
  };

  const renderNode = (
    node: LineNodeDef,
    pt: [number, number],
    where: "under" | "side" | "above",
    kind: "step" | "place",
  ) => {
    const info = states[node.id] ?? { st: "wait" as LineStatus, p: 0 };
    const interactive = canPick(node.id);
    const side = where !== "under";
    const above = where === "above";
    const k = compact ? 6 : 8;
    const labelText =
      info.st === "wait" && interactiveIds
        ? `${node.name}: included`
        : `${node.name}: ${STATUS_WORDS[info.st]}`;
    const sub = compact ? "" : (info.sub ?? "");
    return (
      <g
        key={`${kind}-${node.id}`}
        data-id={node.id}
        data-st={info.st}
        data-sel={selectedId === node.id ? "" : undefined}
        transform={`translate(${pt[0]} ${pt[1]})`}
        className={cn("nd", !interactive && "still")}
        tabIndex={interactive ? 0 : undefined}
        role={interactive ? "button" : undefined}
        aria-label={labelText}
        aria-pressed={interactive && selectedId === node.id ? true : undefined}
        onClick={interactive ? () => onPick?.(node.id) : undefined}
        onKeyDown={
          interactive
            ? (e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onPick?.(node.id);
                }
              }
            : undefined
        }
      >
        {interactive ? (
          <rect
            className="hit"
            x={side ? -18 : -36}
            y={side ? -22 : -26}
            width={side ? 186 : 72}
            height={side ? 44 : 84}
          />
        ) : null}
        <circle className="halo" r={k + 2} />
        <circle className="ring" r={k + 6} />
        <circle className="dot" r={k} />
        <text
          className="nm"
          x={side ? k + 14 : 0}
          y={above ? -10 : side ? (sub ? -1 : 4.5) : k + 26}
          textAnchor={side ? "start" : "middle"}
        >
          {node.name}
        </text>
        {!compact && sub ? (
          <text
            className="sub"
            x={side ? k + 14 : 0}
            y={above ? 19 : side ? 15 : k + 44}
            textAnchor={side ? "start" : "middle"}
          >
            {sub}
          </text>
        ) : null}
      </g>
    );
  };

  return (
    <div ref={boxRef} className={cn("fg-line-wrap w-full", className)} data-line="">
      <svg
        ref={svgRef}
        className="fg-line"
        role="group"
        aria-label={ariaLabel}
        viewBox={`0 0 ${g.W} ${g.H}`}
        height={g.H}
      >
        <defs>
          <filter
            id={filterId}
            filterUnits="userSpaceOnUse"
            x={-40}
            y={-40}
            width={g.W + 80}
            height={g.H + 80}
          >
            <feGaussianBlur stdDeviation={7} />
          </filter>
        </defs>
        <g>{renderLayers(segments)}</g>
        {loop && loopPath && loopSegment ? (
          <g className="loop">
            {renderLayers([loopSegment])}
            <text
              className="loop-label"
              x={loopPath.labelX}
              y={loopPath.labelY}
              textAnchor="middle"
            >
              {loop.text}
            </text>
          </g>
        ) : null}
        <g>
          {steps.map((step, idx) =>
            renderNode(step, g.pts[idx], g.tall ? "side" : "under", "step"),
          )}
          {places.map((place, idx) =>
            renderNode(place, g.pl[idx], g.back ? "above" : "side", "place"),
          )}
          {g.ends.map((end, idx) => renderNode(after[idx], end, g.tall ? "side" : "under", "step"))}
        </g>
      </svg>
    </div>
  );
}

/** Compact branching route graphic used in project list rows. */
export function MiniRoute({
  places,
  failedIds = [],
}: {
  places: readonly string[];
  failedIds?: readonly string[];
}) {
  const count = Math.max(1, Math.min(places.length, 4));
  const h = 34;
  const ys = Array.from({ length: count }, (_, i) => h / 2 + (i - (count - 1) / 2) * 10);
  return (
    <svg
      className="fg-route shrink-0"
      width={132}
      height={h}
      viewBox={`0 0 132 ${h}`}
      aria-hidden="true"
    >
      {ys.map((y, i) => (
        <path key={i} pathLength={1} d={`M6 17H62C84 17 82 ${y} 104 ${y}H122`} />
      ))}
      <circle cx={6} cy={17} r={4} />
      {ys.map((y, i) => {
        const id = places[i];
        const off = id ? failedIds.includes(id) : false;
        return <circle key={i} className={off ? "off" : undefined} cx={124} cy={y} r={4} />;
      })}
    </svg>
  );
}
