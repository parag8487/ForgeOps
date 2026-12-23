// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { Cloud, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import type { Environment } from "@/features/environments/EnvironmentManager";
import { Prepare, RegionSelect, SuggestedRegion } from "./AccountCard";
import { ConnectAws } from "./ConnectAws";
import { placeName } from "./types";
import { useAccounts, useCloudActions, useComputer, usePlaces } from "./useCloud";

/** Whether an environment can be deployed to AWS now, and what is missing when it cannot. */
export function useAwsPlace(
  projectId: string,
  environment: Environment | undefined,
  needed: boolean,
) {
  const accounts = useAccounts(needed);
  const places = usePlaces(projectId, needed);
  const computer = useComputer(projectId, needed);
  const place = places.data?.environments.find((one) => one.id === environment?.id);
  const account = accounts.data?.accounts.find((one) => one.id === place?.account_id);
  return {
    needed,
    accounts,
    places,
    computer,
    place,
    account,
    ready:
      !needed ||
      (account !== undefined &&
        Boolean(place?.region) &&
        Boolean(account.state_bucket) &&
        !account.state_gone &&
        computer.data?.good === true &&
        computer.data.docker),
  };
}

export type AwsPlaceState = ReturnType<typeof useAwsPlace>;

/**
 * Where an environment runs in AWS, asked for right where it is needed: an account when there is none, the region, and
 * whatever the account or the computer still lacks. Each of them is one button and not a page of instructions.
 */
export function AwsPlace({
  projectId,
  environment,
  at,
}: {
  projectId: string;
  environment: Environment | undefined;
  at: AwsPlaceState;
}) {
  const [moving, setMoving] = useState(false);
  const { installTofu } = useCloudActions(projectId);
  if (!at.needed || !environment) return null;
  if (at.accounts.error || at.places.error) {
    return <Problem text={problemText(at.accounts.error ?? at.places.error)} />;
  }
  if (at.accounts.isPending || at.places.isPending) return null;
  const list = at.accounts.data.accounts;
  const has = at.computer.data;
  return (
    <section
      aria-label="In AWS"
      data-testid="aws-place"
      className="space-y-4 rounded-lg border border-border p-4"
    >
      <h3 className="flex items-center gap-2 text-sm font-semibold">
        <Cloud className="size-4" /> In AWS
      </h3>
      {list.length === 0 ? (
        <ConnectAws projectId={projectId} />
      ) : at.account && at.place?.region && !moving ? (
        <p className="text-sm" data-testid="aws-place-chosen">
          {environment.name} goes to <strong>{placeName(at.account, at.place.region)}</strong> in{" "}
          <strong>{at.account.name}</strong>.{" "}
          <button
            type="button"
            className="text-muted-foreground underline underline-offset-4"
            onClick={() => setMoving(true)}
          >
            Choose another place
          </button>
        </p>
      ) : (
        <Chooser
          projectId={projectId}
          environment={environment}
          at={at}
          onDone={() => setMoving(false)}
        />
      )}
      {at.account && (!at.account.state_bucket || at.account.state_gone) ? (
        <Prepare account={at.account} projectId={projectId} />
      ) : null}
      {at.computer.error ? <Problem text={problemText(at.computer.error)} /> : null}
      {has && !has.good ? (
        <div className="space-y-2 text-sm">
          <p className="text-muted-foreground">
            {has.tool
              ? `The ${has.tool} on your computer is ${has.version || "of an unknown version"}, and it has to be 1.11 or newer.`
              : "OpenTofu, the program that makes things in AWS from a description, is not on your computer."}{" "}
            ForgeOps can install {has.can_install} for its own use. It is free, and nothing else on
            your computer changes.
          </p>
          {installTofu.error ? <Problem text={problemText(installTofu.error)} /> : null}
          <Button
            size="sm"
            data-testid="install-opentofu"
            disabled={installTofu.isPending}
            onClick={() => installTofu.mutate()}
          >
            {installTofu.isPending ? "Installing…" : "Install OpenTofu"}
          </Button>
        </div>
      ) : null}
      {has && !has.docker ? (
        <div className="space-y-2 text-sm">
          <p>
            Docker is not running on your computer. Your code is built with it, so start it first.
          </p>
          <Button size="sm" variant="outline" onClick={() => void at.computer.refetch()}>
            {at.computer.isFetching ? "Looking…" : "It runs now. Look again"}
          </Button>
        </div>
      ) : null}
    </section>
  );
}

function Chooser({
  projectId,
  environment,
  at,
  onDone,
}: {
  projectId: string;
  environment: Environment;
  at: AwsPlaceState;
  onDone: () => void;
}) {
  const accounts = at.accounts.data?.accounts ?? [];
  const [picked, setPicked] = useState({ account: "", region: "" });
  const [another, setAnother] = useState(false);
  const { choosePlace } = useCloudActions(projectId);
  const account =
    accounts.find((one) => one.id === (picked.account || at.place?.account_id)) ?? accounts[0];
  const region = picked.region || at.place?.region || account.region || "";
  if (another) {
    return (
      <ConnectAws
        projectId={projectId}
        onConnected={(made) => {
          setPicked({ account: made.id, region: made.region ?? "" });
          setAnother(false);
        }}
      />
    );
  }
  return (
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block space-y-1.5 text-sm">
          <span className="font-medium">Account</span>
          <select
            data-testid="aws-account"
            value={account.id}
            onChange={(event) => setPicked({ account: event.target.value, region: "" })}
            className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {accounts.map((one) => (
              <option key={one.id} value={one.id}>
                {one.name} ({one.account})
              </option>
            ))}
          </select>
        </label>
        <RegionSelect
          account={account}
          value={region}
          onChange={(next) => setPicked({ account: account.id, region: next })}
        />
      </div>
      {region === "" ? (
        <SuggestedRegion
          account={account}
          onTake={(next) => setPicked({ account: account.id, region: next })}
        />
      ) : null}
      {choosePlace.error ? <Problem text={problemText(choosePlace.error)} /> : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button
          size="sm"
          data-testid="choose-aws-place"
          disabled={choosePlace.isPending || region === ""}
          onClick={() =>
            choosePlace.mutate(
              { environmentId: environment.id, accountId: account.id, region },
              { onSuccess: onDone },
            )
          }
        >
          {choosePlace.isPending ? <Loader2 className="animate-spin" /> : null}
          Put {environment.name} there
        </Button>
        <button
          type="button"
          className="text-xs text-muted-foreground underline underline-offset-4"
          onClick={() => setAnother(true)}
        >
          Connect another account
        </button>
      </div>
    </div>
  );
}
