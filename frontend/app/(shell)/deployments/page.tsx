// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Everywhere } from "@/features/deployments/Everywhere";

/** What runs, wherever it runs. */
export default function DeploymentsPage() {
  return (
    <div className="mx-auto w-full max-w-5xl space-y-6 pb-24">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Deployments</h1>
          <p className="mt-1 max-w-prose text-sm text-muted-foreground">
            What runs in every environment of every project. Open one to see how it is doing, change
            it, go back to an earlier version or take it down.
          </p>
        </div>
        <Button asChild>
          <Link href="/deploy">Deploy a project</Link>
        </Button>
      </div>
      <Everywhere />
    </div>
  );
}
