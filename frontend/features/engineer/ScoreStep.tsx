// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { ReadinessReport } from "@/features/projects/types";
import { EngineerSays, ModelSelect, Problem, Section, Thinking } from "./parts";
import { problemText, type StreamState } from "./useEngineerStream";
import type { Plan } from "./types";

export function scoreTone(score: number): string {
  if (score >= 80) return "text-emerald-600 dark:text-emerald-400";
  return score >= 50 ? "text-amber-600 dark:text-amber-400" : "text-rose-600 dark:text-rose-400";
}

/** Where everything starts: the score, and what it is made of. Nothing can be asked or written before it exists. */
export function ScoreStep({
  projectId,
  plan,
  open,
  stream,
  saidBefore = plan?.wish ?? "",
  onStart,
  onReopen,
}: {
  projectId: string;
  plan: Plan | null;
  open: boolean;
  stream: StreamState;
  /** What the user said for the last plan, so nobody has to type it twice. */
  saidBefore?: string;
  onStart: (wish: string, endpointId: string | null) => void;
  onReopen: () => void;
}) {
  const queryClient = useQueryClient();
  const [wish, setWish] = useState(saidBefore);
  const [model, setModel] = useState("");
  const readiness = useQuery({
    queryKey: queryKeys.projects.readiness(projectId),
    queryFn: () => api.get<ReadinessReport>(`/projects/${projectId}/readiness`),
    retry: false,
  });
  const scan = useMutation({
    mutationFn: () => api.post(`/projects/${projectId}/scan`, undefined, { timeoutMs: 900_000 }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.projects.all }),
  });

  const report = readiness.data;
  const failing = (report?.checks ?? []).filter((c) => !c.passed && c.needed !== false);
  const score = plan?.readiness.score ?? report?.score;

  return (
    <Section
      number={1}
      title="How ready is it?"
      state={open ? "open" : "done"}
      summary={
        score === undefined ? null : (
          <>
            {score} out of 100 when this plan was made
            {plan?.wish ? <>. You said: “{plan.wish}”</> : null}
          </>
        )
      }
      onChange={onReopen}
    >
      {readiness.isPending ? (
        <p role="status" className="text-sm text-muted-foreground">
          Reading the score…
        </p>
      ) : null}
      {readiness.error ? <Problem text={problemText(readiness.error)} /> : null}
      {report && !report.indexed ? (
        <EngineerSays>
          <p>
            I have not read this project yet, so I cannot say anything about it. Let me go through
            its files first. That happens on your computer, through the ForgeOps agent.
          </p>
          <Button onClick={() => scan.mutate()} disabled={scan.isPending} data-testid="scan-first">
            {scan.isPending ? "Reading the project…" : "Read the project"}
          </Button>
        </EngineerSays>
      ) : null}
      {scan.error ? <Problem text={problemText(scan.error)} /> : null}

      {report?.indexed ? (
        <>
          <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
            <p className={`text-5xl font-semibold tabular-nums ${scoreTone(report.score)}`}>
              <span data-testid="plan-score">{report.score}</span>
              <span className="text-lg font-normal text-muted-foreground"> / 100</span>
            </p>
            <p className="max-w-prose pb-1 text-sm text-muted-foreground">
              {failing.length === 0
                ? `Nothing is missing in the ${report.evaluated_paths} files I read.`
                : `${failing.length} ${failing.length === 1 ? "thing is" : "things are"} missing or weak in the ${report.evaluated_paths} files I read.`}{" "}
              <Link
                href={`/readiness?project=${projectId}`}
                className="underline underline-offset-4 hover:text-foreground"
              >
                See each of them
              </Link>
            </p>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="plan-wish" className="block text-sm font-medium">
              Anything I should know before I ask?{" "}
              <span className="font-normal text-muted-foreground">(optional)</span>
            </label>
            <Textarea
              id="plan-wish"
              value={wish}
              maxLength={4000}
              rows={3}
              placeholder="For example: it has to run on AWS, 200 users at most, and it may cost 20 dollars a month."
              onChange={(event) => setWish(event.target.value)}
            />
          </div>
          <div className="max-w-md">
            <ModelSelect value={model} onChange={setModel} disabled={stream.running} />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button
              data-testid="start-plan"
              disabled={stream.running}
              onClick={() => onStart(wish, model || null)}
            >
              {plan ? "Plan it again" : "Plan the deployment"}
            </Button>
            <Button
              variant="outline"
              onClick={() => scan.mutate()}
              disabled={scan.isPending || stream.running}
            >
              {scan.isPending ? "Reading again…" : "Read the project again"}
            </Button>
          </div>
          <Thinking stream={stream} idle="Starting" />
        </>
      ) : null}
    </Section>
  );
}
