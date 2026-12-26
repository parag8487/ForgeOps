// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Problem } from "./parts";
import { problemText } from "./useEngineerStream";
import { useChangeSet } from "./WriteStep";

/** The one button that lets a held step go on, where the user is already looking. */
export function Confirm({
  changeSetId,
  projectId,
  paid,
}: {
  changeSetId: string;
  projectId: string;
  paid: boolean;
}) {
  const queryClient = useQueryClient();
  const changeSet = useChangeSet(changeSetId);
  const approve = useMutation({
    mutationFn: () =>
      api.post(
        `/approvals/${changeSetId}/approve`,
        { comment: null, expected_version: changeSet.data?.version },
        { timeoutMs: 180_000 },
      ),
    onSettled: async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.approvals.all });
      await queryClient.invalidateQueries({ queryKey: queryKeys.deployments.list(projectId) });
    },
  });
  // One yes is for one thing. A box that stays would take the click that is meant for the next.
  if (approve.isSuccess) return null;
  return (
    <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
      <p>
        {paid
          ? "This creates or changes things in your cloud account, and they cost money. Nothing happens until you confirm it."
          : "This environment asks for a confirmation before anything is delivered."}
      </p>
      {approve.error ? <Problem text={problemText(approve.error)} /> : null}
      <Button
        size="sm"
        data-testid="confirm-step"
        disabled={approve.isPending || !changeSet.data}
        onClick={() => approve.mutate()}
      >
        {approve.isPending ? "Starting…" : "Confirm and start"}
      </Button>
    </div>
  );
}
