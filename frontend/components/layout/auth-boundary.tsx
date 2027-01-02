// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter, usePathname } from "next/navigation";
import { ServerAway } from "@/components/layout/server-away";
import { refreshAccessToken, serverAnswered } from "@/lib/api/client";
import { getSession, subscribe } from "@/lib/session";

/** How long it waits before it asks a server that did not answer once more. */
const AGAIN_MS = 4_000;

/**
 * Recovers a session on load, and sends an unauthenticated visitor to sign in.
 *
 * Only the server can say that somebody is not signed in. When it does not answer at all, signing in cannot work either, so
 * that is said instead, and asked again until it is there.
 */
export function AuthBoundary({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [state, setState] = useState<"checking" | "authenticated" | "anonymous" | "away">(() =>
    getSession().isAuthenticated ? "authenticated" : "checking",
  );
  const [trying, setTrying] = useState(false);

  useEffect(
    () => subscribe(() => setState(getSession().isAuthenticated ? "authenticated" : "anonymous")),
    [],
  );

  const ask = useCallback(async () => {
    const token = await refreshAccessToken();
    return token ? "authenticated" : serverAnswered() ? "anonymous" : "away";
  }, []);

  useEffect(() => {
    if (state !== "checking") return;
    let cancelled = false;
    void ask().then((found) => {
      if (!cancelled) setState(found);
    });
    return () => {
      cancelled = true;
    };
  }, [state, ask]);

  useEffect(() => {
    if (state !== "away") return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      void ask().then((found) => {
        if (!cancelled) setState(found);
      });
    }, AGAIN_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [state, ask]);

  useEffect(() => {
    if (state !== "anonymous") return;
    const next = encodeURIComponent(pathname || "/");
    router.replace(`/login?next=${next}`);
  }, [state, pathname, router]);

  if (state === "away") {
    const tryNow = () => {
      setTrying(true);
      void ask()
        .then(setState)
        .finally(() => setTrying(false));
    };
    return (
      <div className="py-12">
        <ServerAway onTry={tryNow} trying={trying} />
      </div>
    );
  }

  if (state === "checking") {
    return (
      <div role="status" aria-live="polite" className="py-12 text-sm text-ink-2">
        Restoring your session…
      </div>
    );
  }

  if (state === "anonymous") {
    return (
      <div role="status" aria-live="polite" className="py-12 text-sm text-ink-2">
        Redirecting you to sign in…
      </div>
    );
  }

  return <>{children}</>;
}
