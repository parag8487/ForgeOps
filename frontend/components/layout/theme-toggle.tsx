// SPDX-License-Identifier: Apache-2.0
"use client";

import { useSyncExternalStore } from "react";
import { useTheme } from "next-themes";
import { toggleThemeWithSpread } from "@/lib/view-transitions";

const emptySubscribe = () => () => undefined;

export function ThemeToggle() {
  const { theme, resolvedTheme, setTheme } = useTheme();
  const mounted = useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false,
  );
  const current = !mounted
    ? "light"
    : theme === "system"
      ? (resolvedTheme ?? "light")
      : (theme ?? "light");
  const isDark = current === "dark";
  const next = isDark ? "light" : "dark";

  return (
    <button
      type="button"
      aria-label={`Switch to ${next} theme`}
      onClick={(event) => {
        const source = event.currentTarget;
        toggleThemeWithSpread(() => setTheme(next), source);
      }}
      className="fg-bar-button"
    >
      <svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">
        <circle cx="10" cy="10" r="7" fill="none" stroke="currentColor" strokeWidth="1.6" />
        <path d={isDark ? "M10 3a7 7 0 0 0 0 14z" : "M10 3a7 7 0 0 1 0 14z"} fill="currentColor" />
      </svg>
      <span className="sr-only">Toggle theme</span>
    </button>
  );
}
