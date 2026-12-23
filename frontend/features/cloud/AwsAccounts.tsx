// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ProjectPicker } from "@/components/ui/project-picker";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { useProjectSelection } from "@/lib/current-project";
import { AccountCard } from "./AccountCard";
import { ConnectAws } from "./ConnectAws";
import { useAccounts } from "./useCloud";

/**
 * The AWS accounts ForgeOps may work in. AWS is only ever reached from the computer an agent runs on, so everything here
 * goes through the agent of one project. An account is the same for all of them.
 */
export function AwsAccounts() {
  const accounts = useAccounts();
  const [projectId, setProjectId] = useProjectSelection();
  const [adding, setAdding] = useState(false);
  const list = accounts.data?.accounts ?? [];
  const connecting = adding || (accounts.isSuccess && list.length === 0);
  return (
    <Card data-testid="aws-accounts">
      <CardHeader>
        <CardTitle className="text-lg font-semibold">Amazon Web Services</CardTitle>
        <CardDescription>
          Connect the account your projects go to. ForgeOps works in it from your own computer,
          through the agent, and shows what something costs before it makes it.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        {accounts.error ? <Problem text={problemText(accounts.error)} /> : null}
        <ProjectPicker
          id="aws-agent"
          label="Reached through the agent of"
          value={projectId}
          onChange={setProjectId}
        />
        {list.map((account) => (
          <AccountCard key={account.id} account={account} projectId={projectId} />
        ))}
        {connecting && projectId !== "" ? (
          <ConnectAws key={projectId} projectId={projectId} onConnected={() => setAdding(false)} />
        ) : null}
        {list.length > 0 && !adding ? (
          <Button
            variant="outline"
            size="sm"
            data-testid="add-aws-account"
            onClick={() => setAdding(true)}
          >
            Connect another account
          </Button>
        ) : null}
      </CardContent>
    </Card>
  );
}
