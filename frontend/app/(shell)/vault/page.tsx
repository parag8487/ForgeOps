// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { ProjectPicker } from "@/components/ui/project-picker";
import { SecretVault, type SecretRefUI } from "@/features/vault/SecretVault";
import { useProjectSelection } from "@/lib/current-project";

export default function VaultPage() {
  return (
    <Suspense>
      <Vault />
    </Suspense>
  );
}

/** One project's secrets. They can be stored, replaced and deleted here, and never read. */
function Vault() {
  const [projectId, setProjectId] = useProjectSelection();
  const secrets = useQuery({
    queryKey: queryKeys.secrets.list(projectId),
    queryFn: () => api.get<SecretRefUI[]>(`/secrets?project_id=${projectId}`),
    enabled: projectId !== "",
    retry: false,
  });
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Vault</h1>
        <p className="mt-1 max-w-prose text-muted-foreground">
          Passwords, tokens and keys your project needs when it runs. A deployment gets the ones
          that are stored for its environment. Nobody can read a value back, and neither can you.
        </p>
      </div>
      <ProjectPicker value={projectId} onChange={setProjectId} id="vault-project" />
      {projectId === "" ? (
        <p className="text-sm text-muted-foreground">Choose a project to see what it has stored.</p>
      ) : (
        <AsyncState isPending={secrets.isPending} error={secrets.error} label="secrets">
          <SecretVault secrets={secrets.data ?? []} projectId={projectId} />
        </AsyncState>
      )}
    </div>
  );
}
