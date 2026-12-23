// SPDX-License-Identifier: Apache-2.0

/** A connected cloud account, as `GET /cloud/accounts` returns it. How it signs in is a name, never a secret. */
export interface CloudAccount {
  id: string;
  name: string;
  kind: "browser" | "profile" | "key";
  profile: string | null;
  role_arn: string | null;
  access_key_hint: string | null;
  /** AWS's own number of it. */
  account: string;
  region: string | null;
  suggested_region: string | null;
  state_bucket: string | null;
  /** The bucket was there and is not any more. */
  state_gone?: boolean;
  who: string | null;
  root: boolean;
  regions: CloudRegion[];
  domains: string[];
  clusters: string[];
  databases: string[];
  resource_count: number;
  /** False while AWS only lists what has a tag or is new. */
  resources_complete: boolean;
  not_allowed: string[];
  /** Actions a deployment needs sooner or later and this login is refused. */
  may_not: string[];
  seen_at: string | null;
  problem: string | null;
  used_by?: string[];
  resources?: CloudResource[];
  prices?: { what: string; unit: string; dollars: number }[];
}

export interface CloudRegion {
  name: string;
  place: string;
  /** How much of the account is there already. */
  resources: number;
  /** What the same container costs there, with the cheapest region as 1. */
  compared?: number;
  /** There and back from the agent's computer. */
  milliseconds?: number;
}

export interface CloudResource {
  arn: string;
  type: string;
  region: string;
  name: string;
  /** The ForgeOps project that made it. */
  project?: string;
}

/** What the agent's computer has for deploying to AWS. */
export interface Computer {
  logins: {
    cli: string;
    can_sign_in: boolean;
    profiles: { name: string; kind: string; region?: string; account?: string }[] | null;
  };
  tool: string;
  version: string;
  good: boolean;
  can_install: string;
  how_to_get_the_cli: string;
  docker: boolean;
}

/** Where an environment runs. `account_id` is null while it is in no cloud. */
export interface CloudPlace {
  id: string;
  name: string;
  account_id: string | null;
  account_name: string | null;
  account: string | null;
  region: string | null;
}

/** `Europe (Frankfurt)` for a region that is known, or its name. */
export function placeName(account: CloudAccount | undefined, region: string | null): string {
  return account?.regions.find((one) => one.name === region)?.place ?? region ?? "";
}
