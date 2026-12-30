// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { cn } from "@/lib/utils";
import type { Place } from "@/features/deployments/Everywhere";
import { NOT_ENDED } from "@/features/deployments/states";

export interface MapProject {
  id: string;
  name: string;
  state: string;
  href: string;
  /** Active/failed/ok mood for the left pin. */
  mood: "ok" | "warm" | "bad" | "idle";
}

export interface MapDestination {
  key: string;
  label: string;
  detail: string;
  bad: boolean;
  warm: boolean;
}

export interface MapEdge {
  projectId: string;
  destKey: string;
  status: "ok" | "warm" | "bad";
}

export function destinationKeyOf(place: Place): string {
  return destinationKeyOfKind(
    place.running?.kind ?? place.newest?.kind ?? place.environment_kind ?? "",
  );
}

export function destinationKeyOfKind(kind: string): string {
  // "opentofu" is what a deployment into the AWS account is called before it is read closer.
  if (kind === "aws" || kind === "opentofu") return "aws";
  if (kind === "vercel") return "vercel";
  if (kind === "cloudflare") return "cloudflare";
  if (kind === "kubernetes" || kind === "helm") return "kubernetes";
  if (kind === "docker" || kind === "compose") return "docker";
  return kind || "other";
}

export function destinationLabelOf(key: string): string {
  switch (key) {
    case "vercel":
      return "Vercel";
    case "docker":
      return "Docker";
    case "aws":
      return "AWS";
    case "cloudflare":
      return "Cloudflare Pages";
    case "kubernetes":
      return "Kubernetes";
    case "github":
      return "GitHub";
    default:
      return key.charAt(0).toUpperCase() + key.slice(1);
  }
}

/**
 * What runs where: real projects on the left, real deployment destinations on the right,
 * and bezier wires joining each project to where it actually runs.
 */
export function ProjectMap({
  projects,
  places,
  onFilterPlace,
}: {
  projects: readonly MapProject[];
  places: readonly Place[];
  onFilterPlace?: (destKey: string) => void;
}) {
  const mapRef = useRef<HTMLDivElement | null>(null);
  const projectRefs = useRef<Record<string, HTMLAnchorElement | null>>({});
  const destRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [lit, setLit] = useState<string | null>(null);
  const [wires, setWires] = useState<
    { id: string; projectId: string; destKey: string; d: string; status: MapEdge["status"] }[]
  >([]);

  const { destinations, edges } = useMemo(() => {
    const destMap = new Map<
      string,
      { count: number; regions: Set<string>; bad: string | null; warm: boolean }
    >();
    const edgeMap = new Map<string, MapEdge>();

    for (const place of places) {
      const key = destinationKeyOf(place);
      const current = destMap.get(key) ?? {
        count: 0,
        regions: new Set<string>(),
        bad: null,
        warm: false,
      };
      current.count += 1;
      if (place.region) current.regions.add(place.region);
      const status = place.running?.status ?? place.newest?.status ?? "";
      const isBad = status === "failed" || status === "degraded";
      const isWarm = NOT_ENDED.includes(place.newest?.status ?? "");
      if (isBad && !current.bad) current.bad = place.project;
      if (isWarm) current.warm = true;
      destMap.set(key, current);

      const edgeId = `${place.project_id}::${key}`;
      const prev = edgeMap.get(edgeId);
      const edgeStatus: MapEdge["status"] = isBad ? "bad" : isWarm ? "warm" : "ok";
      const rank = { ok: 0, warm: 1, bad: 2 };
      if (!prev || rank[edgeStatus] > rank[prev.status]) {
        edgeMap.set(edgeId, { projectId: place.project_id, destKey: key, status: edgeStatus });
      }
    }

    const builtDests: MapDestination[] = [...destMap.entries()].map(([key, info]) => {
      const regionNote = info.regions.size === 1 ? `, ${[...info.regions][0]}` : "";
      const countText = `${info.count} ${info.count === 1 ? "deployment" : "deployments"}${regionNote}`;
      return {
        key,
        label: destinationLabelOf(key),
        detail: info.bad ? `${info.bad} needs attention` : countText,
        bad: Boolean(info.bad),
        warm: info.warm,
      };
    });

    return { destinations: builtDests, edges: [...edgeMap.values()] };
  }, [places]);

  const recompute = useCallback(() => {
    const container = mapRef.current;
    if (!container) return;
    const base = container.getBoundingClientRect();
    const next: {
      id: string;
      projectId: string;
      destKey: string;
      d: string;
      status: MapEdge["status"];
    }[] = [];

    for (const edge of edges) {
      const leftEl = projectRefs.current[edge.projectId]?.querySelector(".fg-pin");
      const rightEl = destRefs.current[edge.destKey]?.querySelector(".fg-pin");
      if (!leftEl || !rightEl) continue;
      const lr = leftEl.getBoundingClientRect();
      const rr = rightEl.getBoundingClientRect();
      const a = lr.left + lr.width / 2 - base.left;
      const b = lr.top + lr.height / 2 - base.top;
      const c = rr.left + rr.width / 2 - base.left;
      const d = rr.top + rr.height / 2 - base.top;
      const cx = (a + c) / 2;
      next.push({
        id: `${edge.projectId}::${edge.destKey}`,
        projectId: edge.projectId,
        destKey: edge.destKey,
        d: `M${a} ${b}C${cx} ${b} ${cx} ${d} ${c} ${d}`,
        status: edge.status,
      });
    }
    setWires(next);
  }, [edges]);

  useEffect(() => {
    recompute();
    const node = mapRef.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => recompute());
    ro.observe(node);
    return () => ro.disconnect();
  }, [recompute, projects, destinations]);

  if (projects.length === 0 || destinations.length === 0) {
    return null;
  }

  const litEdges = lit ? edges.filter((e) => e.projectId === lit || e.destKey === lit) : [];
  const litProjects = new Set(litEdges.map((e) => e.projectId));
  const litDests = new Set(litEdges.map((e) => e.destKey));

  return (
    <div
      ref={mapRef}
      className="fg-map"
      data-testid="project-map"
      data-lit={lit ?? undefined}
      onPointerLeave={() => setLit(null)}
    >
      <svg className="fg-wires" aria-hidden="true">
        {wires.map((wire, index) => {
          const isLit = lit === wire.projectId || lit === wire.destKey;
          return (
            <path
              key={wire.id}
              d={wire.d}
              style={{ ["--i" as string]: index }}
              // A dashed one is measured in pixels, the others as a whole.
              pathLength={wire.status === "bad" ? undefined : 1}
              className={cn(
                wire.status === "bad" ? "off" : "fresh",
                wire.status === "warm" && "warm",
                isLit && "lit",
              )}
            />
          );
        })}
      </svg>

      <div className="relative flex flex-col justify-between gap-1">
        {projects.map((project) => {
          const isLit = lit === project.id || litProjects.has(project.id);
          return (
            <Link
              key={project.id}
              ref={(el) => {
                projectRefs.current[project.id] = el;
              }}
              href={project.href}
              data-p={project.id}
              className={cn(
                "grid grid-cols-[minmax(0,1fr)_12px] items-center gap-4 rounded-[10px] px-2 py-3 -ml-2 no-underline transition-[opacity,background-color] hover:bg-sunk",
                isLit && "lit",
              )}
              onPointerEnter={() => setLit(project.id)}
              onFocus={() => setLit(project.id)}
              onBlur={() => setLit(null)}
            >
              <span className="min-w-0">
                <strong className="block truncate text-[1.05rem] font-semibold tracking-tight text-ink">
                  {project.name}
                </strong>
                <small
                  className={cn(
                    "block truncate text-sm",
                    project.mood === "bad"
                      ? "text-bad"
                      : project.mood === "warm"
                        ? "text-hot-ink"
                        : "text-ink-2",
                  )}
                >
                  {project.state}
                </small>
              </span>
              <i
                className={cn(
                  "fg-pin",
                  project.mood === "bad" && "off",
                  project.mood === "warm" && "warm",
                )}
              />
            </Link>
          );
        })}
      </div>

      <div className="col-start-3 relative flex flex-col justify-around gap-1">
        {destinations.map((dest) => {
          const isLit = lit === dest.key || litDests.has(dest.key);
          return (
            <button
              key={dest.key}
              ref={(el) => {
                destRefs.current[dest.key] = el;
              }}
              type="button"
              data-q={dest.key}
              className={cn(
                "grid grid-cols-[12px_minmax(0,1fr)] items-center gap-4 rounded-[10px] px-2 py-3 text-left transition-[opacity,background-color] hover:bg-sunk",
                isLit && "lit",
              )}
              onPointerEnter={() => setLit(dest.key)}
              onFocus={() => setLit(dest.key)}
              onBlur={() => setLit(null)}
              onClick={() => onFilterPlace?.(dest.key)}
            >
              <i className={cn("fg-pin", dest.bad && "off", !dest.bad && dest.warm && "warm")} />
              <span className="min-w-0">
                <strong className="block truncate text-[1.05rem] font-semibold tracking-tight text-ink">
                  {dest.label}
                </strong>
                <small
                  className={cn(
                    "block truncate text-sm",
                    dest.bad ? "text-bad" : dest.warm ? "text-hot-ink" : "text-ink-2",
                  )}
                >
                  {dest.detail}
                </small>
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
