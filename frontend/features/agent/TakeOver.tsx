// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";
import { api, queryKeys } from "@/lib/api";

interface ComputerInUse {
  device_id: string;
  project_id: string;
  project_name: string;
  platform: string;
  busy: boolean;
}

/**
 * The reader's own computer is connected already, for another project: one click instead of a command in a terminal. Nothing is
 * shown without such a computer, and somebody else's is never offered.
 */
export function TakeOver({ projectId }: { projectId: string }) {
  const client = useQueryClient();
  const key = [...queryKeys.devices.all, "in-use", projectId] as const;
  const { data } = useQuery({
    queryKey: key,
    queryFn: () => api.get<{ computer: ComputerInUse | null }>(`/projects/${projectId}/computer`),
    enabled: projectId !== "",
    refetchInterval: 15_000,
    retry: false,
  });
  const take = useMutation({
    mutationFn: (deviceId: string) =>
      api.post<unknown>(`/projects/${projectId}/computer`, { device_id: deviceId }),
    onSuccess: () => client.invalidateQueries({ queryKey: queryKeys.devices.all }),
  });
  const computer = data?.computer;
  if (take.isSuccess && !computer) {
    return (
      <p role="status" className="fg-note" data-testid="take-over-done">
        Your computer works for this project now. It is connected again in a few seconds.
      </p>
    );
  }
  if (!computer) return null;
  return (
    <div className="fg-note" data-testid="take-over">
      <p className="font-semibold">Your computer is connected already.</p>
      <p className="mt-1 text-ink-2">
        {computer.busy
          ? `It is deploying ${computer.project_name} at the moment. When that is done, it can work for this project.`
          : `It works for ${computer.project_name} at the moment. It can work for this project instead, and you need no command.`}
      </p>
      <Button
        type="button"
        size="sm"
        className="mt-3"
        disabled={computer.busy || take.isPending}
        onClick={() => take.mutate(computer.device_id)}
        data-testid="take-over-button"
      >
        {take.isPending ? "Changing over…" : "Use it for this project"}
      </Button>
      <GovernanceRefusal error={take.error} action="use your computer for this project" />
    </div>
  );
}
