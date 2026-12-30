// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { useTheme } from "next-themes";
import { api, queryKeys } from "@/lib/api";
import { getSession } from "@/lib/session";
import { toggleThemeWithSpread } from "@/lib/view-transitions";
import type { ProjectPage } from "@/features/projects/types";
import { useUiStore } from "@/stores/ui-store";
import { ALL_NAV_ROUTES } from "@/components/layout/nav-routes";

interface FinderEntry {
  id: string;
  label: string;
  kind: "Page" | "Project" | "Action";
  keywords?: string;
  run: () => void;
}

/**
 * Keyboard-first command finder (Ctrl K / Cmd K).
 * Searches all 17 real pages, real projects from the API, and real actions.
 */
export function CommandFinder() {
  const open = useUiStore((s) => s.commandPaletteOpen);
  const setOpen = useUiStore((s) => s.setCommandPaletteOpen);
  const router = useRouter();
  const { theme, setTheme } = useTheme();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const projects = useQuery({
    queryKey: queryKeys.projects.list(100),
    queryFn: () => api.get<ProjectPage>("/projects?limit=100"),
    enabled: open && getSession().isAuthenticated,
    retry: false,
    staleTime: 30_000,
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(!useUiStore.getState().commandPaletteOpen);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setOpen]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open) {
      if (typeof dialog.showModal === "function" && !dialog.open) {
        dialog.showModal();
      }
      inputRef.current?.focus();
    } else if (dialog.open) {
      dialog.close();
    }
  }, [open]);

  const entries = useMemo<FinderEntry[]>(() => {
    const pageItems: FinderEntry[] = ALL_NAV_ROUTES.map((route) => ({
      id: `page:${route.href}`,
      label: route.label,
      kind: "Page",
      keywords: route.keywords,
      run: () => router.push(route.href),
    }));

    const projectItems: FinderEntry[] = (projects.data?.projects ?? []).map((p) => ({
      id: `project:${p.id}`,
      label: p.name,
      kind: "Project",
      keywords: p.repo_url ?? p.path,
      run: () => router.push(`/projects/${p.id}`),
    }));

    const actions: FinderEntry[] = [
      {
        id: "action:theme",
        label: theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
        kind: "Action",
        keywords: "theme dark light mode",
        run: () => {
          const next = theme === "dark" ? "light" : "dark";
          toggleThemeWithSpread(() => setTheme(next));
        },
      },
      {
        id: "action:deploy",
        label: "Deploy a project",
        kind: "Action",
        keywords: "new deployment plan launch",
        run: () => router.push("/deploy"),
      },
    ];

    return [...pageItems, ...actions, ...projectItems];
  }, [projects.data?.projects, router, theme, setTheme]);

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return entries;
    return entries.filter(
      (entry) =>
        entry.label.toLowerCase().includes(needle) ||
        entry.kind.toLowerCase().includes(needle) ||
        (entry.keywords ?? "").toLowerCase().includes(needle),
    );
  }, [entries, query]);

  const boundedIndex = Math.min(activeIndex, Math.max(0, matches.length - 1));

  const choose = (entry: FinderEntry | undefined) => {
    if (!entry) return;
    setQuery("");
    setActiveIndex(0);
    setOpen(false);
    entry.run();
  };

  const closeFinder = () => {
    setQuery("");
    setActiveIndex(0);
    setOpen(false);
  };

  if (!open) {
    return (
      <dialog ref={dialogRef} className="fg-palette" aria-label="Find anything" hidden>
        <input ref={inputRef} type="text" readOnly />
      </dialog>
    );
  }

  return (
    <dialog
      ref={dialogRef}
      open
      role="dialog"
      aria-label="Find anything"
      data-testid="command-finder"
      className="fg-palette fixed inset-x-0 top-0 z-50 mx-auto mt-[14vh]"
      onClose={closeFinder}
      onCancel={(e) => {
        e.preventDefault();
        closeFinder();
      }}
      onClick={(e) => {
        if (e.target === dialogRef.current) closeFinder();
      }}
    >
      <input
        ref={inputRef}
        type="text"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setActiveIndex(0);
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" && matches.length > 0) {
            e.preventDefault();
            setActiveIndex((boundedIndex + 1) % matches.length);
          } else if (e.key === "ArrowUp" && matches.length > 0) {
            e.preventDefault();
            setActiveIndex((boundedIndex - 1 + matches.length) % matches.length);
          } else if (e.key === "Enter") {
            e.preventDefault();
            choose(matches[boundedIndex]);
          } else if (e.key === "Escape") {
            e.preventDefault();
            closeFinder();
          }
        }}
        placeholder="Go to a page, project, or action"
        aria-label="Search"
        autoComplete="off"
        spellCheck={false}
        className="w-full border-0 border-b border-rule bg-transparent px-5 py-4 text-lg text-ink outline-none placeholder:text-ink-2"
      />
      <ul role="listbox" aria-label="Results" className="max-h-[340px] overflow-y-auto p-2">
        {matches.length === 0 ? (
          <li className="px-3.5 py-2.5 text-sm text-ink-2">Nothing with that name</li>
        ) : (
          matches.map((item, idx) => {
            const selected = idx === boundedIndex;
            return (
              <li
                key={item.id}
                role="option"
                aria-selected={selected}
                onMouseMove={() => setActiveIndex(idx)}
                onClick={() => choose(item)}
                className={`flex cursor-pointer items-center justify-between gap-4 rounded-[10px] px-3.5 py-2.5 text-sm ${
                  selected ? "bg-sunk text-ink" : "text-ink"
                }`}
              >
                <span className="truncate">{item.label}</span>
                <span className="shrink-0 text-xs text-ink-2">{item.kind}</span>
              </li>
            );
          })
        )}
      </ul>
    </dialog>
  );
}
