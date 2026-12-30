// SPDX-License-Identifier: Apache-2.0
"use client";

import { Button } from "@/components/ui/button";
import { More, PageHead, Section } from "@/components/ui/page";
import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";
import { AuditViewer, type AuditEventUI } from "@/features/audit/AuditViewer";
import { useCapability } from "@/hooks/use-role";

const PAGE_LIMIT = 50;

/** Mirrors `AuditPage`: a page plus the cursor that fetches the next one. */
interface AuditPage {
  events: AuditEventUI[];
  next_cursor: number | null;
}

/** Mirrors `ChainVerificationOut`. `ok` is derived from `divergence`, never a separate flag. */
interface ChainVerification {
  ok: boolean;
  tenant_id: string | null;
  from_seq: number;
  rows_checked: number;
  divergence: {
    seq: number;
    kind: string;
    detail: string;
    expected_hash: string;
    stored_hash: string;
  } | null;
}

export default function AuditPageRoute() {
  const audit = useQuery({
    queryKey: queryKeys.audit.events(PAGE_LIMIT),
    queryFn: () => api.get<AuditPage>(`/audit/events?limit=${PAGE_LIMIT}`),
    retry: false,
  });

  return (
    <div className="fg-page">
      <PageHead title="Audit log">
        Who did what, and when. Entries are hash-chained so tampering can be proven.
      </PageHead>

      <AsyncState
        isPending={audit.isPending}
        error={audit.error}
        isEmpty={audit.data?.events.length === 0}
        emptyMessage="The audit table is empty. Nothing has been recorded yet."
        label="audit events"
      >
        <AuditViewer events={audit.data?.events ?? []} />
      </AsyncState>

      <ChainVerificationPanel />

      <More title="How this works">
        <p>
          Records carry <code className="fg-mono">prev_hash</code> and{" "}
          <code className="fg-mono">hash</code>, letting callers recompute the chain. An empty table
          means nothing has been recorded yet.
        </p>
        <p>
          <strong className="text-ink">
            This log records authorisation decisions, not outcomes.
          </strong>{" "}
          Every action is something the platform decided at a named stage (refused mutation, policy
          deny, approval decision, revert). To see whether a change was actually applied, check{" "}
          <Link href="/approvals" className="text-ink underline underline-offset-4">
            Approvals
          </Link>{" "}
          and each project&apos;s change history.
        </p>
      </More>
    </div>
  );
}

/**
 * Verify the hash chain — `GET /api/v1/audit/verify`, ADMIN only.
 *
 * `main.py`'s own comment about this route says it is registered "rather than behind a feature flag:
 * `GET /verify` is what makes tamper evidence a product feature, and a feature nobody can reach is a
 * claim rather than a control". It was in exactly that state: served, tested, and called by nothing.
 * So the tamper-evidence property was an assertion in a document.
 *
 * ADMIN-ONLY, AND FOR A REASON THAT IS NOT SECRECY. The result is a hash comparison and reveals
 * nothing sensitive. The operation reads every row from `since_seq` onward, so an unbounded
 * recomputation available to any authenticated caller is a cheap way to make the database everybody's
 * problem. `since_seq` is what makes an incremental check possible on a large table, so it is exposed
 * as a control rather than hidden.
 *
 * A DIVERGENCE IS A 200. The endpoint answers `200 {ok: false}` rather than a 5xx, because a
 * divergence is a successful verification that found something — and returning 5xx would make "the
 * chain is broken" indistinguishable from "the verifier is broken", which need opposite responses.
 * This panel keeps that distinction: a divergence renders as a finding, and a transport failure
 * renders through the problem path.
 */
function ChainVerificationPanel() {
  const [sinceSeq, setSinceSeq] = useState(0);
  const [requested, setRequested] = useState<number | null>(null);
  const { allowed, reason } = useCapability("verify_audit_chain");

  const verification = useQuery({
    queryKey: queryKeys.audit.verify(requested ?? 0),
    queryFn: () => api.get<ChainVerification>(`/audit/verify?since_seq=${requested}`),
    enabled: requested !== null && allowed,
    // Never from cache: the point of pressing this button is to check the chain as it is NOW, and a
    // cached verdict from four minutes ago is precisely the wrong answer to that question.
    gcTime: 0,
    staleTime: 0,
    retry: false,
  });

  if (!allowed) {
    return (
      <Section title="Verify the hash chain">
        <p className="max-w-[65ch] text-sm text-ink-2">
          {reason} Verification is not offered here rather than offered and refused.
        </p>
      </Section>
    );
  }

  return (
    <Section
      title="Verify the hash chain"
      about="Recomputes every record from the one before it and reports the first that does not fit."
    >
      <div className="space-y-5">
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            setRequested(sinceSeq);
          }}
        >
          <div>
            <label htmlFor="since-seq" className="fg-label">
              From sequence
            </label>
            <input
              id="since-seq"
              type="number"
              min={0}
              value={sinceSeq}
              onChange={(event) => setSinceSeq(Number(event.target.value) || 0)}
              aria-describedby="since-seq-help"
              className="fg-field w-32"
            />
          </div>
          <Button type="submit" disabled={verification.isFetching} data-testid="verify-chain">
            {verification.isFetching ? "Recomputing…" : "Verify"}
          </Button>
          <p id="since-seq-help" className="fg-hint mt-0 basis-full">
            0 checks the whole chain. A higher value checks incrementally, which is what makes this
            usable on a large table.
          </p>
        </form>

        {verification.data ? (
          verification.data.ok ? (
            <div role="status" data-testid="verification-ok" className="fg-note">
              <p className="font-semibold">The chain is intact.</p>
              <p className="mt-1 text-muted-foreground">
                {verification.data.rows_checked} record
                {verification.data.rows_checked === 1 ? "" : "s"} recomputed from sequence{" "}
                {verification.data.from_seq} onward, and every stored hash matched the value derived
                from its own fields and its predecessor.
              </p>
              {verification.data.rows_checked === 0 ? (
                <p className="mt-1 text-muted-foreground">
                  <strong>Nothing was checked.</strong> Zero rows in range is not evidence of
                  integrity — it means the chain is empty or `since_seq` is past its end.
                </p>
              ) : null}
            </div>
          ) : (
            <div role="alert" data-testid="verification-divergence" className="fg-note is-bad">
              <p className="font-semibold">
                The chain diverges at sequence {verification.data.divergence?.seq}.
              </p>
              <p className="mt-1 text-muted-foreground">
                A record&apos;s stored hash does not match the value recomputed from its contents.
                The application role cannot UPDATE or DELETE this table and a trigger raises on
                either, so this was not written through the API — it means something modified the
                database directly, or the row was written by a build whose hashing differed. Treat
                it as an incident.
              </p>
              <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
                <dt className="font-medium">Kind</dt>
                <dd>{verification.data.divergence?.kind}</dd>
                <dt className="font-medium">Detail</dt>
                <dd>{verification.data.divergence?.detail}</dd>
                <dt className="font-medium">Expected</dt>
                <dd>
                  <code className="break-all">{verification.data.divergence?.expected_hash}</code>
                </dd>
                <dt className="font-medium">Stored</dt>
                <dd>
                  <code className="break-all">{verification.data.divergence?.stored_hash}</code>
                </dd>
                <dt className="font-medium">Rows checked</dt>
                <dd>{verification.data.rows_checked}</dd>
              </dl>
            </div>
          )
        ) : null}

        <GovernanceRefusal error={verification.error} action="verify the audit chain" />
      </div>
    </Section>
  );
}
