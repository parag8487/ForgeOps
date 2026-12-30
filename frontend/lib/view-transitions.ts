// SPDX-License-Identifier: Apache-2.0

interface ViewTransitionLike {
  ready: Promise<void>;
  finished: Promise<void>;
}

type DocWithViewTransition = Document & {
  startViewTransition?: (update: () => void) => ViewTransitionLike;
};

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

/** Runs a DOM update inside a View Transition when supported and motion is allowed. */
export function runViewTransition(update: () => void): ViewTransitionLike | null {
  if (typeof document === "undefined" || document.hidden || prefersReducedMotion()) {
    update();
    return null;
  }
  const doc = document as DocWithViewTransition;
  if (typeof doc.startViewTransition !== "function") {
    update();
    return null;
  }
  const transition = doc.startViewTransition(update);
  transition.ready.catch(() => undefined);
  transition.finished.catch(() => undefined);
  return transition;
}

/** Switches light/dark theme spreading outward in a circle from the clicked control. */
export function toggleThemeWithSpread(apply: () => void, source?: HTMLElement | null): void {
  if (typeof document === "undefined") {
    apply();
    return;
  }
  const root = document.documentElement;
  const rect = source?.getBoundingClientRect();
  const x = rect ? rect.left + rect.width / 2 : window.innerWidth / 2;
  const y = rect ? rect.top + rect.height / 2 : 0;
  root.style.setProperty("--tx", `${x}px`);
  root.style.setProperty("--ty", `${y}px`);
  root.classList.add("theming");
  const transition = runViewTransition(apply);
  const cleanup = () => root.classList.remove("theming");
  if (transition) {
    transition.finished.then(cleanup, cleanup);
  } else {
    cleanup();
  }
}

/** Route order corresponding to the four primary top-bar tabs. */
const PRIMARY_ORDER = ["/", "/deploy", "/deployments", "/projects"] as const;

export function tabIndexOf(pathname: string): number {
  if (pathname === "/") return 0;
  if (/^\/(deploy|projects\/[^/]+\/deploy)(\/|$)/.test(pathname)) return 1;
  if (/^\/(deployments|projects\/[^/]+\/(deployments|autonomous-deploy))(\/|$)/.test(pathname)) {
    return 2;
  }
  if (pathname.startsWith("/projects")) return 3;
  return PRIMARY_ORDER.length;
}
