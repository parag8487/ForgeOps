// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense } from "react";
import Link from "next/link";
import { ProjectPicker } from "@/components/ui/project-picker";
import { MODES } from "@/features/engineer/PlanFlow";
import { useProjectSelection } from "@/lib/current-project";

/** The way into a deployment from the navigation, where no project is open yet. */
export default function ChooseProjectPage() {
  return (
    <Suspense>
      <ChooseProject />
    </Suspense>
  );
}

function ChooseProject() {
  const [projectId, setProjectId] = useProjectSelection();
  return (
    <div className="mx-auto w-full max-w-2xl space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Deploy</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Choose what to deploy. The engineer reads it, asks what you want, and plans the rest with
          you.
        </p>
      </div>
      <ProjectPicker value={projectId} onChange={setProjectId} id="deploy-project" />
      {projectId ? (
        <ul className="grid gap-3 sm:grid-cols-2">
          {MODES.map((mode) => (
            <li key={mode.id}>
              <Link
                href={`/projects/${projectId}/deploy${mode.id === "automatic" ? "?mode=automatic" : ""}`}
                className="block h-full rounded-xl border border-border p-5 transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="block font-semibold">{mode.title}</span>
                <span className="mt-1 block text-sm text-muted-foreground">{mode.detail}</span>
              </Link>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
