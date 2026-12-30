// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useRef, useState } from "react";
import { useAnswers, type Answer } from "./answers";

const HEIGHT = 200;
/** Two measurements further apart than this have nothing between them that anybody knows. */
const GAP = 12 * 60 * 1000;

const HOURS = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

function scaleOf(highest: number): { top: number; middle: number } {
  const step =
    highest > 2000
      ? 1000
      : highest > 1000
        ? 500
        : highest > 400
          ? 200
          : highest > 100
            ? 50
            : highest > 40
              ? 20
              : 10;
  const top = Math.max(step, Math.ceil((highest * 1.08) / step) * step);
  return { top, middle: Math.round(top / 2 / step) * step || top / 2 };
}

/** The curve through the measurements, in pieces where nobody measured. */
export function piecesOf(
  answers: readonly Answer[],
  x: (at: number) => number,
  y: (ms: number) => number,
): { line: string; area: string }[] {
  const pieces: Answer[][] = [];
  for (const one of answers) {
    const last = pieces.at(-1);
    if (one.ms === null) pieces.push([]);
    else if (last?.length && one.at - last[last.length - 1].at <= GAP) last.push(one);
    else pieces.push([one]);
  }
  return pieces
    .filter((piece) => piece.length > 0)
    .map((piece) => {
      const points = piece.map((one) => [x(one.at), y(one.ms ?? 0)] as const);
      // A single one is drawn as a short stroke, or it would be invisible.
      if (points.length === 1) points.push([points[0][0] + 3, points[0][1]]);
      const line = points
        .map(([a, b], i) => {
          if (i === 0) return `M${a} ${b}`;
          const [c, d] = points[i - 1];
          return `C${(a + c) / 2} ${d} ${(a + c) / 2} ${b} ${a} ${b}`;
        })
        .join("");
      return {
        line,
        area: `${line}L${points[points.length - 1][0]} ${HEIGHT}L${points[0][0]} ${HEIGHT}Z`,
      };
    });
}

/** How fast a place answered over the last day, as far as this browser has measured it. */
export function AnswerChart({ address, name }: { address: string; name: string }) {
  const answers = useAnswers(address);
  const box = useRef<SVGSVGElement | null>(null);
  const [pointed, setPointed] = useState<number | null>(null);

  const drawn = useMemo(() => {
    const known = answers.filter((one) => one.ms !== null);
    if (known.length === 0) return null;
    const to = answers[answers.length - 1].at;
    const from = Math.min(answers[0].at, to - 60_000);
    const { top, middle } = scaleOf(Math.max(...known.map((one) => one.ms ?? 0)));
    const x = (at: number) => ((at - from) / (to - from)) * 1000;
    const y = (ms: number) => HEIGHT - (ms / top) * HEIGHT;
    return { known, from, to, top, middle, x, y, pieces: piecesOf(answers, x, y) };
  }, [answers]);

  if (!drawn) {
    return (
      <p className="text-ink-2" data-testid="answers-none">
        {answers.length > 0 ? `${name} does not answer this browser.` : `Asking ${name}…`}
      </p>
    );
  }
  const { known, from, to, top, middle, x, y, pieces } = drawn;
  const last = known[known.length - 1];
  const at = pointed === null ? null : known[pointed];
  return (
    <div className="fg-chart" data-testid="answer-chart">
      <div
        className="fg-plot"
        onPointerMove={(event) => {
          const r = box.current?.getBoundingClientRect();
          if (!r || r.width === 0) return;
          const wanted = from + ((event.clientX - r.left) / r.width) * (to - from);
          let best = 0;
          known.forEach((one, i) => {
            if (Math.abs(one.at - wanted) < Math.abs(known[best].at - wanted)) best = i;
          });
          setPointed(best);
        }}
        onPointerLeave={() => setPointed(null)}
      >
        <span className="fg-gridline" style={{ top: 0 }}>
          <b>{top} ms</b>
        </span>
        <span className="fg-gridline" style={{ top: `${(1 - middle / top) * 100}%` }}>
          <b>{middle}</b>
        </span>
        <svg
          ref={box}
          viewBox={`0 0 1000 ${HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`How fast ${name} answered since ${HOURS.format(from)}: now ${last.ms} milliseconds, at most ${Math.max(...known.map((one) => one.ms ?? 0))}`}
        >
          {pieces.map((piece, i) => (
            <path key={`a${i}`} className="area" d={piece.area} />
          ))}
          {pieces.map((piece, i) => (
            <path key={`l${i}`} className="curve" pathLength={1} d={piece.line} />
          ))}
        </svg>
        {at ? (
          <div
            className={`fg-cross${x(at.at) > 700 ? " flip" : ""}`}
            style={{ left: `${x(at.at) / 10}%` }}
          >
            <i style={{ top: `${(y(at.ms ?? 0) / HEIGHT) * 100}%` }} />
            <b>
              {at.ms} ms, {HOURS.format(at.at)}
            </b>
          </div>
        ) : null}
      </div>
      <div className="fg-axis">
        <span>{HOURS.format(from)}</span>
        <span>{HOURS.format((from + to) / 2)}</span>
        <span>Now</span>
      </div>
      {to - from < 15 * 60_000 ? (
        <p className="mt-3 text-sm text-ink-2">
          It has only begun to measure, and goes on while you look at this project.
        </p>
      ) : null}
    </div>
  );
}

/** The same, small, for a row of a list. Nothing is drawn where nothing was measured. */
export function AnswerSpark({ address }: { address: string | null }) {
  const answers = useAnswers(address).filter((one) => one.ms !== null);
  if (answers.length < 2) return null;
  const from = answers[0].at;
  const span = Math.max(1, answers[answers.length - 1].at - from);
  const highest = Math.max(...answers.map((one) => one.ms ?? 0));
  const d = answers
    .map(
      (one, i) =>
        `${i ? "L" : "M"}${((one.at - from) / span) * 110} ${28 - ((one.ms ?? 0) / highest) * 26}`,
    )
    .join("");
  return (
    <svg
      className="fg-spark"
      viewBox="0 0 110 30"
      role="img"
      aria-label={`Answered in ${answers[answers.length - 1].ms} milliseconds last`}
    >
      <path d={d} />
    </svg>
  );
}
