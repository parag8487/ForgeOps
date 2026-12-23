// SPDX-License-Identifier: Apache-2.0
import { ApprovalCenter } from "@/features/approvals/ApprovalCenter";

export default function ApprovalsPage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Approvals</h1>
        <p className="mt-1 text-muted-foreground">
          Files and deployments that wait for a person. What you decide is recorded with your name,
          and the agent acts only on what was approved.
        </p>
      </div>
      <ApprovalCenter />
    </div>
  );
}
