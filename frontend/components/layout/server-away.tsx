// SPDX-License-Identifier: Apache-2.0
"use client";

import { Button } from "@/components/ui/button";

/** The page is there and the server behind it is not. Said as that, because it is no question of signing in. */
export function ServerAway({ onTry, trying = false }: { onTry: () => void; trying?: boolean }) {
  return (
    <div role="alert" className="fg-note is-bad max-w-[65ch]" data-testid="server-away">
      <p className="font-semibold">ForgeOps is not answering.</p>
      <p className="mt-2 text-ink-2">
        This page is open, but the server behind it does not answer. Most often Docker is not
        running, or ForgeOps is still starting. Start Docker and wait a minute. I keep trying, and
        go on by myself as soon as it answers.
      </p>
      <Button className="mt-4" size="sm" variant="outline" onClick={onTry} disabled={trying}>
        {trying ? "Trying…" : "Try again now"}
      </Button>
    </div>
  );
}
