// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DiffView } from "@/components/forge/DiffView";
import { Button } from "@/components/ui/button";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";
import {
  diffLines,
  formatOperation,
  hunksOf,
  type ChangeSetDetail,
} from "@/features/approvals/ApprovalCenter";
import { api, queryKeys } from "@/lib/api";

const SHOWN = 3;

/** The changes that wait, read and decided where somebody sees that they wait. */
export function WaitingChanges({
  ids,
  projectNames,
}: {
  ids: readonly string[];
  projectNames: ReadonlyMap<string, string>;
}) {
  const [open, setOpen] = useState(false);
  return (
    <li>
      <div>
        <h3>
          <Link
            href="/approvals"
            data-testid="waiting-for-you"
            className="underline-offset-4 hover:underline"
          >
            {ids.length} {ids.length === 1 ? "change waits" : "changes wait"} for your decision
          </Link>
        </h3>
        <p>Nothing of it happens before you agree.</p>
      </div>
      <div className="acts">
        <Button size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Close" : ids.length === 1 ? "Read it" : "Read them"}
        </Button>
      </div>
      {open ? (
        <div className="fg-needs-more fg-reveal space-y-7">
          {ids.slice(0, SHOWN).map((id) => (
            <OneChange key={id} id={id} projectNames={projectNames} />
          ))}
          {ids.length > SHOWN ? (
            <Link href="/approvals" className="text-sm underline underline-offset-4">
              {ids.length - SHOWN} more on the approvals page
            </Link>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function OneChange({
  id,
  projectNames,
}: {
  id: string;
  projectNames: ReadonlyMap<string, string>;
}) {
  const client = useQueryClient();
  const change = useQuery({
    queryKey: queryKeys.approvals.detail(id),
    queryFn: () => api.get<ChangeSetDetail>(`/approvals/${id}`),
    retry: false,
  });
  const approve = useMutation({
    mutationFn: (version: number) =>
      api.post(
        `/approvals/${id}/approve`,
        // The version that is on the screen, so that nobody agrees to something newer than what they have read.
        { comment: null, expected_version: version },
        { timeoutMs: 180_000 },
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: queryKeys.approvals.all }),
  });
  if (change.isPending) return <p role="status">Fetching what would change…</p>;
  if (change.error) return <GovernanceRefusal error={change.error} action="read this change" />;
  const one = change.data;
  const files = [...one.items]
    .sort((a, b) => a.ordinal - b.ordinal)
    .map((item) => ({
      name: item.file_path,
      lines: hunksOf(diffLines(item.old_content ?? "", item.new_content ?? "")).flatMap((hunk) =>
        hunk.rows.map(
          (row) => (row.kind === "added" ? "+" : row.kind === "removed" ? "-" : " ") + row.text,
        ),
      ),
    }));
  return (
    <article aria-label={formatOperation(one.operation, one.origin)} className="space-y-3">
      <p className="text-ink">
        <strong className="font-medium">{projectNames.get(one.project_id) ?? "A project"}</strong>:{" "}
        {formatOperation(one.operation, one.origin)}
        {one.because ? `. ${one.because}` : ""}
      </p>
      <DiffView files={files} />
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" disabled={approve.isPending} onClick={() => approve.mutate(one.version)}>
          {approve.isPending ? "Recording…" : "Approve"}
        </Button>
        <Link href="/approvals" className="text-sm text-ink-2 underline underline-offset-4">
          Reject it, or say why
        </Link>
      </div>
      <GovernanceRefusal error={approve.error} action="approve this change" />
    </article>
  );
}
