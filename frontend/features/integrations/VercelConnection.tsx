// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * Link, inspect and disconnect a Vercel account via personal access token.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { api, ApiProblemError, queryKeys } from "@/lib/api";

export interface VercelLinkStatus {
  configured: boolean;
  connected: boolean;
  username: string | null;
  email: string | null;
  token_hint: string | null;
  last_tested_at: string | null;
  last_test_ok: boolean | null;
  last_test_detail: string;
}

export function useVercelLink() {
  return useQuery<VercelLinkStatus>({
    queryKey: queryKeys.integrations.vercel(),
    queryFn: () => api.get<VercelLinkStatus>("/integrations/vercel"),
  });
}

function describe(err: unknown): string {
  if (err instanceof ApiProblemError) {
    return err.problem.detail || err.message;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return String(err);
}

export function VercelConnection() {
  const client = useQueryClient();
  const status = useVercelLink();
  const [error, setError] = useState<string | null>(null);
  const [testSuccess, setTestSuccess] = useState<string | null>(null);
  const [token, setToken] = useState("");

  const linkWithToken = useMutation({
    mutationFn: () =>
      api.put<VercelLinkStatus>("/integrations/vercel/token", { token: token.trim() }),
    onSuccess: () => {
      setError(null);
      setTestSuccess(null);
      setToken("");
      void client.invalidateQueries({ queryKey: queryKeys.integrations.vercel() });
    },
    onError: (caught: unknown) => setError(describe(caught)),
  });

  const testConnection = useMutation({
    mutationFn: () => api.post<VercelLinkStatus>("/integrations/vercel/test"),
    onSuccess: (data) => {
      setError(null);
      setTestSuccess(`Connection verified: connected as @${data.username || "Vercel User"}`);
      void client.invalidateQueries({ queryKey: queryKeys.integrations.vercel() });
    },
    onError: (caught: unknown) => {
      setTestSuccess(null);
      setError(describe(caught));
    },
  });

  const disconnect = useMutation({
    mutationFn: () => api.delete<VercelLinkStatus>("/integrations/vercel"),
    onSuccess: () => {
      setError(null);
      setTestSuccess(null);
      void client.invalidateQueries({ queryKey: queryKeys.integrations.vercel() });
    },
    onError: (caught: unknown) => setError(describe(caught)),
  });

  if (status.isLoading) {
    return (
      <Card data-testid="vercel-link-loading">
        <CardHeader>
          <CardTitle>Vercel</CardTitle>
          <CardDescription>Checking your Vercel connection status…</CardDescription>
        </CardHeader>
      </Card>
    );
  }

  const link = status.data;
  const isConnected = link?.connected ?? false;

  if (!isConnected) {
    return (
      <Card data-testid="vercel-link-disconnected" aria-labelledby="vercel-connect-heading">
        <CardHeader>
          <CardTitle id="vercel-connect-heading">Vercel</CardTitle>
          <div>
            <Badge variant="outline">Not connected</Badge>
          </div>
          <CardDescription>
            For websites that Vercel builds and serves. ForgeOps needs an access token of yours.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-6">
          <form
            data-testid="vercel-token-form"
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              linkWithToken.mutate();
            }}
          >
            <div>
              <label htmlFor="vercel-token-input" className="fg-label">
                Vercel Access Token
              </label>
              <input
                id="vercel-token-input"
                data-testid="vercel-token-input"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={token}
                onChange={(event) => setToken(event.target.value)}
                placeholder="vcp_..."
                className="fg-field font-mono"
              />
            </div>

            <p className="fg-hint">
              Get your token from{" "}
              <a
                href="https://vercel.com/account/tokens"
                target="_blank"
                rel="noopener noreferrer"
                className="font-medium text-primary underline underline-offset-2 hover:opacity-80"
              >
                vercel.com/account/tokens →
              </a>
              . The token is encrypted and stored sealed using envelope encryption.
            </p>

            <Button
              type="submit"
              data-testid="vercel-token-submit"
              disabled={linkWithToken.isPending || token.trim().length < 10}
              className="w-full sm:w-auto whitespace-nowrap shrink-0"
            >
              {linkWithToken.isPending ? "Validating with Vercel…" : "Test & Connect Vercel"}
            </Button>
          </form>

          {error ? (
            <div data-testid="vercel-link-problem" role="alert" className="fg-note is-bad">
              {error}
            </div>
          ) : null}
        </CardContent>
      </Card>
    );
  }

  return (
    <Card data-testid="vercel-link-connected" aria-labelledby="vercel-connected-heading">
      <CardHeader>
        <CardTitle id="vercel-connected-heading">Vercel</CardTitle>
        <div>
          <Badge variant="success">Connected</Badge>
        </div>
        <CardDescription>
          Connected as @{link?.username || "Vercel User"}. Websites can be deployed there.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        <dl className="grid grid-cols-1 gap-4 border-t border-rule pt-4 sm:grid-cols-2">
          <div>
            <dt className="text-sm text-ink-2">Account</dt>
            <dd data-testid="vercel-account-name" className="mt-1">
              {link?.username ? `@${link.username}` : "Connected"}
            </dd>
          </div>
          <div>
            <dt className="text-sm text-ink-2">Token</dt>
            <dd data-testid="vercel-token-hint" className="mt-1">
              {link?.token_hint ? `••••••••${link.token_hint}` : "••••••••"}
            </dd>
          </div>
        </dl>

        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="button"
            variant="outline"
            data-testid="vercel-test-connection"
            disabled={testConnection.isPending || disconnect.isPending}
            onClick={() => testConnection.mutate()}
            className="whitespace-nowrap shrink-0"
          >
            {testConnection.isPending ? "Testing connection…" : "Test Connection"}
          </Button>
          <Button
            type="button"
            variant="outline"
            data-testid="vercel-disconnect"
            disabled={disconnect.isPending || testConnection.isPending}
            onClick={() => disconnect.mutate()}
            className="whitespace-nowrap shrink-0"
          >
            {disconnect.isPending ? "Disconnecting…" : "Disconnect Vercel"}
          </Button>
        </div>

        {testSuccess ? (
          <div
            data-testid="vercel-test-success"
            className="border-l-2 border-ink pl-4 text-xs font-medium text-ink"
          >
            {testSuccess}
          </div>
        ) : null}

        {error ? (
          <div data-testid="vercel-link-problem" role="alert" className="fg-note is-bad">
            {error}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
