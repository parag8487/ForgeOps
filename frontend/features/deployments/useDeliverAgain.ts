// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import type { Plan } from "@/features/engineer/types";
import type { Deployment } from "./DeploymentDashboard";

/** What a request to deliver something answers with. The deployment is null when there was nothing to deliver. */
export interface Started {
  deployment: Deployment | null;
}

/**
 * The same step of the same plan once more, with the code and the values as they are now. One that was made without a plan
 * is delivered from the same files.
 */
export function useDeliverAgain(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (deployment: Deployment): Promise<Started> => {
      let step = -1;
      if (deployment.plan_id) {
        const plan = await api.get<Plan>(`/plans/${deployment.plan_id}`);
        const same = plan.delivery.findIndex((one) => one.title === deployment.delivery?.title);
        step = same >= 0 ? same : (deployment.delivery?.step ?? -1);
        if (step >= plan.delivery.length) step = -1;
      }
      return api.post<Started>(`/projects/${projectId}/deployments`, {
        environment_id: deployment.environment_id,
        ...(step >= 0
          ? { plan_id: deployment.plan_id, step }
          : { manifests: deployment.manifests }),
        // Pressing the button is the decision. An environment that asks for a confirmation still asks.
        auto_approve: true,
      });
    },
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.deployments.all }),
  });
}
