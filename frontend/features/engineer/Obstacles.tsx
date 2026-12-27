// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { api, queryKeys } from "@/lib/api";

interface Obstacle {
  code: string;
  what: string;
  instead: string;
  open: { path: string; label: string } | null;
}

/** What can still be put right on the way to the last step, and would only disturb before it. */
const LATER = ["no-agent", "no-github", "no-vercel", "no-cloudflare", "old-agent"];

/** What would stop this plan, said before anybody waits for it to fail, with what to do instead. */
export function Obstacles({
  planId,
  environmentId,
  early = false,
}: {
  planId: string;
  environmentId?: string;
  /** Only what no later step can put right. */
  early?: boolean;
}) {
  const check = useQuery({
    queryKey: [...queryKeys.plans.all, "check", planId, environmentId ?? ""],
    queryFn: () =>
      api.get<{ obstacles: Obstacle[] }>(
        `/plans/${planId}/check${environmentId ? `?environment_id=${environmentId}` : ""}`,
      ),
    retry: false,
  });
  const found = (check.data?.obstacles ?? []).filter((one) => !early || !LATER.includes(one.code));
  if (found.length === 0) return null;
  return (
    <section
      aria-label="What would stop this"
      data-testid="obstacles"
      className="space-y-3 rounded-lg border border-amber-500/50 bg-amber-500/5 p-4 text-sm"
    >
      <h3 className="flex items-center gap-2 font-semibold">
        <TriangleAlert className="size-4 text-amber-600" /> This would not work yet
      </h3>
      <ul className="space-y-3">
        {found.map((one) => (
          <li key={one.code + one.what} className="space-y-1">
            <p>{one.what}</p>
            <p className="text-muted-foreground">{one.instead}</p>
            {one.open ? (
              <Link
                href={one.open.path}
                className="inline-block font-medium underline underline-offset-4"
              >
                {one.open.label}
              </Link>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
