// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * Settings → Integrations: the per-user links to outside services.
 */

import { PageHead } from "@/components/ui/page";
import { Suspense } from "react";
import { AwsAccounts } from "@/features/cloud/AwsAccounts";
import { CloudflareConnection } from "@/features/integrations/CloudflareConnection";
import { GitHubConnection } from "@/features/integrations/GitHubConnection";
import { VercelConnection } from "@/features/integrations/VercelConnection";

export default function IntegrationsPage() {
  return (
    <div className="fg-page">
      <PageHead title="Integrations" id="integrations-heading">
        Connections to outside services, held against your ForgeOps account. They are not sign-in
        methods: you go on signing in through your organisation&apos;s identity provider.
      </PageHead>
      <Suspense>
        <AwsAccounts />
      </Suspense>
      <GitHubConnection />
      <VercelConnection />
      <CloudflareConnection />
    </div>
  );
}
