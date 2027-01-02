// SPDX-License-Identifier: Apache-2.0

import { destinationKeyOfKind, destinationLabelOf } from "@/components/forge/ProjectMap";
import type { ProjectLane } from "@/components/forge/ProjectStageCard";
import type { Place } from "@/features/deployments/Everywhere";
import { stateOf } from "@/features/deployments/states";

/** What somebody calls the place. */
export function nameOf(place: Place): string {
  const kind = (place.running ?? place.newest)?.kind ?? "";
  const key = destinationKeyOfKind(kind);
  return key === "docker" ? "This computer" : destinationLabelOf(key);
}

/**
 * Every place a project is at, one lane each: an environment can be on this computer, on Vercel and on Cloudflare Pages
 * at once, and none of them stands for the others. What was taken down leaves its lane as soon as there is another.
 */
export function lanesOf(projectId: string, places: readonly Place[]): ProjectLane[] {
  const mine = places.filter((one) => one.project_id === projectId);
  const environments = new Set(mine.map((one) => one.environment_id));
  const seen = new Map<string, number>();
  const titled = (place: Place) => `${place.environment_id} ${nameOf(place)}`;
  for (const place of mine) seen.set(titled(place), (seen.get(titled(place)) ?? 0) + 1);

  const lanes = mine.flatMap<ProjectLane>((place) => {
    const newest = place.newest ?? place.running;
    if (!newest) return [];
    const details = [
      ...(environments.size > 1 ? [place.environment] : []),
      // Two things of one environment in the same place, such as two stacks in one AWS account.
      ...((seen.get(titled(place)) ?? 0) > 1 && newest.title ? [newest.title] : []),
    ];
    return [
      {
        id: place.key ?? `${place.environment_id} ${newest.kind ?? ""}`,
        name: nameOf(place),
        detail: details.join(", ") || undefined,
        address: (place.running ?? newest).address ?? null,
        status: newest.status,
        removes: newest.status === "applied" && !place.running,
        live: place.running?.status === "applied",
        href: `/projects/${projectId}/deployments/${newest.id}`,
      },
    ];
  });
  const there = lanes.filter((lane) => !lane.removes);
  return there.length > 0 ? there : lanes;
}

function oneAfterAnother(names: readonly string[]): string {
  return names.length < 2
    ? (names[0] ?? "")
    : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

function sentenceOf(lane: ProjectLane): string {
  const name = lane.detail ? `${lane.name} (${lane.detail})` : lane.name;
  switch (lane.status) {
    case "applied":
      return `${name}: taken down.`;
    case "applying":
      return `${name} is being delivered.`;
    case "planning":
      return `${name} is being worked out.`;
    case "planned":
      return `${name} waits for your yes.`;
    case "pending_approval":
      return `${name} waits for a confirmation.`;
    case "degraded":
      return `${name} is delivered, and does not run.`;
    case "failed":
      return `${name} failed.`;
    default:
      return `${name}: ${stateOf(lane.status, lane.removes).label}.`;
  }
}

/** Where it is, in a sentence or two. */
export function whereItIs(lanes: readonly ProjectLane[]): string {
  const inside = (lane: ProjectLane) =>
    lane.name === "This computer" ? "this computer" : lane.name;
  const runs = lanes.filter((lane) => lane.live);
  const changing = lanes.filter((lane) => !(lane.live && lane.status === "applied"));
  const said = changing.slice(0, 2).map(sentenceOf);
  if (runs.length > 0) said.unshift(`Runs on ${oneAfterAnother([...new Set(runs.map(inside))])}.`);
  if (changing.length > 2) said.push(`${changing.length - 2} more to look at.`);
  return said.join(" ");
}
