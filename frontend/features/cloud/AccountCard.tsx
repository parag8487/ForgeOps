// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2, RefreshCw } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { dollars } from "@/lib/money";
import { ago } from "@/lib/when";
import type { CloudAccount, CloudRegion } from "./types";
import { useAccount, useCloudActions } from "./useCloud";

const HOW: Record<CloudAccount["kind"], (account: CloudAccount) => string> = {
  browser: () => "signed in with the browser",
  profile: (a) => `with the login '${a.profile}' on your computer`,
  key: (a) => `with the access key ${a.access_key_hint ?? ""}`,
};

/** `Europe (Frankfurt) · 21 ms away · 18 % above the cheapest`: what decides between two regions. */
export function regionLabel(region: CloudRegion): string {
  const dearer = region.compared ? Math.round((region.compared - 1) * 100) : null;
  return [
    region.place === region.name ? region.name : `${region.place}, ${region.name}`,
    region.milliseconds ? `${region.milliseconds} ms away` : "",
    dearer === null ? "" : dearer <= 0 ? "the cheapest" : `${dearer} % above the cheapest`,
    region.resources > 0 ? `${region.resources} of your things are there` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

export function RegionSelect({
  account,
  value,
  onChange,
  disabled,
  label = "Region",
}: {
  account: CloudAccount;
  value: string;
  onChange: (region: string) => void;
  disabled?: boolean;
  label?: string;
}) {
  const known = account.regions.some((one) => one.name === value);
  return (
    <label className="block space-y-1.5 text-sm">
      <span className="font-medium">{label}</span>
      <select
        data-testid="aws-region"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {value === "" ? <option value="">Choose one</option> : null}
        {value !== "" && !known ? <option value={value}>{value}</option> : null}
        {account.regions.map((one) => (
          <option key={one.name} value={one.name}>
            {regionLabel(one)}
          </option>
        ))}
      </select>
    </label>
  );
}

/** One account: whose it is, where it works, what is in it, and what is missing before something can go there. */
export function AccountCard({ account, projectId }: { account: CloudAccount; projectId: string }) {
  const client = useQueryClient();
  const { look } = useCloudActions(projectId);
  const [forgetting, setForgetting] = useState(false);
  const [name, setName] = useState<string | null>(null);
  const onSettled = () => client.invalidateQueries({ queryKey: queryKeys.cloud.all });
  const change = useMutation({
    mutationFn: (what: { region: string } | { name: string }) =>
      api.patch(`/cloud/accounts/${account.id}`, what),
    onSuccess: () => setName(null),
    onSettled,
  });
  const forget = useMutation({
    mutationFn: () => api.delete(`/cloud/accounts/${account.id}?even_if_used=true`),
    onSettled,
  });
  const error = look.error ?? change.error ?? forget.error;
  const used = account.used_by ?? [];
  const closed =
    account.not_allowed.includes("networks") && account.may_not.includes("ec2:CreateSecurityGroup");
  return (
    <article
      className="space-y-4 rounded-lg border border-border p-4"
      data-testid={`aws-account-${account.account}`}
    >
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="flex flex-wrap items-center gap-2 text-sm font-semibold">
            {name === null ? (
              account.name
            ) : (
              <form
                className="flex items-center gap-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (name.trim()) change.mutate({ name: name.trim() });
                }}
              >
                <Input
                  aria-label="What you call this account"
                  autoFocus
                  maxLength={120}
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  className="h-8 w-56"
                />
                <Button size="sm" type="submit" disabled={change.isPending || !name.trim()}>
                  Save
                </Button>
              </form>
            )}
            <Badge variant={account.problem ? "destructive" : "success"}>
              {account.problem ? "Cannot sign in" : "Connected"}
            </Badge>
          </h3>
          <p className="mt-1 text-sm text-muted-foreground">
            Account {account.account}, as {account.who}, {HOW[account.kind](account)}. Looked at{" "}
            {ago(account.seen_at)}.
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={look.isPending || projectId === ""}
            onClick={() => look.mutate(account.id)}
          >
            {look.isPending ? <Loader2 className="animate-spin" /> : <RefreshCw />} Look again
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setName(name === null ? account.name : null)}
          >
            Rename
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setForgetting(true)}>
            Forget
          </Button>
        </div>
      </header>

      {account.problem ? <Problem text={account.problem} /> : null}
      {error ? <Problem text={problemText(error)} /> : null}
      {account.root ? (
        <Warning>
          This is the root user, who may do everything, closing the account included. Connect a user
          or a role of its own instead, and keep the root user for emergencies.
        </Warning>
      ) : null}
      {account.may_not.length > 0 ? (
        <Warning>
          AWS refuses this login {account.may_not.join(", ")}. A deployment that needs one of these
          stops there.
        </Warning>
      ) : null}
      {closed ? (
        <Warning>
          EC2 is not open to this login. In a new account that is usual until AWS has activated it.
          Containers, databases and load balancers have to wait for that. A website or a function
          can be deployed now.
        </Warning>
      ) : null}
      {account.not_allowed.length > 0 ? (
        <Warning>
          This could not be read: {account.not_allowed.join(", ")}.
          {account.not_allowed.includes("prices") ? " A plan is shown without what it costs." : ""}
        </Warning>
      ) : null}
      {forgetting ? (
        <div className="space-y-3 rounded-lg border border-border bg-muted/30 p-3 text-sm">
          <p>
            {used.length > 0
              ? `${used.join(", ")} run in this account. They go on running, and costing, and ForgeOps can neither show nor change them any more.`
              : "ForgeOps forgets how to sign in. Nothing in the account is changed."}
          </p>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="destructive"
              data-testid="forget-account"
              disabled={forget.isPending}
              onClick={() => forget.mutate()}
            >
              {used.length > 0 ? "Forget it anyway" : "Forget it"}
            </Button>
            <Button size="sm" variant="outline" onClick={() => setForgetting(false)}>
              Keep it
            </Button>
          </div>
        </div>
      ) : null}

      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-1.5">
          <RegionSelect
            account={account}
            value={account.region ?? ""}
            disabled={change.isPending}
            onChange={(region) => change.mutate({ region })}
            label="Usual region"
          />
          {!account.region && account.suggested_region ? (
            <SuggestedRegion account={account} onTake={(region) => change.mutate({ region })} />
          ) : null}
        </div>
        <div className="space-y-1.5 text-sm">
          <p className="font-medium">Ready for deployments</p>
          {account.state_gone ? (
            <>
              <Warning>
                The bucket {account.state_bucket} is gone. ForgeOps remembered in it what it made in
                this account, so it would make everything a second time. Look in the AWS console
                what is left of your projects and delete it there first.
              </Warning>
              <Prepare account={account} projectId={projectId} />
            </>
          ) : account.state_bucket ? (
            <p className="flex items-start gap-2 text-muted-foreground">
              <Check className="mt-0.5 size-4 shrink-0 text-emerald-600" />
              ForgeOps remembers what it makes in the private bucket {account.state_bucket}.
            </p>
          ) : (
            <Prepare account={account} projectId={projectId} />
          )}
        </div>
      </div>
      <Inside account={account} projectId={projectId} />
    </article>
  );
}

const Warning = ({ children }: { children: React.ReactNode }) => (
  <p className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">{children}</p>
);

/** Where most of the account is, or else the closest one, for a login that names no region itself. */
export function SuggestedRegion({
  account,
  onTake,
}: {
  account: CloudAccount;
  onTake: (region: string) => void;
}) {
  const region = account.regions.find((one) => one.name === account.suggested_region);
  if (!region) return null;
  return (
    <p className="text-xs text-muted-foreground">
      Your login names none. {region.place}{" "}
      {region.resources > 0 ? "has most of what you have already" : "is the closest to you"}.{" "}
      <button
        type="button"
        data-testid="take-suggested-region"
        className="font-medium text-foreground underline underline-offset-4"
        onClick={() => onTake(region.name)}
      >
        Take it
      </button>
    </p>
  );
}

/** The one thing ForgeOps needs in an account for itself. */
export function Prepare({ account, projectId }: { account: CloudAccount; projectId: string }) {
  const { prepare } = useCloudActions(projectId);
  return (
    <div className="space-y-2 text-sm">
      <p className="text-muted-foreground">
        One private bucket is missing, in which OpenTofu remembers what it has made. It costs less
        than a cent a month.
      </p>
      {prepare.error ? <Problem text={problemText(prepare.error)} /> : null}
      <Button
        size="sm"
        data-testid="prepare-account"
        disabled={prepare.isPending || !account.region || projectId === ""}
        onClick={() => prepare.mutate({ id: account.id, everything: true })}
      >
        {prepare.isPending ? "Making it…" : "Make the bucket"}
      </Button>
    </div>
  );
}

const SHOWN = 100;

/** Everything AWS lists in the account, whoever made it. */
function Inside({ account, projectId }: { account: CloudAccount; projectId: string }) {
  const [open, setOpen] = useState(false);
  const [wanted, setWanted] = useState("");
  const { prepare } = useCloudActions(projectId);
  const whole = useAccount(account.id, open);
  const found = useMemo(() => {
    const words = wanted.toLowerCase().split(/\s+/).filter(Boolean);
    return (whole.data?.resources ?? []).filter((one) =>
      words.every((word) => `${one.name} ${one.type} ${one.region}`.toLowerCase().includes(word)),
    );
  }, [whole.data, wanted]);
  return (
    <details className="text-sm" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">
        What is in it: {account.resource_count} {account.resource_count === 1 ? "thing" : "things"}
        {account.domains.length > 0 ? `, and the domains ${account.domains.join(", ")}` : ""}
      </summary>
      <div className="mt-3 space-y-3">
        {!account.resources_complete ? (
          <p className="text-muted-foreground">
            AWS lists only what is new or has a tag until its Resource Explorer is set up. That is
            free and takes some hours.{" "}
            {account.region ? (
              <button
                type="button"
                className="underline underline-offset-4"
                disabled={prepare.isPending}
                onClick={() => prepare.mutate({ id: account.id, everything: true })}
              >
                {prepare.isPending ? "Setting it up…" : "Set it up"}
              </button>
            ) : null}
          </p>
        ) : null}
        {prepare.error ? <Problem text={problemText(prepare.error)} /> : null}
        <Input
          aria-label="Search in this account"
          placeholder="Search by name, kind or region"
          value={wanted}
          onChange={(event) => setWanted(event.target.value)}
          className="max-w-md"
        />
        {whole.isPending ? (
          <p className="text-muted-foreground">Loading…</p>
        ) : (
          <div className="max-h-80 overflow-auto rounded-md border border-border">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-muted">
                <tr>
                  <th className="px-3 py-2 font-medium">Name</th>
                  <th className="px-3 py-2 font-medium">Kind</th>
                  <th className="px-3 py-2 font-medium">Region</th>
                </tr>
              </thead>
              <tbody>
                {found.slice(0, SHOWN).map((one) => (
                  <tr key={one.arn} className="border-t border-border" title={one.arn}>
                    <td className="px-3 py-1.5">
                      {one.name}
                      {one.project ? (
                        <Badge variant="outline" className="ml-2">
                          made by ForgeOps
                        </Badge>
                      ) : null}
                    </td>
                    <td className="px-3 py-1.5 text-muted-foreground">{one.type}</td>
                    <td className="px-3 py-1.5 text-muted-foreground">{one.region}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {found.length === 0 ? (
              <p className="p-3 text-muted-foreground">
                {wanted ? "Nothing like that is in it." : "It is empty."}
              </p>
            ) : null}
          </div>
        )}
        {found.length > SHOWN ? (
          <p className="text-xs text-muted-foreground">
            {SHOWN} of {found.length} are shown. Search for the others.
          </p>
        ) : null}
        {whole.data?.prices && whole.data.prices.length > 0 ? (
          <details>
            <summary className="cursor-pointer text-muted-foreground">
              What the usual building blocks cost there
            </summary>
            <ul className="mt-2 grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
              {whole.data.prices.map((one) => (
                <li key={one.what} className="flex justify-between gap-3">
                  <span className="text-muted-foreground">{one.what}</span>
                  <span className="shrink-0 tabular-nums">
                    {dollars(one.dollars)} a {one.unit}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </div>
    </details>
  );
}
