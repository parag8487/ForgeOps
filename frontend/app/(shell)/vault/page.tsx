// SPDX-License-Identifier: Apache-2.0
"use client";

import { PageHead } from "@/components/ui/page";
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
    <div className="fg-page">
      <PageHead title="Vault">
        Passwords, tokens and keys your project needs when it runs. Values can be stored, replaced
        and deleted here, never read back.
      </PageHead>
      <div>
        <ProjectPicker value={projectId} onChange={setProjectId} id="vault-project" />
      </div>
      {projectId === "" ? (
        <p className="text-sm text-ink-2">Choose a project to see what it has stored.</p>
      ) : (
        <AsyncState isPending={secrets.isPending} error={secrets.error} label="secrets">
          <SecretVault secrets={secrets.data ?? []} projectId={projectId} />
        </AsyncState>
      )}
    </div>
  );
}
