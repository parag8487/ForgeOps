// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect } from "react";
import { useSearchParams } from "next/navigation";
import { create } from "zustand";
import { persist } from "zustand/middleware";

interface CurrentProject {
  projectId: string;
  setProjectId: (id: string) => void;
}

/** The project the user is working on, kept while they move between pages and when they come back. */
export const useCurrentProjectStore = create<CurrentProject>()(
  persist((set) => ({ projectId: "", setProjectId: (projectId) => set({ projectId }) }), {
    name: "forgeops.current-project",
  }),
);

/** For a page that works on one project: the one in the address (`?project=`), or the one chosen last. */
export function useProjectSelection(): [string, (id: string) => void] {
  const asked = useSearchParams()?.get("project") ?? "";
  const stored = useCurrentProjectStore((state) => state.projectId);
  const store = useCurrentProjectStore((state) => state.setProjectId);
  useEffect(() => {
    if (asked) store(asked);
  }, [asked, store]);
  const choose = useCallback((id: string) => store(id), [store]);
  // The stored one wins once the address has been taken over, so the picker still works on that page.
  return [stored || asked, choose];
}
