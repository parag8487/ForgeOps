// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect } from "react";
import { useSearchParams } from "next/navigation";
import { create } from "zustand";
import { persist } from "zustand/middleware";

interface CurrentProject {
  projectId: string;
  /** Projects that turned out not to be there. Known until the page is loaded again, and never written down. */
  gone: string[];
  setProjectId: (id: string) => void;
  forget: (id: string) => void;
}

/**
 * The project the user is working on, kept while they move between pages and when they come back. It can be deleted in
 * the meantime. `ProjectGuard` finds that out and has it forgotten here, for every page at once.
 */
export const useCurrentProjectStore = create<CurrentProject>()(
  persist(
    (set) => ({
      projectId: "",
      gone: [],
      // A list from a moment ago can still offer a project that was deleted since.
      setProjectId: (projectId) =>
        set((now) => (now.gone.includes(projectId) ? now : { projectId })),
      forget: (id) =>
        set((now) => ({
          projectId: now.projectId === id ? "" : now.projectId,
          gone: now.gone.includes(id) ? now.gone : [...now.gone, id],
        })),
    }),
    { name: "forgeops.current-project", partialize: ({ projectId }) => ({ projectId }) },
  ),
);

/** The project a page belongs to by its address, `/projects/<id>/…`. */
export function projectIn(pathname: string): string | null {
  return /^\/projects\/([0-9a-f-]{36})(?:\/|$)/i.exec(pathname)?.[1] ?? null;
}

/** For a page that works on one project: the one in the address (`?project=`), or the one chosen last. */
export function useProjectSelection(): [string, (id: string) => void] {
  const asked = useSearchParams()?.get("project") ?? "";
  const stored = useCurrentProjectStore((state) => state.projectId);
  const gone = useCurrentProjectStore((state) => state.gone);
  const store = useCurrentProjectStore((state) => state.setProjectId);
  const usable = gone.includes(asked) ? "" : asked;
  useEffect(() => {
    if (usable) store(usable);
  }, [usable, store]);
  const choose = useCallback((id: string) => store(id), [store]);
  // The stored one wins once the address has been taken over, so the picker still works on that page.
  return [stored || usable, choose];
}
