// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { api, queryKeys } from "@/lib/api";

interface CloudflareStatus {
  connected: boolean;
  account: string | null;
  token_hint: string | null;
}

/** A Cloudflare account, for websites on Cloudflare Pages. */
export function CloudflareConnection() {
  const client = useQueryClient();
  const [token, setToken] = useState("");
  const [account, setAccount] = useState("");
  const status = useQuery({
    queryKey: queryKeys.integrations.cloudflare(),
    queryFn: () => api.get<CloudflareStatus>("/integrations/cloudflare"),
  });
  const changed = () => {
    void client.invalidateQueries({ queryKey: queryKeys.integrations.cloudflare() });
    void client.invalidateQueries({ queryKey: queryKeys.plans.all });
  };
  const connect = useMutation({
    mutationFn: () =>
      api.put<CloudflareStatus>("/integrations/cloudflare/token", {
        token: token.trim(),
        account_id: account.trim(),
      }),
    onSuccess: () => {
      setToken("");
      changed();
    },
  });
  const disconnect = useMutation({
    mutationFn: () => api.delete<CloudflareStatus>("/integrations/cloudflare"),
    onSuccess: changed,
  });
  const connected = status.data?.connected === true;
  return (
    <Card data-testid="cloudflare-connection">
      <CardHeader>
        <div className="flex items-center justify-between">
          <CardTitle className="text-lg font-semibold">Cloudflare Pages</CardTitle>
          <Badge variant={connected ? "success" : "outline"}>
            {connected ? "Connected" : "Not connected"}
          </Badge>
        </div>
        <CardDescription>
          For websites whose finished files need no server. Your computer builds them, and
          Cloudflare serves them.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {status.error ? <Problem text={problemText(status.error)} /> : null}
        {connected ? (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p>
              {status.data?.account}, with a token that ends in{" "}
              <code>…{status.data?.token_hint}</code>
            </p>
            <Button
              variant="outline"
              size="sm"
              disabled={disconnect.isPending}
              data-testid="cloudflare-disconnect"
              onClick={() => disconnect.mutate()}
            >
              Disconnect
            </Button>
          </div>
        ) : (
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              connect.mutate();
            }}
          >
            <p className="text-muted-foreground">
              Make a token at{" "}
              <a
                href="https://dash.cloudflare.com/profile/api-tokens"
                target="_blank"
                rel="noreferrer"
                className="font-medium text-foreground underline underline-offset-4"
              >
                dash.cloudflare.com
              </a>{" "}
              with one permission: Account, Cloudflare Pages, Edit. It is sealed here and never
              shown again.
            </p>
            <label className="block max-w-md space-y-1.5">
              <span className="font-medium">Token</span>
              <Input
                type="password"
                autoComplete="off"
                data-testid="cloudflare-token"
                value={token}
                onChange={(event) => setToken(event.target.value)}
              />
            </label>
            <label className="block max-w-md space-y-1.5">
              <span className="font-medium">
                Account id, only if the token has several accounts
              </span>
              <Input
                autoComplete="off"
                value={account}
                onChange={(event) => setAccount(event.target.value)}
              />
            </label>
            <Button type="submit" disabled={connect.isPending || token.trim().length < 20}>
              {connect.isPending ? "Asking Cloudflare…" : "Connect"}
            </Button>
          </form>
        )}
        {connect.error ? <Problem text={problemText(connect.error)} /> : null}
        {disconnect.error ? <Problem text={problemText(disconnect.error)} /> : null}
      </CardContent>
    </Card>
  );
}
