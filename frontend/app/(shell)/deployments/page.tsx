// SPDX-License-Identifier: Apache-2.0
"use client";

import { DashboardStage } from "@/features/dashboard/DashboardStage";
import { PageHead } from "@/components/ui/page";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Everywhere } from "@/features/deployments/Everywhere";

/** What runs, wherever it runs. */
export default function DeploymentsPage() {
  return (
    <div className="fg-page">
      <PageHead
        title="Deployments"
        actions={
          <Button asChild>
            <Link href="/deploy">Deploy a project</Link>
          </Button>
        }
      >
        What runs in every environment of every project. Open one to see how it is doing, change it,
        go back to an earlier version or take it down.
      </PageHead>
      <div className="mb-12 empty:hidden">
        <DashboardStage onlyWhileActive />
      </div>
      <Everywhere />
    </div>
  );
}
