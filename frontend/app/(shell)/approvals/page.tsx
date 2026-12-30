// SPDX-License-Identifier: Apache-2.0
import { PageHead } from "@/components/ui/page";
import { ApprovalCenter } from "@/features/approvals/ApprovalCenter";

export default function ApprovalsPage() {
  return (
    <div className="fg-page">
      <PageHead title="Approvals">
        Files and deployments waiting for a person. What you decide is recorded with your name, and
        the agent acts only on what was approved.
      </PageHead>
      <ApprovalCenter />
    </div>
  );
}
