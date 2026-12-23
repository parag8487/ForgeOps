// SPDX-License-Identifier: Apache-2.0
/** An AWS account and a computer as the server describes them, for the tests of the pages that show them. */
import type { CloudAccount, Computer } from "@/features/cloud/types";

export const account = (more: Partial<CloudAccount> = {}): CloudAccount => ({
  id: "a-1",
  name: "The shop",
  kind: "profile",
  profile: "work",
  role_arn: null,
  access_key_hint: null,
  account: "123456789012",
  region: "eu-central-1",
  suggested_region: "eu-central-1",
  state_bucket: "forgeops-state-123456789012-eu-central-1",
  who: "the user sam",
  root: false,
  regions: [
    {
      name: "eu-central-1",
      place: "Europe (Frankfurt)",
      resources: 7,
      compared: 1.18,
      milliseconds: 21,
    },
    {
      name: "us-east-1",
      place: "US East (N. Virginia)",
      resources: 0,
      compared: 1,
      milliseconds: 104,
    },
  ],
  domains: ["shop.example"],
  clusters: [],
  databases: [],
  resource_count: 7,
  resources_complete: true,
  not_allowed: [],
  may_not: [],
  seen_at: "2026-12-23 04:02:59.78+00",
  problem: null,
  used_by: [],
  ...more,
});

export const computer = (more: Partial<Computer> = {}): Computer => ({
  logins: {
    cli: "2.40.0",
    can_sign_in: true,
    profiles: [{ name: "work", kind: "sso", region: "eu-central-1", account: "123456789012" }],
  },
  tool: "tofu",
  version: "1.12.5",
  good: true,
  can_install: "1.12.5",
  how_to_get_the_cli: "Run winget install.",
  docker: true,
  ...more,
});

/** What `POST …` and then `GET …/cloud/actions/:id` answer for something the agent does. */
export const done = { ended: true, worked: true, result: {} };

export const plannedReport = {
  kind: "opentofu",
  plan_digest: "d".repeat(64),
  plan_had_changes: true,
  actions: [
    { address: "aws_ecs_service.web", type: "aws_ecs_service", action: "create" },
    { address: "aws_lb.web", type: "aws_lb", action: "create" },
  ],
  estimate: {
    monthly: 41.51,
    monthly_most: 60.2,
    costs: [
      {
        address: "aws_ecs_service.web",
        what: "0.25 vCPU and 0.5 GB on Fargate",
        dollars: 9.47,
      },
      { address: "aws_lb.web", what: "application load balancer", dollars: 17.45 },
    ],
    by_use: [{ address: "aws_lb.web", what: "traffic", dollars: 0.008, unit: "LCU and hour" }],
    not_priced: ["aws_wafv2_web_acl"],
  },
  healthy: false,
};
