// SPDX-License-Identifier: Apache-2.0
"use client";

import { Button } from "@/components/ui/button";
import { Facts, More, PageHead, Section } from "@/components/ui/page";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api, ApiProblemError } from "@/lib/api";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";

/** Mirrors `FindingResponse` in `backend/src/analysis/routes.py`. */
interface Finding {
  stage: string;
  severity: string;
  code: string;
  message: string;
  resource: string | null;
}

/** Mirrors `BlastRadiusResponse`. */
interface BlastRadius {
  score: number;
  destructive_count: number;
  affected_resources: number;
  stateful_deletions: string[];
  verdict: string;
}

/** Mirrors `PlanAnalysisResponse`. */
interface PlanAnalysis {
  findings: Finding[];
  blast_radius: BlastRadius | null;
  verdict: string;
  approval_decision: string | null;
}

/**
 * What each verdict means. The vocabulary comes from the analyzer, not from this file.
 *
 * `fatal` and `block` are genuinely different: fatal means a stage refused to analyse the document at
 * all (it did not parse, or its schema is wrong), block means it analysed fine and the blast radius is
 * too wide. Rendering both as red would tell an operator to narrow a plan the analyzer never read.
 */
const VERDICT_MEANING: Record<string, string> = {
  allow: "Nothing in this plan exceeds the thresholds. It would pass the blast-radius stage.",
  require_approval:
    "Within limits, but wide enough that the approval gate would hold it for a human decision rather than auto-approving.",
  block:
    "Too wide to apply. The chokepoint would refuse this rather than queue it, because the cost of getting a change this size wrong is not recoverable by retrying.",
  fatal:
    "A stage refused the document itself — it did not parse, or its schema is not a plan. Nothing was analysed, so there is no blast radius to report.",
};

const EXAMPLE_PLAN = `{
  "format_version": "1.2",
  "resource_changes": [
    {
      "address": "aws_s3_bucket.assets",
      "type": "aws_s3_bucket",
      "change": { "actions": ["create"] }
    }
  ]
}
`;

/**
 * Analyse an OpenTofu/Terraform plan — `POST /api/v1/analysis/plan`, which had no screen.
 *
 * This was Phase 0 §0.7 and Phase 1 §1.5 work, and it is the same Semantic Plan Analyzer the
 * governance chokepoint runs as its blast-radius stage. That is the value of a standalone screen: it
 * lets an operator ask "what would the chokepoint say about this?" BEFORE submitting a change, rather
 * than discovering it as a `blast-radius-blocked` refusal at the end of a generation run.
 *
 * It analyses only. Nothing is stored, no change set is created, and no policy is evaluated — so a
 * verdict here is a prediction about the blast-radius stage, not an authorisation. The panel says that,
 * because a screen that returns "allow" and is mistaken for a green light to apply would be worse than
 * no screen.
 */
export default function PlanAnalysisPage() {
  const [planText, setPlanText] = useState(EXAMPLE_PLAN);

  const analyse = useMutation({
    mutationFn: () => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(planText);
      } catch (cause) {
        throw new Error(
          `That is not valid JSON: ${cause instanceof Error ? cause.message : "unparseable"}`,
        );
      }
      return api.post<PlanAnalysis>("/analysis/plan", { plan: parsed });
    },
  });

  return (
    <div className="fg-page">
      <PageHead title="Plan analysis">
        Paste the plan of an OpenTofu or Terraform run to see how much it touches and what is
        dangerous.
      </PageHead>

      <form
        className="space-y-5"
        onSubmit={(event) => {
          event.preventDefault();
          analyse.mutate();
        }}
      >
        <div>
          <label htmlFor="plan-json" className="fg-label">
            Plan JSON
          </label>
          <textarea
            id="plan-json"
            value={planText}
            onChange={(event) => setPlanText(event.target.value)}
            rows={14}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            data-testid="plan-json"
            className="fg-field font-mono"
          />
          <p className="mt-1.5 max-w-[65ch] text-xs text-ink-2">
            Output of <code className="fg-mono">tofu show -json tfplan</code>. Replace the example
            with your own plan.
          </p>
        </div>

        <Button type="submit" disabled={analyse.isPending} data-testid="analyse-plan">
          {analyse.isPending ? "Analysing…" : "Analyse"}
        </Button>

        {analyse.error && !(analyse.error instanceof ApiProblemError) ? (
          <p role="alert" data-testid="plan-local-error" className="text-sm text-destructive">
            {analyse.error instanceof Error ? analyse.error.message : "The analysis could not run."}
          </p>
        ) : null}

        {analyse.error instanceof ApiProblemError ? (
          <GovernanceRefusal error={analyse.error} action="analyse this plan" />
        ) : null}
      </form>

      {analyse.data ? (
        <div className="mt-10" data-testid="plan-result">
          <Section
            title={
              <>
                Verdict: <span data-testid="plan-verdict">{analyse.data.verdict}</span>
              </>
            }
          >
            <div className="space-y-2">
              <p className="max-w-[65ch] text-sm text-ink-2">
                {VERDICT_MEANING[analyse.data.verdict] ??
                  "This verdict has no description here, so only the analyzer's own value is shown."}
              </p>
              {analyse.data.approval_decision ? (
                <p className="text-xs text-ink-2">
                  Approval gate decision:{" "}
                  <code className="fg-mono">{analyse.data.approval_decision}</code>
                </p>
              ) : null}
            </div>
          </Section>

          {analyse.data.blast_radius ? (
            <Section title="Blast radius">
              <Facts
                items={[
                  {
                    label: "Score",
                    value: <span data-testid="blast-score">{analyse.data.blast_radius.score}</span>,
                  },
                  {
                    label: "Resources affected",
                    value: analyse.data.blast_radius.affected_resources,
                  },
                  {
                    label: "Destructive actions",
                    value: analyse.data.blast_radius.destructive_count,
                  },
                  { label: "Stage verdict", value: analyse.data.blast_radius.verdict },
                ]}
              />

              {analyse.data.blast_radius.stateful_deletions.length > 0 ? (
                <div className="pt-2">
                  <p className="text-xs font-medium text-bad">Stateful deletions</p>
                  <p className="mt-0.5 max-w-[65ch] text-xs text-ink-2">
                    Deleting a stateless resource is recoverable by re-creating it; deleting one
                    that holds state is not, so the analyzer weights them separately and names them.
                  </p>
                  <ul className="mt-1 list-disc space-y-0.5 pl-5 fg-mono text-ink">
                    {analyse.data.blast_radius.stateful_deletions.map((resource) => (
                      <li key={resource}>{resource}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </Section>
          ) : (
            <p className="max-w-[65ch] border-t border-rule pt-6 text-sm text-ink-2">
              No blast radius was computed. An earlier stage refused the document, so there was
              nothing to score. See the findings below.
            </p>
          )}

          <Section title="Findings">
            {analyse.data.findings.length === 0 ? (
              <p className="text-sm text-ink-2">
                None. Every stage accepted the plan without comment.
              </p>
            ) : (
              <ul className="fg-rows" data-testid="plan-findings">
                {analyse.data.findings.map((finding) => (
                  <li
                    key={`${finding.stage}:${finding.code}:${finding.resource ?? ""}`}
                    className="py-3.5 text-sm"
                  >
                    <p className="font-medium">
                      <span className="text-xs uppercase">{finding.severity}</span>{" "}
                      <code className="fg-mono">{finding.code}</code>
                      <span className="ml-2 text-xs font-normal text-ink-2">
                        from {finding.stage}
                      </span>
                    </p>
                    <p className="mt-0.5 max-w-[65ch] text-ink-2">{finding.message}</p>
                    {finding.resource ? (
                      <p className="mt-0.5 fg-mono text-ink-2">{finding.resource}</p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </Section>
        </div>
      ) : null}

      <More title="How this works">
        <p>
          This analyses. It does not authorise. Nothing is stored, no change set is created, and no
          policy is evaluated. An <code className="fg-mono">allow</code> verdict predicts how the
          blast-radius stage scores this plan, not permission to apply it.
        </p>
      </More>
    </div>
  );
}
