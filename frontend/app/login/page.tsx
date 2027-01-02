// SPDX-License-Identifier: Apache-2.0
"use client";

import { AppMark } from "@/components/layout/app-mark";
import { DeployLine } from "@/components/forge/DeployLine";
import { Suspense, useCallback, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { env } from "@/lib/env";
import { expectSession } from "@/lib/session";
import { Button } from "@/components/ui/button";
import { ServerAway } from "@/components/layout/server-away";

/**
 * The sign-in screen (design.md §3.5, §12.6 step 1).
 *
 * Outside `(shell)` on purpose: the shell renders the sidebar and header for a signed-in operator,
 * and wrapping a sign-in page in navigation for an app you cannot yet use is both odd and a source
 * of dead links.
 *
 * This page holds NO credential logic. There is no username field, no password field and no token
 * handling, because the browser must authenticate at the IdP rather than here — sending a secret to
 * this origin would make the application a credential intermediary, which is the whole thing
 * authorization-code flow exists to avoid. The button navigates to the backend's `/auth/login`,
 * which builds the PKCE challenge, stores the pending verifier and 302s to Authentik.
 *
 * A full navigation rather than `fetch`: the response is a cross-origin redirect to the IdP, which
 * has to become the browser's own location for the user to see a login form and for the IdP to set
 * its own session cookie.
 *
 * SPLIT INTO TWO COMPONENTS BECAUSE `useSearchParams` FORCES IT. Next.js cannot statically prerender
 * a component that reads the query string, and without a Suspense boundary `next build` fails
 * outright — "useSearchParams() should be wrapped in a suspense boundary". Neither the dev server
 * nor the unit tests surface that: it appears only in a production build, which is why the
 * boundary is here rather than discovered in a deployment.
 */
function SignInPanel() {
  const params = useSearchParams();
  const [signingIn, setSigningIn] = useState(false);

  // Preserved across the round trip so a deep link survives sign-in. `_safe_next` on the backend
  // reduces it to a same-origin absolute path, so this cannot be steered off-origin — but it is
  // also constrained here so an obviously bad value never leaves the browser.
  const raw = params.get("next");
  const next = raw && raw.startsWith("/") && !raw.startsWith("//") ? raw : "/";
  const reason = params.get("reason");

  const loginPath = process.env.NEXT_PUBLIC_OIDC_LOGIN_PATH ?? "/auth/login";
  const target = `${env.NEXT_PUBLIC_API_BASE_URL}${loginPath}?next=${encodeURIComponent(next)}`;

  // Reset if the user comes back via the history stack, so the button is not stuck disabled.
  useEffect(() => {
    const restore = () => setSigningIn(false);
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, []);

  // The button leads to the server. Without one, the browser would show its own error page instead of a reason.
  const { away, trying, tryNow } = useServerAway();

  return (
    <div className="w-full max-w-sm space-y-7">
      <div>
        <h1 className="fg-page-title">Sign in to {env.NEXT_PUBLIC_APP_NAME}</h1>
        <p className="mt-2 text-ink-2">You sign in on a page of its own, and come back here.</p>
      </div>

      {reason === "expired" ? (
        <div role="status" className="fg-note">
          Your session ended and could not be renewed. Signing in again will restore it.
        </div>
      ) : null}

      {away ? <ServerAway onTry={tryNow} trying={trying} /> : null}

      <Button
        className="h-12 w-full text-base"
        disabled={signingIn || away}
        onClick={() => {
          setSigningIn(true);
          expectSession();
          // Full navigation, not fetch: the IdP must become the browser's own location.
          // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- it is the server, not a page
          window.location.assign(target);
        }}
      >
        {signingIn ? "Opening the sign-in page…" : "Sign in"}
      </Button>

      <p className="text-sm text-ink-2">
        {next === "/" ? null : (
          <>
            After that you are back at <code>{next}</code>.{" "}
          </>
        )}
        ForgeOps never sees your password.
      </p>
    </div>
  );
}

/** How long it waits before it looks again for a server that did not answer. */
const AGAIN_MS = 4_000;

function useServerAway() {
  const [away, setAway] = useState(false);
  const [trying, setTrying] = useState(false);
  const look = useCallback(async () => {
    const there = await fetch(`${env.NEXT_PUBLIC_API_BASE_URL}/health`, { cache: "no-store" }).then(
      (answer) => answer.ok,
      () => false,
    );
    setAway(!there);
  }, []);
  const tryNow = () => {
    setTrying(true);
    void look().finally(() => setTrying(false));
  };
  useEffect(() => {
    const first = window.setTimeout(() => void look(), 0);
    return () => window.clearTimeout(first);
  }, [look]);
  useEffect(() => {
    if (!away) return;
    const timer = window.setInterval(() => void look(), AGAIN_MS);
    return () => window.clearInterval(timer);
  }, [away, look]);
  return { away, trying, tryNow };
}

/** What ForgeOps does, as the line everything in it is made of. Nothing runs here, so nothing is hot. */
const STEPS = [
  { id: "read", name: "Read" },
  { id: "ask", name: "Ask" },
  { id: "files", name: "Files" },
  { id: "checks", name: "Checks" },
];
const PLACES = [
  { id: "computer", name: "Your computer" },
  { id: "cloud", name: "Your cloud" },
  { id: "platform", name: "A platform" },
];

export default function LoginPage() {
  return (
    <main className="fg-door">
      <div className="fg-door-panel">
        <p className="fg-mark">
          <AppMark /> {env.NEXT_PUBLIC_APP_NAME}
        </p>
        <Suspense
          fallback={
            <div role="status" aria-live="polite" className="text-sm text-ink-2">
              Preparing sign-in…
            </div>
          }
        >
          <SignInPanel />
        </Suspense>
        <span aria-hidden />
      </div>
      <div className="stage fg-door-stage" aria-hidden inert>
        <p>Say what should run, and where.</p>
        <DeployLine steps={STEPS} places={PLACES} states={{}} height={260} />
      </div>
    </main>
  );
}
