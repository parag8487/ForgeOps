// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Limits {
  reached: { model: string; requests: number | null; back_at: string | null }[];
  models: number;
  nothing_left: boolean;
}

/** Where somebody waits for a model and wonders why. When none is left, it is said on every page. */
const THINKING_PAGES = /^\/(deploy|deployments|generation|models|projects\/)/;

/** The limit of the AI key, said at the top as soon as it is reached, instead of a wait nobody understands. */
export function AiLimitNotice() {
  const pathname = usePathname();
  const { data } = useQuery({
    queryKey: queryKeys.ai.limits(),
    queryFn: () => api.get<Limits>("/ai/limits"),
    refetchInterval: 20_000,
    retry: false,
  });
  if (!data || data.reached.length === 0) return null;
  if (!data.nothing_left && !THINKING_PAGES.test(pathname)) return null;
  const names = data.reached.map((one) => one.model).join(", ");
  const requests = data.reached.find((one) => one.requests)?.requests;
  const back = data.reached
    .flatMap((one) => (one.back_at ? [new Date(one.back_at)] : []))
    .sort((a, b) => a.getTime() - b.getTime())[0];
  return (
    <div
      role={data.nothing_left ? "alert" : "status"}
      data-testid="ai-limit"
      className={cn(
        "mb-6 flex items-start gap-2.5 rounded-lg border px-4 py-3 text-sm",
        data.nothing_left
          ? "border-rose-500/50 bg-rose-500/10"
          : "border-amber-500/40 bg-amber-500/10",
      )}
    >
      <Gauge className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0 space-y-1">
        <p className="font-medium">
          {data.nothing_left
            ? "The limit of your AI key is reached. The engineer cannot think any further for now."
            : `The limit of your AI key is reached for ${data.reached.length} of ${data.models} models.`}
        </p>
        <p className="text-muted-foreground">
          {names}
          {requests ? ` (${requests} requests a day for each with a free key)` : ""}.{" "}
          {back ? `Back at about ${when(back)}. ` : ""}
          {data.nothing_left
            ? "What was done until now stays. "
            : "The others go on, which can take longer and be less exact. "}
          <Link href="/models" className="font-medium text-foreground underline underline-offset-4">
            Use another key
          </Link>
        </p>
      </div>
    </div>
  );
}

function when(date: Date): string {
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return date.toDateString() === new Date().toDateString() ? time : `${time} tomorrow`;
}
