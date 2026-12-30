// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import {
  STATUS_WORDS,
  computeGeometry,
  computeLoopPath,
  measureLightsAgainstStage,
  type ForgeLight,
  type LineLoopState,
  type LineNodeDef,
  type LineNodeState,
  type LineStatus,
} from "./deploy-line-geometry";

export type { ForgeLight, LineLoopState, LineNodeDef, LineNodeState, LineStatus };

/**
 * The flat deployment line: one trunk through the stages that splits to the places it delivers to.
 * Shared across Dashboard (compact), Deploy (interactive on paper), and Pipeline (full on stage).
 */
export function DeployLine({
  steps,
  places,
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

  const g = useMemo(
    () => computeGeometry(width, steps.length, places.length, compact, height),
    [width, steps.length, places.length, compact, height],
  );

  // Track previous statuses inside an effect and add the cooling animation class on run -> done.
  useEffect(() => {
    const ids = [...steps.map((s) => s.id), ...places.map((p) => p.id)];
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
  }, [steps, places, states]);

  useEffect(() => {
    if (!onLightsRef) return;
    onLightsRef.current = () =>
      measureLightsAgainstStage(
        svgRef.current,
        boxRef.current,
        g,
        steps,
        places,
        states,
        loop,
        segRefs.current,
      );
  }, [onLightsRef, steps, places, states, loop, g]);

  const loopPath = useMemo(
    () => computeLoopPath(loop, steps, g, compact),
    [loop, steps, g, compact],
  );

  const canPick = (id: string) =>
    Boolean(onPick) && (!interactiveIds || interactiveIds.includes(id));

  const renderSegment = (id: string, d: string, st: LineStatus, p: number) => {
    const hot = st === "run" && p > 0.01;
    const visible = st === "done" || p > 0.01;
    const seeking = st === "run" && !hot;
    const a = Math.max(0, p - 0.16);
    const headDash = `0 ${a} ${Math.max(0.01, p - a)} 2`;
    return (
      <g key={`seg-${id}`}>
        <path
          ref={(el) => {
            segRefs.current[id] = el;
          }}
          d={d}
          pathLength={1}
          className={cn("ln-base", st === "off" && "ghost")}
        />
        <path
          d={d}
          pathLength={1}
          filter={`url(#${filterId})`}
          className={cn("ln-glow", hot && "on")}
          strokeDasharray={hot ? headDash : "0 2"}
        />
        {seeking ? (
          <>
            <path d={d} pathLength={1} filter={`url(#${filterId})`} className="ln-seek glow" />
            <path d={d} pathLength={1} className="ln-seek" />
            <path d={d} pathLength={1} className="ln-seek core" />
          </>
        ) : null}
        {visible ? (
          <path
            ref={(el) => {
              heatRefs.current[id] = el;
            }}
            d={d}
            pathLength={1}
            className={cn("ln-heat", hot && "hot")}
            strokeDasharray={st === "done" ? "none" : `${p} 2`}
          />
        ) : null}
        <path
          d={d}
          pathLength={1}
          className={cn("ln-core", hot && "on")}
          strokeDasharray={hot ? headDash : "0 2"}
        />
      </g>
    );
  };

  const renderNode = (
    node: LineNodeDef,
    pt: [number, number],
    where: "under" | "side",
    kind: "step" | "place",
  ) => {
    const info = states[node.id] ?? { st: "wait" as LineStatus, p: 0 };
    const interactive = canPick(node.id);
    const side = where === "side";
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
          y={side ? (sub ? -1 : 4.5) : k + 26}
          textAnchor={side ? "start" : "middle"}
        >
          {node.name}
        </text>
        {!compact && sub ? (
          <text
            className="sub"
            x={side ? k + 14 : 0}
            y={side ? 15 : k + 44}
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
        <g>
          {steps.map((step, idx) => {
            const from = g.pts[idx];
            const to = g.pts[idx + 1] ?? (places.length > 0 ? g.split : from);
            const info = states[step.id] ?? { st: "wait", p: 0 };
            return renderSegment(
              step.id,
              `M${from[0]} ${from[1]}L${to[0]} ${to[1]}`,
              info.st,
              info.p,
            );
          })}
          {places.map((place, idx) => {
            const info = states[place.id] ?? { st: "wait", p: 0 };
            return renderSegment(place.id, g.branch(g.pl[idx]), info.st, info.p);
          })}
          {loop && loopPath ? (
            <g className="loop">
              {renderSegment("__loop__", loopPath.d, loop.p >= 1 ? "done" : "run", loop.p)}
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
        </g>
        <g>
          {steps.map((step, idx) =>
            renderNode(step, g.pts[idx], g.tall ? "side" : "under", "step"),
          )}
          {places.map((place, idx) => renderNode(place, g.pl[idx], "side", "place"))}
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
