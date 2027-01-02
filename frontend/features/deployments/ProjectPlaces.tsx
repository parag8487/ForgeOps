// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Section } from "@/components/ui/page";
import { useOverview } from "@/features/live/useCurrentRun";
import { problemText } from "@/features/engineer/useEngineerStream";
import { PlaceRow } from "./Everywhere";
import { Problem } from "@/features/engineer/parts";

/** Every place where one project runs, each with its address and a button that removes it from there. */
export function ProjectPlaces({ projectId }: { projectId: string }) {
  const overview = useOverview();
  if (overview.error && !overview.data) return <Problem text={problemText(overview.error)} />;
  if (!overview.data) {
    return (
      <p role="status" className="mt-8 text-ink-2">
        Looking at where it is…
      </p>
    );
  }
  const places = overview.data.places.filter((one) => one.project_id === projectId);
  return (
    <Section
      title="Where it is"
      about="Taking it down removes it from that place. Your project and its files stay as they are."
    >
      {places.length === 0 ? (
        <div className="space-y-4" data-testid="project-places-empty">
          <p className="text-ink-2">This project was not deployed anywhere yet.</p>
          <Button asChild>
            <Link href={`/projects/${projectId}/deploy`}>Deploy this project</Link>
          </Button>
        </div>
      ) : (
        <ul className="fg-rows" data-testid="project-places">
          {places.map((one) => (
            <PlaceRow
              key={one.key ?? `${one.environment_id}-${(one.running ?? one.newest)?.id}`}
              place={one}
            />
          ))}
        </ul>
      )}
    </Section>
  );
}
