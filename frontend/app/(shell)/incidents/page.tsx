// SPDX-License-Identifier: Apache-2.0
"use client";

import { PageHead } from "@/components/ui/page";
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
    <div className="fg-page">
      <PageHead title="Incidents">
        What went wrong after it was deployed, what the evidence says about the cause, and the
        engineer to put it right.
      </PageHead>
      <div>
        <ProjectPicker
          value={projectId}
          onChange={(id) => {
            setProjectId(id);
            setSelected(null);
          }}
          id="incidents-project"
        />
      </div>
      {projectId ? (
        <div className="fg-inbox">
          <IncidentList projectId={projectId} selected={selected} onSelect={setSelected} />
          {selected ? (
            <IncidentDetail key={selected} incidentId={selected} projectId={projectId} />
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
