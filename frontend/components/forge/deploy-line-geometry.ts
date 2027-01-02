// SPDX-License-Identifier: Apache-2.0

export type LineStatus = "wait" | "run" | "ask" | "bad" | "done" | "off";

export interface LineNodeDef {
  id: string;
  name: string;
}

export interface LineNodeState {
  st: LineStatus;
  /** Real progress from 0 to 1, or 0 when progress is unknown (glows at node without fake fill). */
  p: number;
  sub?: string;
}

export interface LineLoopState {
  /** Node id where the repair loop starts (the stage that failed). */
  fromId: string;
  /** Node id where the repair loop returns. */
  toId: string;
  /** 0 while repairing with unknown progress, 1 when completed. */
  p: number;
  /** Short honest label above the loop. */
  text: string;
}

/** Light source emitted by the line: [x, y, strength, colour (0=hot, 1=bad, 2=cool)]. */
export type ForgeLight = [number, number, number, 0 | 1 | 2];

export const STATUS_WORDS: Record<LineStatus, string> = {
  off: "not included, press to add",
  wait: "not started",
  run: "working",
  ask: "waiting for you",
  bad: "failed",
  done: "done",
};

export interface Geometry {
  W: number;
  H: number;
  tall: boolean;
  pts: [number, number][];
  pl: [number, number][];
  split: [number, number];
  branch: (end: [number, number]) => string;
  /** What comes after the places, where their lines have met again. */
  ends: [number, number][];
  /** From a place to where the lines meet. Absent when nothing comes after the places, and on a narrow screen. */
  back?: (place: [number, number]) => string;
  /** From there, or from the one before it, to what comes after the places. */
  onward: (index: number) => string;
}

export interface LineShape {
  compact?: boolean;
  height?: number;
  /** How many steps come after the places. */
  after?: number;
  /** The most letters a place has in its name. Its room is kept free, so no name runs over the edge. */
  letters?: number;
  /** A repair goes over the places, which needs room above them. */
  loopOver?: boolean;
}

const LETTER = 6.9;
const EDGE = 56;

export function computeGeometry(
  width: number,
  stepCount: number,
  placeCount: number,
  { compact = false, height, after = 0, letters = 0, loopOver = false }: LineShape = {},
): Geometry {
  const W = Math.max(260, width || 800);
  const tall = W < 680;
  const later = placeCount > 0 ? after : 0;
  if (tall) {
    const gap = compact ? 34 : 50;
    const x = 30;
    const top = 30;
    const end = top + Math.max(0, stepCount - 1) * gap;
    const splitY = end + gap * 0.8;
    const pts: [number, number][] = Array.from({ length: stepCount }, (_, i) => [x, top + i * gap]);
    const pl: [number, number][] = Array.from({ length: placeCount }, (_, i) => [
      x + 34,
      splitY + gap * 0.55 + i * gap,
    ]);
    const bottom = pl.length ? pl[pl.length - 1][1] : splitY;
    const ends: [number, number][] = Array.from({ length: later }, (_, i) => [
      x,
      bottom + (i + 1) * gap,
    ]);
    return {
      W,
      H: (ends.at(-1)?.[1] ?? bottom) + 34,
      tall,
      pts,
      pl,
      split: [x, splitY],
      branch: ([a, b]) => `M${x} ${splitY}V${b - 14}Q${x} ${b} ${x + 14} ${b}H${a}`,
      ends,
      onward: (i) => `M${x} ${i === 0 ? splitY : ends[i - 1][1]}V${ends[i][1]}`,
    };
  }

  // A name stands beside its place, or above the line that goes on from it.
  const room = compact ? 44 : later > 0 ? 54 : 46;
  const spread = Math.max(placeCount - 1, 0);
  const head = loopOver ? 64 : 0;
  const H = (height ?? Math.max(compact ? 182 : 300, spread * room + (compact ? 96 : 110))) + head;
  const mid = (H + head) / 2;
  const gap = Math.min(compact ? 50 : 74, (H - head - 84) / Math.max(spread, 1));
  const left = 52;
  const name = letters * LETTER + 24;

  let last: number;
  let jx: number;
  let right: number;
  let joinX = 0;
  let nameEnd = 0;
  const firstEnd = W - EDGE - Math.max(0, later - 1) * 84;
  if (placeCount === 0) {
    last = W - 64;
    jx = last;
    right = W - 178;
  } else if (later === 0) {
    right = W - Math.max(178, name + 30);
    last = Math.min(stepCount > 1 ? W * 0.585 : W * 0.34, right - 130);
    jx = Math.min(last + W * 0.055, right - 80);
  } else {
    const rest = Math.max(120, firstEnd - left - name);
    last = left + rest * 0.5;
    jx = last + rest * 0.06;
    right = jx + rest * 0.2;
    nameEnd = right + name;
    joinX = nameEnd + rest * 0.17;
  }
  const pts: [number, number][] = Array.from({ length: stepCount }, (_, i) => [
    stepCount > 1 ? left + (last - left) * (i / (stepCount - 1)) : last,
    mid,
  ]);
  const pl: [number, number][] = Array.from({ length: placeCount }, (_, i) => [
    right,
    mid + (i - (placeCount - 1) / 2) * gap,
  ]);
  const ends: [number, number][] = Array.from({ length: later }, (_, i) => [
    firstEnd + i * 84,
    mid,
  ]);
  const cx = (jx + right) / 2;
  const back = (nameEnd + joinX) / 2;
  return {
    W,
    H,
    tall,
    pts,
    pl,
    split: [jx, mid],
    branch: ([a, b]) => `M${jx} ${mid}C${cx} ${mid} ${cx} ${b} ${a} ${b}`,
    ends,
    ...(later > 0
      ? {
          back: ([a, b]: [number, number]) =>
            `M${a} ${b}H${nameEnd}C${back} ${b} ${back} ${mid} ${joinX} ${mid}`,
        }
      : {}),
    onward: (i) => `M${i === 0 ? joinX : ends[i - 1][0]} ${mid}H${ends[i][0]}`,
  };
}

export function computeLoopPath(
  loop: LineLoopState | null,
  steps: readonly LineNodeDef[],
  g: Geometry,
  compact: boolean,
  after: readonly LineNodeDef[] = [],
): { d: string; labelX: number; labelY: number } | null {
  if (!loop || compact || g.tall) return null;
  const all = [...steps, ...after];
  const points = [...g.pts, ...g.ends];
  const fromIdx = all.findIndex((s) => s.id === loop.fromId);
  const toIdx = all.findIndex((s) => s.id === loop.toId);
  if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return null;
  const from = points[fromIdx];
  const to = points[toIdx];
  if (!from || !to) return null;
  // From behind the places it goes over all of them.
  const over = fromIdx >= steps.length ? Math.min(...g.pl.map(([, y]) => y)) - 48 : Infinity;
  const up = Math.min(from[1] - 74, over);
  const r = 20;
  const dir = from[0] > to[0] ? -1 : 1;
  const d = `M${from[0]} ${from[1]}V${up + r}Q${from[0]} ${up} ${from[0] + dir * r} ${up}H${to[0] - dir * r}Q${to[0]} ${up} ${to[0]} ${up + r}V${to[1]}`;
  return { d, labelX: (from[0] + to[0]) / 2, labelY: up - 14 };
}

/** Under which name the moving heat of a segment is kept beside the segment itself. */
export const seekOf = (id: string) => `${id} seeks`;

/**
 * Projects SVG user-space light positions into the enclosing `.stage` container's CSS pixel space
 * using getBoundingClientRect so lights and sparks stay locked to the line across layouts.
 */
export function measureLightsAgainstStage(
  svg: SVGSVGElement | null,
  box: HTMLElement | null,
  g: Geometry,
  steps: readonly LineNodeDef[],
  places: readonly LineNodeDef[],
  states: Readonly<Record<string, LineNodeState>>,
  loop: LineLoopState | null,
  segMap: Readonly<Record<string, SVGPathElement | null>>,
): ForgeLight[] {
  const stageEl = (box?.closest(".stage") as HTMLElement | null) ?? box;
  const svgRect = svg?.getBoundingClientRect();
  const stageRect = stageEl?.getBoundingClientRect();
  const scaleX = svgRect && svgRect.width > 0 && g.W > 0 ? svgRect.width / g.W : 1;
  const scaleY = svgRect && svgRect.height > 0 && g.H > 0 ? svgRect.height / g.H : 1;
  const ox = svgRect && stageRect ? svgRect.left - stageRect.left : 0;
  const oy = svgRect && stageRect ? svgRect.top - stageRect.top : 0;

  const toStage = (x: number, y: number): [number, number] => [ox + x * scaleX, oy + y * scaleY];
  const out: ForgeLight[] = [];

  // Where the heat of a step without a figure is right now. The stylesheet moves it, so it is asked where it has got to.
  const seeking = (id: string): number => {
    const heat = segMap[seekOf(id)];
    if (!heat) return 0;
    const offset = Number.parseFloat(getComputedStyle(heat).strokeDashoffset);
    return Number.isFinite(offset) ? Math.max(0, Math.min(1, 0.09 - offset)) : 0;
  };
  // The light of moving heat rises and falls with its way. Switched on and off it would flicker.
  const pushPoint = (id: string, p: number, strength = 1) => {
    const path = segMap[id];
    if (!path || typeof path.getTotalLength !== "function") return;
    const len = path.getTotalLength();
    const pt = path.getPointAtLength(len * Math.max(0, Math.min(1, p)));
    const [sx, sy] = toStage(pt.x, pt.y);
    out.push([sx, sy, strength, 0]);
  };

  steps.forEach((step, idx) => {
    const st = states[step.id];
    const pt = g.pts[idx];
    if (!st || !pt) return;
    if (st.st === "run") {
      if (st.p > 0.01) pushPoint(step.id, st.p);
      else {
        const [sx, sy] = toStage(pt[0], pt[1]);
        out.push([sx, sy, 0.7, 0]);
        const far = seeking(step.id);
        if (far > 0.02 && far < 0.99) pushPoint(step.id, far, Math.sin(Math.PI * far));
      }
    } else if (st.st === "bad") {
      const [sx, sy] = toStage(pt[0], pt[1]);
      out.push([sx, sy, 0.85, 1]);
    } else if (st.st === "ask") {
      const [sx, sy] = toStage(pt[0], pt[1]);
      out.push([sx, sy, 0.65, 2]);
    }
  });

  places.forEach((place, idx) => {
    const st = states[place.id];
    const pt = g.pl[idx];
    if (!st || !pt) return;
    if (st.st === "run") {
      if (st.p > 0.01) pushPoint(place.id, st.p);
      else {
        const [sx, sy] = toStage(pt[0], pt[1]);
        out.push([sx, sy, 0.7, 0]);
        const far = seeking(place.id);
        if (far > 0.02 && far < 0.99) pushPoint(place.id, far, Math.sin(Math.PI * far));
      }
    } else if (st.st === "bad") {
      const [sx, sy] = toStage(pt[0], pt[1]);
      out.push([sx, sy, 0.85, 1]);
    } else if (st.st === "ask") {
      const [sx, sy] = toStage(pt[0], pt[1]);
      out.push([sx, sy, 0.65, 2]);
    }
  });

  if (loop && loop.p > 0 && loop.p < 1) {
    pushPoint("__loop__", loop.p);
  }
  return out;
}
