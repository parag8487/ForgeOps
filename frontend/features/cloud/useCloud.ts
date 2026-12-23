// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import type { CloudAccount, CloudPlace, Computer } from "./types";

/** Looking at an account asks every region what is in it. */
const LOOK_MS = 200_000;

export const useAccounts = (enabled = true) =>
  useQuery({
    queryKey: queryKeys.cloud.accounts(),
    queryFn: () => api.get<{ accounts: CloudAccount[] }>("/cloud/accounts"),
    enabled,
  });

/** One account with everything that is in it. */
export const useAccount = (id: string, enabled: boolean) =>
  useQuery({
    queryKey: queryKeys.cloud.account(id),
    queryFn: () => api.get<CloudAccount>(`/cloud/accounts/${id}`),
    enabled,
  });

export const useComputer = (projectId: string, enabled = true) =>
  useQuery({
    queryKey: queryKeys.cloud.computer(projectId),
    queryFn: () =>
      api.get<Computer>(`/projects/${projectId}/cloud/computer`, { timeoutMs: 100_000 }),
    enabled: enabled && projectId !== "",
    retry: false,
    staleTime: 60_000,
  });

export const usePlaces = (projectId: string, enabled = true) =>
  useQuery({
    queryKey: queryKeys.cloud.places(projectId),
    queryFn: () => api.get<{ environments: CloudPlace[] }>(`/projects/${projectId}/cloud/places`),
    enabled,
  });

interface Action {
  ended: boolean;
  worked: boolean;
  result: { error?: string } | null;
}

/** Waits for something the agent was asked to do. Rejects with the agent's own reason when it did not work. */
export async function untilDone(projectId: string, changeSetId: string): Promise<void> {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    const action = await api.get<Action>(`/projects/${projectId}/cloud/actions/${changeSetId}`);
    if (!action.ended) continue;
    if (action.worked) return;
    throw new Error(action.result?.error ?? "It did not work, and the agent gave no reason.");
  }
}

async function act(projectId: string, path: string, body?: unknown): Promise<void> {
  const started = await api.post<{ change_set_id: string }>(
    `/projects/${projectId}/cloud/${path}`,
    body,
  );
  await untilDone(projectId, started.change_set_id);
}

/** Everything that can be done about accounts, through the agent of one project. */
export function useCloudActions(projectId: string) {
  const client = useQueryClient();
  const onSettled = () => client.invalidateQueries({ queryKey: queryKeys.cloud.all });
  const connect = (login: Record<string, unknown>) =>
    api.post<CloudAccount>(`/projects/${projectId}/cloud/accounts`, login, { timeoutMs: LOOK_MS });
  return {
    signIn: useMutation({
      mutationFn: async () => {
        await act(projectId, "sign-in", {});
        return connect({ kind: "browser" });
      },
      onSettled,
    }),
    connect: useMutation({ mutationFn: connect, onSettled }),
    look: useMutation({
      mutationFn: (id: string) =>
        api.post<CloudAccount>(`/projects/${projectId}/cloud/accounts/${id}/look`, undefined, {
          timeoutMs: LOOK_MS,
        }),
      onSettled,
    }),
    prepare: useMutation({
      mutationFn: ({ id, everything }: { id: string; everything: boolean }) =>
        act(projectId, `accounts/${id}/prepare`, { show_everything: everything }),
      onSettled,
    }),
    installTofu: useMutation({
      mutationFn: () => act(projectId, "computer/opentofu"),
      onSettled,
    }),
    choosePlace: useMutation({
      mutationFn: (to: { environmentId: string; accountId: string; region: string }) =>
        api.put(`/projects/${projectId}/cloud/places/${to.environmentId}`, {
          account_id: to.accountId,
          region: to.region,
        }),
      onSettled,
    }),
  };
}
