// SPDX-License-Identifier: Apache-2.0
"use client";

import * as React from "react";
import { usePathname } from "next/navigation";
import { positionOf } from "./nav-routes";

interface MotionProps {
  children?: React.ReactNode;
  name?: string;
  enter?: string;
  exit?: string;
  share?: string;
  update?: string;
  default?: string;
}

/** Next.js brings the React that has it. Where there is none, as in the unit tests, things change without moving. */
const Native = (React as unknown as { ViewTransition?: React.ComponentType<MotionProps> })
  .ViewTransition;

function Motion({ children, ...how }: MotionProps) {
  return Native ? <Native {...how}>{children}</Native> : <>{children}</>;
}

const useBeforePaint = typeof window === "undefined" ? React.useEffect : React.useLayoutEffect;

/**
 * The pages lie side by side in the order of the menu, so somebody moves towards the one they chose. The line of a
 * deployment, its dark stage and the sentence have names of their own and travel to where they are on the next page.
 */
export function PageMotion({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <Motion key={id} enter="fg-page" exit="fg-page" default="none">
      <div>{children}</div>
    </Motion>
  );
}

/** Which way a page lies from the one before it. Said before the movement begins. */
export function useDirection() {
  const pathname = usePathname() ?? "/";
  const before = React.useRef(pathname);
  useBeforePaint(() => {
    if (before.current === pathname) return;
    const onwards = positionOf(pathname) >= positionOf(before.current);
    const root = document.documentElement;
    root.dataset.go = onwards ? "on" : "back";
    root.toggleAttribute("data-keep", document.querySelector(".fg-main .stage") !== null);
    before.current = pathname;
  }, [pathname]);
}

/** Something that is exchanged inside a page: what was there fades into what is there now. */
export function Swap({
  id,
  children,
  className,
}: {
  /** Another one means another content. */
  id: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <Motion key={id} enter="fg-swap" exit="fg-swap" default="none">
      <div className={className}>{children}</div>
    </Motion>
  );
}

/** A state whose changes are seen to happen, for what stands inside a `Swap`. */
export function useSoftState<T>(first: T): [T, (next: T) => void] {
  const [value, setValue] = React.useState(first);
  const change = React.useCallback((next: T) => {
    React.startTransition(() => setValue(next));
  }, []);
  return [value, change];
}
