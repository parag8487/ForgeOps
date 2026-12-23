// SPDX-License-Identifier: Apache-2.0
"use client";

import { type ReactNode, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Wrench } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { EngineerSays, Seen, Thinking } from "./parts";
import { isDiagnosis, type Diagnosis, type Improvement, type Plan } from "./types";
import { useEngineerStream } from "./useEngineerStream";
import { useWriting, WritingView } from "./WriteStep";

export type FailureSource =
  { deployment_id: string } | { autonomous_run_id: string } | { incident_id: string };

const SURE: Record<string, string> = {
  certain: "I am certain.",
  likely: "That is the likely cause.",
  guess: "This is a guess; the output does not prove it.",
};

/** The newest entry of a plan's history, when it is the diagnosis of this very failure. */
function diagnosisOf(plan: Plan | undefined, source: FailureSource): Diagnosis | undefined {
  const last: Diagnosis | Improvement | undefined = plan?.history.at(-1);
  if (!last || !isDiagnosis(last)) return undefined;
  const about: Record<string, string | undefined> = last.source ?? {};
  return Object.entries(source).every(([what, id]) => about[what] === id) ? last : undefined;
}

/**
 * What happens after a failure, the same way wherever it failed: the engineer reads the exact output next to the whole
 * project, says what caused it, corrects only the files that caused it, and the step runs again.
 */
export function EngineerFix({
  projectId,
  source,
  onRetry,
  onPlan,
  retryLabel = "Run it again",
  before,
}: {
  projectId: string;
  source: FailureSource;
  /** What is known already, shown until there is a diagnosis to show. */
  before?: ReactNode;
  onRetry?: () => void;
  onPlan?: (plan: Plan) => void;
  retryLabel?: string;
}) {
  const stream = useEngineerStream();
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState<Plan | null>(null);
  // What was found out before a reload is still true, and asking the model again would cost the user another request.
  const plans = useQuery({
    queryKey: queryKeys.plans.list(projectId),
    queryFn: () => api.get<{ plans: Plan[] }>(`/projects/${projectId}/plans?limit=1`),
  });
  const plan = asked ?? plans.data?.plans.find((one) => diagnosisOf(one, source) !== undefined);
  const found = diagnosisOf(plan, source);

  const diagnose = async () => {
    const done = await stream.run(`/projects/${projectId}/fix`, source);
    if (!done) return;
    const next = done.plan as Plan;
    setAsked(next);
    onPlan?.(next);
    await queryClient.invalidateQueries({ queryKey: queryKeys.plans.all });
    // The incident about this failure keeps the conclusion too.
    await queryClient.invalidateQueries({ queryKey: ["incident"] });
    await queryClient.invalidateQueries({ queryKey: ["incidents"] });
  };

  return (
    <div className="space-y-4" data-testid="engineer-fix">
      {!found && !stream.running ? (
        <>
          {before}
          <Button data-testid="diagnose" onClick={() => void diagnose()}>
            <Wrench /> Find out why
          </Button>
        </>
      ) : null}
      <Thinking stream={stream} idle="Reading the exact error" />
      {found && plan && !stream.running ? (
        <>
          <Found diagnosis={found} />
          {found.changes.length > 0 ? (
            <Correction
              key={found.at}
              plan={plan}
              diagnosis={found}
              onRetry={onRetry}
              onAgain={() => void diagnose()}
              retryLabel={retryLabel}
            />
          ) : (
            <div className="flex flex-wrap gap-2">
              {onRetry ? (
                <Button data-testid="retry-step" onClick={onRetry}>
                  I have done that. {retryLabel}
                </Button>
              ) : null}
              <LookAgain onClick={() => void diagnose()} />
            </div>
          )}
        </>
      ) : null}
    </div>
  );
}

const LookAgain = ({ onClick }: { onClick: () => void }) => (
  <Button variant="ghost" onClick={onClick}>
    Look again
  </Button>
);

function Found({ diagnosis }: { diagnosis: Diagnosis }) {
  return (
    <EngineerSays tone="warning">
      <p className="font-medium">{diagnosis.what_happened}</p>
      <p>
        {diagnosis.cause}{" "}
        <span className="text-muted-foreground">{SURE[diagnosis.sure] ?? ""}</span>
      </p>
      {diagnosis.log_quote ? (
        <pre className="overflow-x-auto whitespace-pre-wrap rounded-md bg-muted p-3 font-mono text-xs">
          {diagnosis.log_quote}
        </pre>
      ) : null}
      <Seen evidence={diagnosis.evidence} />
      {diagnosis.user_must.length > 0 ? (
        <div>
          <p className="font-medium">Only you can do this:</p>
          <ol className="mt-1 list-decimal space-y-1 pl-5">
            {diagnosis.user_must.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        </div>
      ) : null}
      {diagnosis.changes.length > 0 ? (
        <div>
          <p className="font-medium">I would change:</p>
          <ul className="mt-1 space-y-1">
            {diagnosis.changes.map((change) => (
              <li key={change.path}>
                <code className="text-xs font-semibold">{change.path}</code>{" "}
                <span className="text-muted-foreground">{change.why}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </EngineerSays>
  );
}

function Correction({
  plan,
  diagnosis,
  onRetry,
  onAgain,
  retryLabel,
}: {
  plan: Plan;
  diagnosis: Diagnosis;
  onRetry?: () => void;
  onAgain: () => void;
  retryLabel: string;
}) {
  // Without a correction, the run this plan remembers is the one that wrote the files that failed.
  const written = diagnosis.corrected_by ?? null;
  const writing = useWriting(
    { ...plan, stage: written ? "generated" : plan.stage, generation_run_id: written },
    () => undefined,
  );
  const started = writing.stream.running || writing.result !== null || written !== null;
  return (
    <div className="space-y-4">
      {!started ? (
        <div className="flex flex-wrap gap-2">
          <Button data-testid="correct-files" onClick={() => void writing.write(true)}>
            Correct {diagnosis.changes.length === 1 ? "this file" : "these files"}
          </Button>
          <LookAgain onClick={onAgain} />
        </div>
      ) : null}
      <WritingView writing={writing} />
      {writing.inPlace && onRetry ? (
        <Button data-testid="retry-step" onClick={onRetry}>
          {retryLabel}
        </Button>
      ) : null}
    </div>
  );
}
