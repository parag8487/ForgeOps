// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import { useRouter, usePathname } from "next/navigation";
import { refreshAccessToken } from "@/lib/api/client";
import { getSession, subscribe } from "@/lib/session";

/**
 * Recovers a session on load, and sends an unauthenticated visitor to sign in.
 */
export function AuthBoundary({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [state, setState] = useState<"checking" | "authenticated" | "anonymous">(() =>
    getSession().isAuthenticated ? "authenticated" : "checking",
  );

  useEffect(
    () => subscribe(() => setState(getSession().isAuthenticated ? "authenticated" : "anonymous")),
    [],
  );

  useEffect(() => {
    if (state !== "checking") return;
    let cancelled = false;
    void refreshAccessToken().then((token) => {
      if (cancelled) return;
      setState(token ? "authenticated" : "anonymous");
    });
    return () => {
      cancelled = true;
    };
  }, [state]);

  useEffect(() => {
    if (state !== "anonymous") return;
    const next = encodeURIComponent(pathname || "/");
    router.replace(`/login?next=${next}`);
  }, [state, pathname, router]);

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
