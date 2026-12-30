// SPDX-License-Identifier: Apache-2.0
"use client";

import { useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { getSession, subscribe } from "@/lib/session";
import { AppHeader } from "./app-header";
import { TopBarNotifications } from "./top-bar-notifications";

/** The bar with what it has to ask for: how many changes wait for a decision. */
export function ShellHeader() {
  const signedIn = useSyncExternalStore(
    subscribe,
    () => getSession().isAuthenticated,
    () => false,
  );
  const approvals = useQuery({
    queryKey: queryKeys.approvals.list("pending_approval"),
    queryFn: () =>
      api.get<{ change_sets: { id: string }[] }>("/approvals?status=pending_approval&limit=50"),
    enabled: signedIn,
    retry: false,
  });
  return (
    <AppHeader
      waiting={approvals.data?.change_sets?.length ?? 0}
      notificationsSlot={<TopBarNotifications />}
    />
  );
}
