// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { clearSession, forgetSession, getSession, subscribe } from "@/lib/session";
import { Button } from "@/components/ui/button";

/**
 * Sign out. Calls the server first so the httpOnly refresh cookie is revoked,
 * then clears local state regardless of response.
 */
export function SignOutButton() {
  const router = useRouter();
  const [signedIn, setSignedIn] = useState(() => getSession().isAuthenticated);
  const [pending, setPending] = useState(false);

  useEffect(() => subscribe(() => setSignedIn(getSession().isAuthenticated)), []);

  if (!signedIn) return null;

  return (
    <Button
      variant="outline"
      size="sm"
      disabled={pending}
      onClick={async () => {
        setPending(true);
        try {
          await api.post("/auth/logout");
        } catch {
          // Local session is still cleared so this tab drops credentials.
        } finally {
          forgetSession();
          clearSession();
          setPending(false);
          router.replace("/login");
        }
      }}
    >
      {pending ? "Signing out…" : "Sign out"}
    </Button>
  );
}
