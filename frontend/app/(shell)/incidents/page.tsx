// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense, useState } from "react";
import { ProjectPicker } from "@/components/ui/project-picker";
import { IncidentDetail, IncidentList } from "@/features/incidents/IncidentPanels";
import { useProjectSelection } from "@/lib/current-project";

export default function IncidentsPage() {
  return (
    <Suspense>
      <Incidents />
    </Suspense>
  );
}

/** List and detail on one page: whoever looks for a cause goes back and forth between the two. */
function Incidents() {
  const [projectId, setProjectId] = useProjectSelection();
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Incidents</h1>
        <p className="mt-1 max-w-prose text-muted-foreground">
          What went wrong after it was deployed, what the evidence says about the cause, and the
          engineer to put it right.
        </p>
      </div>
      <ProjectPicker
        value={projectId}
        onChange={(id) => {
          setProjectId(id);
          setSelected(null);
        }}
        id="incidents-project"
      />
      {projectId ? (
        <>
          <IncidentList projectId={projectId} onSelect={setSelected} />
          {selected ? (
            <IncidentDetail key={selected} incidentId={selected} projectId={projectId} />
          ) : null}
        </>
      ) : null}
    </div>
  );
}
