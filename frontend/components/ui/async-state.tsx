// SPDX-License-Identifier: Apache-2.0
"use client";

import React from "react";
import Link from "next/link";
import { QueryClientContext } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { ApiProblemError } from "@/lib/api";

/**
 * The three states every live panel in this app has to render, in one place.
 *
 * It exists because the alternative is each page inventing its own, and the page that invents
 * its own is the page that renders a hardcoded array when the fetch is inconvenient — which is
 * the defect this whole route tree was built to remove. Anything reaching the network uses this.
 *
 * The error branch reads the RFC 9457 Problem Details the API client already normalises every
 * failure into, rather than printing `String(error)`. That is the point of `lib/api` doing the
 * normalisation: `title` and `detail` come from the backend's own contract, and `status` is the
 * real HTTP status, so what the user sees is what the server said.
 */

export function AsyncState({
  isPending,
  error,
  isEmpty,
  emptyMessage,
  label,
  children,
}: {
  isPending: boolean;
  error: unknown;
  isEmpty?: boolean;
  emptyMessage?: string;
  label: string;
  children: React.ReactNode;
}) {
  if (isPending) {
    return (
      <div role="status" aria-live="polite" className="fg-loading">
        <span>Loading {label}…</span>
        <i aria-hidden />
        <i aria-hidden />
        <i aria-hidden />
      </div>
    );
  }

  if (error) return <ProblemPanel error={error} label={label} />;

  if (isEmpty) {
    return (
      <div role="status" className="max-w-[65ch] py-2 text-ink-2">
        {emptyMessage ?? `There are no ${label} yet.`}
      </div>
    );
  }

  return <>{children}</>;
}

/** What a number means for the person who reads it. The server's own sentence comes first when it has one. */
function inWords(status: number | undefined): string {
  if (status === 0)
    return "ForgeOps does not answer. Check that Docker is running, then try again.";
  if (status === 404) return "It is not there any more. Somebody may have deleted it.";
  if (status === 409) return "Something else changed it at the same moment. Try again.";
  if (status === 422) return "ForgeOps could not use what it was asked for.";
  if (status === 429)
    return "That was asked too often in a short time. Wait a minute, then try again.";
  if (status === 502 || status === 503 || status === 504)
    return "A part of ForgeOps is still starting or does not answer. Wait a minute, then try again.";
  return "Something went wrong inside ForgeOps, and it is not your fault. Try again. If it stays like this, the log of the backend says why.";
}

/** Asks again for everything on this page that could not be loaded. */
function TryAgain() {
  // Not `useQueryClient`, which throws where a panel is shown without one.
  const client = React.useContext(QueryClientContext);
  const [trying, setTrying] = React.useState(false);
  if (!client) return null;
  return (
    <Button
      className="mt-4"
      size="sm"
      variant="outline"
      disabled={trying}
      onClick={() => {
        setTrying(true);
        void client
          .refetchQueries({ type: "active", predicate: (query) => query.state.status === "error" })
          .finally(() => setTrying(false));
      }}
    >
      {trying ? "Trying…" : "Try again"}
    </Button>
  );
}

/**
 * What went wrong, and what to do now.
 *
 * A 401 that arrives here could not be renewed: the client tries that once before it gives up. It is not said that the session
 * ended, because a sign-in that this installation refuses looks the same, and signing in again and again does not help then. A
 * 403 is somebody who is signed in, and the thing is either not there or not theirs. The server does not say which, so both
 * are named, with the everyday reason first.
 */
function ProblemPanel({ error, label }: { error: unknown; label: string }) {
  // `ApiTransportError extends ApiProblemError`, so this one check covers both.
  const problem = error instanceof ApiProblemError ? error.problem : null;
  const status = problem?.status;

  if (status === 401) {
    return (
      <div className="fg-panel">
        <p className="font-semibold">
          ForgeOps does not know who you are, so I cannot show {label}.
        </p>
        <p className="mt-2 text-ink-2">Signing in again is usually enough.</p>
        <p className="mt-2">
          <Link href="/login" className="font-medium underline underline-offset-4">
            Sign in
          </Link>
        </p>
        <details className="mt-3 text-sm text-ink-2">
          <summary className="cursor-pointer">It still happens after signing in</summary>
          <p className="mt-2">
            Then ForgeOps does not accept the sign-in, which is a setting of this installation.{" "}
            <code>scripts/check-oidc-reachability.py</code> finds out which one.
          </p>
        </details>
      </div>
    );
  }

  if (status === 403) {
    return (
      <div className="fg-panel">
        <p className="font-semibold">There is no {label} to show you here.</p>
        <p className="mt-2 text-ink-2">
          Either it does not exist any more, for example because the project was deleted, or your
          account may not see it. ForgeOps gives the same answer for both, so that nobody can find
          out what other people have. Signing in again does not change it.
        </p>
        <p className="mt-2">
          <Link href="/projects" className="font-medium underline underline-offset-4">
            Go to your projects
          </Link>
        </p>
      </div>
    );
  }

  return (
    <div role="alert" className="fg-note is-bad">
      <p className="font-semibold">Could not load {label}.</p>
      <p className="mt-2 text-ink-2">{problem?.detail || inWords(status)}</p>
      {status ? (
        <p className="mt-2 text-sm text-ink-2">
          Error {status}
          {problem?.title ? `: ${problem.title}` : ""}
        </p>
      ) : null}
      <TryAgain />
    </div>
  );
}
