// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { ExternalLink } from "lucide-react";
import {
  formatElapsedTime,
  stageLinks,
  stageTitle,
  type AutonomousRunPublicResponse,
  type PlannedStep,
} from "./run-types";

const WORDS: Record<string, string> = {
  pending: "Has its turn later",
  waiting: "Waits",
  running: "Working on it",
  cancelling: "Stopping",
  succeeded: "Done",
  failed: "Failed",
  cancelled: "Stopped",
  skipped: "Not done",
  rolled_back: "Taken back",
};

/** The step a run is at: the one that works, else the one that failed, else the last that has begun. */
export function stepNow(run: AutonomousRunPublicResponse): string | null {
  const stages = [...run.stages].sort((a, b) => a.position - b.position);
  return (
    (
      stages.find((one) => one.status === "running" || one.status === "cancelling") ??
      stages.find((one) => one.status === "failed") ??
      stages.filter((one) => one.status !== "pending").at(-1) ??
      stages[0]
    )?.stage_name ?? null
  );
}

function plannedOf(stageName: string, steps: readonly PlannedStep[]): PlannedStep | undefined {
  const number = /^deliver_(\d+)$/.exec(stageName);
  if (number) return steps[Number(number[1]) - 1];
  if (stageName === "github_release") return steps.find((one) => one.kind === "github");
  if (stageName === "vercel_deploy") return steps.find((one) => one.kind === "vercel");
  return undefined;
}

/** One step of a run: what happens in it, how it went, and what it left behind. */
export function StepDetail({
  run,
  stageName,
  now,
}: {
  run: AutonomousRunPublicResponse;
  stageName: string;
  now: number;
}) {
  const steps = run.configuration?.plan_steps ?? [];
  const stage = run.stages.find((one) => one.stage_name === stageName);
  if (!stage) return null;
  const planned = plannedOf(stageName, steps);
  const gate = run.gates?.find((one) => one.id === stage.gate_id);
  const place = run.places?.find((one) => one.stage === stageName);
  const files =
    stage.gate_id === "G2" || stageName === "G2_artifact"
      ? [...new Set(steps.flatMap((one) => one.files ?? []))]
      : (planned?.files ?? []);
  const links = [
    ...(place?.links ?? []).map((one) => ({ href: one.url, label: one.label })),
    ...stageLinks(stage),
  ].filter((one, i, all) => all.findIndex((other) => other.href === one.href) === i);
  const about = planned?.what_happens || (gate ? `${gate.what}.` : "");
  const took = formatElapsedTime(stage.started_at, stage.completed_at, now);
  return (
    <section
      // Another step, or another state of it, is something new to read.
      key={`${stageName}-${stage.status}`}
      className="fg-detail fg-reveal"
      data-testid="step-detail"
      aria-label={stageTitle(stageName, steps)}
    >
      <h2>{stageTitle(stageName, steps)}</h2>
      {about ? <p>{about}</p> : null}
      <dl className="fg-lined">
        <dt>State</dt>
        <dd>
          {WORDS[stage.status] ?? stage.status}
          {gate?.note ? `. ${gate.note}` : ""}
        </dd>
        {took ? (
          <>
            <dt>{stage.completed_at ? "Took" : "For"}</dt>
            <dd className="tabular-nums">{took}</dd>
          </>
        ) : null}
        {files.length > 0 ? (
          <>
            <dt>{files.length === 1 ? "File" : "Files"}</dt>
            <dd>
              {files.map((file) => (
                <code key={file} className="mr-3 inline-block">
                  {file}
                </code>
              ))}
            </dd>
          </>
        ) : null}
        {links.length > 0 ? (
          <>
            <dt>Where</dt>
            <dd className="flex flex-wrap gap-x-4 gap-y-1">
              {links.map((link) => (
                <a
                  key={link.href}
                  href={link.href}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex min-w-0 items-center gap-1 break-all font-medium underline underline-offset-4"
                >
                  {link.label} <ExternalLink className="size-3.5 shrink-0" aria-hidden />
                </a>
              ))}
            </dd>
          </>
        ) : null}
      </dl>
      {stage.error_message ? (
        <pre className="fg-code mt-5 max-h-64 text-bad">{stage.error_message.slice(0, 1200)}</pre>
      ) : null}
    </section>
  );
}

/** The end of a run is what it brought about. */
export function ItIsThere({
  run,
  projectId,
}: {
  run: AutonomousRunPublicResponse;
  projectId: string;
}) {
  const places = run.places ?? [];
  const online = places.some((one) => one.state === "online");
  const took = formatElapsedTime(run.started_at, run.completed_at);
  return (
    <section className="fg-detail fg-reveal" data-testid="run-finished" aria-label="The result">
      <h2>{online ? "It's live" : places.length > 0 ? "It's delivered" : "It's done"}</h2>
      {took ? <p>It took {took}.</p> : null}
      <dl className="fg-lined">
        {places.map((place) => (
          <div key={place.stage} className="contents">
            <dt>{place.place}</dt>
            <dd>
              {place.links.length === 0
                ? "Done"
                : place.links.map((link) => (
                    <a
                      key={link.url}
                      href={link.url}
                      target="_blank"
                      rel="noreferrer"
                      className="mr-4 break-all font-medium underline underline-offset-4"
                    >
                      {link.label}
                    </a>
                  ))}
            </dd>
          </div>
        ))}
      </dl>
      <Link href={`/projects/${projectId}`} className="fg-quiet-link mt-5 inline-block text-ink">
        Open the project
      </Link>
    </section>
  );
}
