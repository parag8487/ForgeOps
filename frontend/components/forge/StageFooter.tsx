// SPDX-License-Identifier: Apache-2.0
"use client";

import type { LineStatus } from "./DeployLine";

export interface StageDash {
  id: string;
  label: string;
  status: LineStatus;
}

/**
 * The small footer under the pipeline stage: short dashes, arrow step hints, A approve, and
 * done / total · pct%. Intentionally has no pause/Space control because runs cannot be paused.
 */
export function StageFooter({
  dashes,
  selectedId,
  onSelect,
  onStep,
  onNow,
  canApprove,
  onApprove,
}: {
  dashes: readonly StageDash[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onStep: (delta: -1 | 1) => void;
  /** Back from an earlier step to the one the run is at. */
  onNow?: () => void;
  canApprove: boolean;
  onApprove?: () => void;
}) {
  const total = dashes.length;
  const doneCount = dashes.filter((d) => d.status === "done").length;
  const pct = total > 0 ? Math.round((doneCount / total) * 100) : 0;
  const selectedIndex = selectedId ? dashes.findIndex((d) => d.id === selectedId) : -1;
  const canPrev = total > 0 && (selectedIndex === -1 ? total > 0 : selectedIndex > 0);
  const canNext = total > 0 && (selectedIndex === -1 ? total > 0 : selectedIndex < total - 1);

  return (
    <div className="fg-stage-foot">
      <div className="fg-dashes" role="group" aria-label="Go to a step">
        {dashes.map((dash) => {
          const isHere = dash.id === selectedId;
          return (
            <button
              key={dash.id}
              type="button"
              data-tip={dash.label}
              aria-label={`Go to ${dash.label}`}
              aria-pressed={isHere}
              className={`${dash.status}${isHere ? " here" : ""}`}
              onClick={() => onSelect(dash.id)}
            />
          );
        })}
      </div>
      <div className="fg-keys">
        <button
          type="button"
          aria-label="One step back"
          disabled={!canPrev}
          onClick={() => onStep(-1)}
        >
          <kbd>←</kbd>
        </button>
        <button type="button" disabled={!canNext} onClick={() => onStep(1)}>
          <kbd>→</kbd>
          <span>step</span>
        </button>
        <button type="button" disabled={!canApprove || !onApprove} onClick={onApprove}>
          <kbd>A</kbd>
          <span>approve</span>
        </button>
      </div>
      {selectedId && onNow ? (
        <button type="button" className="fg-to-now" onClick={onNow}>
          Back to now
        </button>
      ) : null}
      <span
        className={`fg-mono whitespace-nowrap${selectedId && onNow ? "" : " ml-auto"}`}
        data-testid="stage-progress-count"
      >
        {doneCount} / {total} · {pct}%
      </span>
    </div>
  );
}
