// SPDX-License-Identifier: Apache-2.0
"use client";

import { ApiProblemError, type ProblemDetails } from "@/lib/api";

/**
 * What a governance refusal MEANS, in plain language, beside what the server said.
 *
 * PHASES.MD §1.7: "Frontend: Policy violation display with explanation." This is that.
 *
 * The problem it solves is specific. When the chokepoint or OPA refuses something, the API answers
 * with an RFC 9457 document whose `type` is a stable, registered URN — `policy-denied`,
 * `blast-radius-blocked`, `policy-bundle-stale`, `approval-required` and so on — and whose `detail`
 * is written for whoever is reading a log. `AsyncState`'s panel renders those fields faithfully,
 * which is right for a failed READ, and quite wrong for a refused MUTATION: "Policy bundle stale
 * (409)" is accurate and tells an operator neither which rule fired nor what to do about it. The
 * user then concludes the product is broken, because from where they are sitting it is
 * indistinguishable from broken.
 *
 * So each registered type gets three things: a heading in the user's terms, an explanation of what
 * the rule is FOR, and the next action. The server's own `title` and `detail` are still shown
 * verbatim underneath — this augments the response, it never replaces it, because a paraphrase that
 * quietly diverged from what the server said would be worse than no paraphrase.
 *
 * THE MAP IS KEYED ON `type`, NOT ON `status`. RFC 9457 makes `type` the stable member and `title`
 * explicitly not; keying on the human-readable string would break the first time somebody improves
 * the wording, and keying on status would collapse `blast-radius-blocked`, `change-set-conflict`
 * and `policy-bundle-stale` — three different situations with three different next steps — into one
 * "409".
 *
 * An unregistered type falls through to the server's own words with no invented explanation. That
 * is deliberate: a generic reassurance attached to a refusal nobody anticipated would be a
 * plausible-sounding sentence with nothing behind it, which is the failure this whole pass exists
 * to remove.
 */

/** The last path segment of a `type` URN, e.g. `policy-denied`. */
function typeSlug(problem: ProblemDetails): string {
  const raw = problem.type ?? "";
  const cut = raw.lastIndexOf("/");
  return cut === -1 ? raw : raw.slice(cut + 1);
}

interface Explanation {
  /** The heading, in the user's terms rather than the registry's. */
  headline: string;
  /** What the rule is for. Why it exists, not what it did. */
  why: string;
  /** The next thing to do. Empty only where there genuinely is nothing. */
  next: string;
}

/**
 * Registered problem type → plain-language explanation.
 *
 * Every key here appears in `backend/src/core/errors.py::PROBLEM_REGISTRY`, and
 * `__tests__/governance-explanations.test.ts` asserts that in both directions for the governance
 * subset — an explanation for a type the backend cannot raise is dead text, and a governance
 * refusal with no explanation is the gap this component was built to close.
 */
export const GOVERNANCE_EXPLANATIONS: Readonly<Record<string, Explanation>> = {
  "policy-denied": {
    headline: "A rule is against this",
    why:
      "Every change is checked before anything happens: against ForgeOps' own rules, and against the " +
      "ones your organisation wrote. The rule and its reason are below.",
    next:
      "Do it when the rule allows it, or have an administrator change the rule on the Policies page. " +
      "A changed rule counts at once.",
  },
  "policy-bundle-stale": {
    headline: "The agent still has older rules",
    why:
      "The agent checks every command a second time, against ForgeOps' own rules. Those have changed " +
      "since it connected, so nothing is sent to it until it has the same ones.",
    next: "Restart the agent. It takes the newest rules when it connects.",
  },
  "governance-policy-undefined": {
    headline: "The rules are not loaded",
    why:
      "The policy engine (OPA) answers, but it does not have ForgeOps' own rules. Without them " +
      "nothing is permitted.",
    next: "Whoever runs ForgeOps has to look at the opa container: it has to read the folder policies/agent.",
  },
  "blast-radius-blocked": {
    headline: "This change affects too much to apply without review",
    why:
      "The Semantic Plan Analyzer scores how far a change reaches — how many resources it touches, " +
      "how many of those are destructive, and whether any of them hold state. A score past the " +
      "threshold is blocked rather than queued, because the cost of getting a wide change wrong is " +
      "not recoverable by retrying it.",
    next: "Narrow the change, or split it, and resubmit. The score and the resources behind it are below.",
  },
  "approval-required": {
    headline: "This is waiting for a human decision",
    why:
      "Not an error — the change set was compiled and admitted, and the gate is holding it for " +
      "review. A revert reaches this state by design: reversing an applied change is itself a " +
      "mutation and goes through all six stages with its own fresh authority, rather than being a " +
      "privileged back door.",
    next: "Open the Approvals screen and decide it. Nothing has been written yet.",
  },
  "approval-expired": {
    headline: "The approval is too old to act on",
    why:
      "An approval authorises a specific change set against the policy and the code as they were " +
      "when it was granted. Applying it later would apply a decision somebody made about a " +
      "different state of the world.",
    next: "Resubmit the change and have it approved again.",
  },
  "approval-forbidden": {
    headline: "Somebody else has to agree to this",
    why:
      "A rule of your organisation asks for a person to say yes, or for a second one besides whoever " +
      "asked. Which rule it is stands below.",
    next: "It waits among the approvals. Ask a colleague to look at it there.",
  },
  "change-set-conflict": {
    headline: "Someone else changed this while you were looking at it",
    why:
      "Decisions carry the version you read, and the backend refuses one made against a stale " +
      "version. Without that check, two reviewers acting at once would silently overwrite each " +
      "other's decision.",
    next: "Reload the change set and decide again against its current state.",
  },
  "change-set-already-applied": {
    headline: "This change set has already been applied",
    why: "A change set moves through its state machine once. Applying twice is not idempotent — it would re-run writes.",
    next: "If you need to undo it, use Revert rather than applying again.",
  },
  "revert-unavailable": {
    headline: "There is nothing to revert to",
    why:
      "A revert is compiled from the recorded before-state of the original change. Without that " +
      "state there is no reverse change set to authorise, and inventing one would mean writing " +
      "files nobody has seen.",
    next: "Inspect the original change set's items to see what it recorded.",
  },
  "device-not-connected": {
    headline: "No agent is connected for this project",
    why:
      "An approved change is delivered to a paired agent as a signed command envelope. The backend " +
      "will not queue one for a device that is not there, because a command that sits waiting is " +
      "indistinguishable from one that was applied.",
    next: "Pair an agent for this project, or start the one you have, and try again. The Pairing screen shows what is known.",
  },
  "generation-unavailable": {
    headline: "No model could serve this generation",
    why:
      "Every model that is configured was asked, and none of them could answer. Nothing was made up in " +
      "their place, so there is no result.",
    next: "The AI models page shows which ones have a key and what their last answer was.",
  },
  "scan-in-progress": {
    headline: "A scan is already running for this project",
    why:
      "Two concurrent scans would write the same file rows from two different views of the tree, " +
      "and the index would end up describing neither.",
    next: "Wait for the running scan to finish. The project's index status shows when it last completed.",
  },
  forbidden: {
    headline: "This was refused",
    why:
      "Either what this is about does not exist any more, for example because the project was deleted, " +
      "or your role does not allow it. ForgeOps gives the same answer for both, so that nobody can " +
      "find out what other people have.",
    next: "Choose the project again on the Projects page. If it is there, ask an administrator about your role.",
  },
};

/** Look up an explanation for an error, or `null` when there is nothing honest to add. */
export function explanationFor(error: unknown): Explanation | null {
  if (!(error instanceof ApiProblemError)) return null;
  return GOVERNANCE_EXPLANATIONS[typeSlug(error.problem)] ?? null;
}

/**
 * Render a refused mutation: what it means, why the rule exists, what to do, and what the server said.
 *
 * `role="alert"` so a refusal is announced rather than silently appearing below the fold — the
 * accessibility requirement that errors be announced is exactly about this case.
 */
export function GovernanceRefusal({
  error,
  action,
}: {
  error: unknown;
  /** What the user was trying to do, e.g. "approve this change set". Used in the fallback heading. */
  action: string;
}) {
  if (error === null || error === undefined) return null;

  const problem = error instanceof ApiProblemError ? error.problem : null;
  const explanation = explanationFor(error);

  return (
    <div
      role="alert"
      data-testid="governance-refusal"
      className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-4 text-sm"
    >
      <p className="font-semibold">{explanation ? explanation.headline : `Could not ${action}.`}</p>

      {explanation ? (
        <>
          <p className="mt-2 text-muted-foreground">{explanation.why}</p>
          <p className="mt-2">
            <span className="font-medium">What to do: </span>
            <span className="text-muted-foreground">{explanation.next}</span>
          </p>
        </>
      ) : (
        <p className="mt-2 text-muted-foreground">
          This refusal has no registered explanation, so what the server said is shown verbatim
          rather than paraphrased into a guess.
        </p>
      )}

      {problem ? (
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 border-t border-border pt-3 text-xs text-muted-foreground">
          <dt className="font-medium">Rule</dt>
          {/* The stable `type` member, which is what identifies the rule that fired. */}
          <dd>
            <code data-testid="refusal-type">{typeSlug(problem)}</code>
          </dd>
          <dt className="font-medium">Status</dt>
          <dd>{problem.status}</dd>
          <dt className="font-medium">Reported as</dt>
          <dd>{problem.title}</dd>
          {problem.detail ? (
            <>
              <dt className="font-medium">Detail</dt>
              <dd data-testid="refusal-detail">{problem.detail}</dd>
            </>
          ) : null}
          {problem.errors?.length ? (
            <>
              <dt className="font-medium">Fields</dt>
              <dd>
                <ul className="space-y-0.5">
                  {problem.errors.map((e) => (
                    <li key={`${e.pointer}:${e.detail}`}>
                      <code>{e.pointer}</code> — {e.detail}
                    </li>
                  ))}
                </ul>
              </dd>
            </>
          ) : null}
          {problem.trace_id ? (
            <>
              <dt className="font-medium">Trace</dt>
              {/* Quotable in a bug report, which is the only reason it is on screen. */}
              <dd>
                <code>{problem.trace_id}</code>
              </dd>
            </>
          ) : null}
        </dl>
      ) : null}
    </div>
  );
}
