// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Bell } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { getSession, subscribe } from "@/lib/session";
import type { Place } from "@/features/deployments/Everywhere";

/**
 * Global notifications button in the top bar.
 * Shows only real pending approvals and places that failed or stopped.
 */
export function TopBarNotifications() {
  const [open, setOpen] = useState(false);
  const [authed, setAuthed] = useState(() => getSession().isAuthenticated);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => subscribe(() => setAuthed(getSession().isAuthenticated)), []);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const approvals = useQuery({
    queryKey: queryKeys.approvals.list("pending_approval"),
    queryFn: () =>
      api.get<{ change_sets: { id: string }[] }>("/approvals?status=pending_approval&limit=50"),
    enabled: authed,
    retry: false,
    refetchInterval: 30_000,
  });

  const everywhere = useQuery({
    queryKey: queryKeys.deployments.everywhere(),
    queryFn: () => api.get<{ places: Place[] }>("/deployments"),
    enabled: authed,
    retry: false,
    refetchInterval: 30_000,
  });

  const pendingCount = approvals.data?.change_sets.length ?? 0;
  const troubled = (everywhere.data?.places ?? []).filter((place) => {
    const status = place.running?.status ?? place.newest?.status ?? "";
    return status === "failed" || status === "degraded";
  });
  const total = pendingCount + troubled.length;

  return (
    <div ref={wrapRef} className="relative">
      <button
        type="button"
        aria-label={total > 0 ? `Notifications, ${total} need attention` : "Notifications"}
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((curr) => !curr)}
        className="fg-bar-button"
      >
        <Bell className="size-[18px]" aria-hidden />
        {total > 0 ? <span aria-hidden className="fg-dot-alert" /> : null}
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label="Notifications"
          className="fg-pop w-[min(340px,calc(100vw-32px))] max-sm:fixed max-sm:right-4 max-sm:top-[68px]"
        >
          <div className="mb-2 flex items-center justify-between px-2">
            <span className="font-medium">Needs you</span>
            <span className="fg-mono text-ink-2">{total}</span>
          </div>
          {total === 0 ? (
            <p className="px-2 py-3 text-sm text-ink-2">Nothing waits for you right now.</p>
          ) : (
            <ul className="divide-y divide-rule">
              {pendingCount > 0 ? (
                <li className="py-2.5 px-2">
                  <Link
                    href="/approvals"
                    onClick={() => setOpen(false)}
                    className="block font-medium hover:underline underline-offset-4"
                  >
                    {pendingCount} {pendingCount === 1 ? "change waits" : "changes wait"} for
                    approval
                  </Link>
                </li>
              ) : null}
              {troubled.slice(0, 5).map((place) => (
                <li
                  key={`${place.environment_id}-${(place.running ?? place.newest)?.id}`}
                  className="py-2.5 px-2"
                >
                  <Link
                    href={`/projects/${place.project_id}/deployments/${(place.running ?? place.newest)?.id}`}
                    onClick={() => setOpen(false)}
                    className="block hover:underline underline-offset-4"
                  >
                    <span className="font-medium">{place.project}</span>
                    <span className="block text-xs text-bad">
                      {place.environment}: failed or degraded
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-2 border-t border-rule pt-2 px-2 flex justify-between text-xs text-ink-2">
            <Link
              href="/approvals"
              onClick={() => setOpen(false)}
              className="hover:text-ink underline underline-offset-4"
            >
              Approvals
            </Link>
            <Link
              href="/deployments"
              onClick={() => setOpen(false)}
              className="hover:text-ink underline underline-offset-4"
            >
              Deployments
            </Link>
          </div>
        </div>
      ) : null}
    </div>
  );
}
