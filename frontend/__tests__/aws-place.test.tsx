// SPDX-License-Identifier: Apache-2.0
/** A plan that goes to AWS, from "no account at all" to the price, in both ways of working. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { CloudAccount, CloudPlace, Computer } from "@/features/cloud/types";
import { AutomaticStep, ManualStep } from "@/features/engineer/DeliverStep";
import type { Plan } from "@/features/engineer/types";
import { account, computer, done, plannedReport } from "./support/aws";
import { FakeServer } from "./support/fake-server";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), usePathname: () => "/" }));

const plan = {
  id: "plan-1",
  delivery: [
    {
      kind: "opentofu",
      title: "Run it on AWS",
      what_happens: "Makes the database and the service.",
      files: ["infra/main.tf"],
      settings: { cloud: "aws", directory: "infra", environment: [] },
      needs: [],
      missing: [],
    },
  ],
} as unknown as Plan;

let server: FakeServer;
let accounts: CloudAccount[];
let place: Partial<CloudPlace>;
let has: Computer;
let deployments: Record<string, unknown>[];
beforeEach(() => {
  push.mockReset();
  accounts = [];
  place = { account_id: null, region: null };
  has = computer();
  deployments = [];
  server = new FakeServer()
    .on("GET /projects/:p/environments", {
      environments: [
        { id: "e-1", name: "live", kind: "production", requires_approval: true, position: 1 },
      ],
    })
    .on("GET /cloud/accounts", () => ({ accounts }))
    .on("GET /projects/:p/cloud/places", () => ({
      environments: [{ id: "e-1", name: "live", account_name: "The shop", account: "1", ...place }],
    }))
    .on("GET /projects/:p/cloud/computer", () => has)
    .on("GET /projects/:p/cloud/actions/:id", done)
    .on("GET /projects/:p/deployments", () => ({ deployments }));
  server.install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(how: "manual" | "automatic") {
  const Step = how === "manual" ? ManualStep : AutomaticStep;
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <Step project={{ id: "p-1", name: "Shop" }} plan={plan} open onPlan={vi.fn()} />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

it("leads from no account to a place, and to the bucket and the program that are missing", async () => {
  has = computer({ tool: "", version: "", good: false });
  server
    .on("POST /projects/:p/cloud/accounts", () => {
      accounts = [account({ state_bucket: null })];
      return accounts[0];
    })
    .on("PUT /projects/:p/cloud/places/:e", (body: { account_id: string; region: string }) => {
      place = body;
      return { environments: [] };
    })
    .on("POST /projects/:p/cloud/accounts/:a/prepare", () => {
      accounts = [account()];
      return { change_set_id: "c-1" };
    })
    .on("POST /projects/:p/cloud/computer/opentofu", () => {
      has = computer();
      return { change_set_id: "c-2" };
    });
  const user = open("manual");
  const run = await screen.findByTestId("run-step-0");
  expect(run).toHaveTextContent("Work out what it makes and costs");
  expect(run).toBeDisabled();

  await user.click(await screen.findByTestId("aws-way-profile"));
  await user.click(screen.getByTestId("connect-aws-submit"));
  // The region is the account's own, and can be another one.
  expect(await screen.findByTestId("aws-region")).toHaveValue("eu-central-1");
  await user.selectOptions(screen.getByTestId("aws-region"), "us-east-1");
  await user.click(screen.getByTestId("choose-aws-place"));
  expect(await screen.findByTestId("aws-place-chosen")).toHaveTextContent(
    "live goes to US East (N. Virginia) in The shop.",
  );
  expect(server.made("PUT", "/cloud/places/e-1")[0].body).toEqual({
    account_id: "a-1",
    region: "us-east-1",
  });
  expect(run).toBeDisabled();

  await user.click(await screen.findByTestId("prepare-account"));
  await waitFor(() => expect(screen.queryByTestId("prepare-account")).toBeNull(), {
    timeout: 4000,
  });
  expect(screen.getByText(/ForgeOps can install 1\.12\.5 for its own use/)).toBeInTheDocument();
  await user.click(screen.getByTestId("install-opentofu"));
  await waitFor(() => expect(run).toBeEnabled(), { timeout: 4000 });
}, 20_000); // a whole walk through the page, on a computer that may be busy

it("shows the price where the step was started, and nothing of it is done before the yes", async () => {
  accounts = [account()];
  place = { account_id: "a-1", region: "eu-central-1" };
  server.on("POST /projects/:p/deployments", () => {
    deployments = [
      {
        id: "d-1",
        environment_id: "e-1",
        plan_id: "plan-1",
        status: "planned",
        healthy: null,
        manifests: ["infra"],
        delivery: { title: "Run it on AWS" },
        report: plannedReport,
      },
    ];
    return { deployment: deployments[0] };
  });
  server.on("POST /projects/:p/deployments/:d/apply", {});
  const user = open("manual");
  const run = await screen.findByTestId("run-step-0");
  await waitFor(() => expect(run).toBeEnabled());
  await user.click(run);
  const yes = await screen.findByTestId("agree-to-plan");
  expect(yes).toHaveTextContent("Make it for about $41.51 a month");
  expect(server.made("POST", "/apply")).toHaveLength(0);
  await user.click(yes);
  await waitFor(() => expect(server.made("POST", "/d-1/apply")).toHaveLength(1));
});

it("takes a no, and works the plan out again when somebody wants that", async () => {
  accounts = [account()];
  place = { account_id: "a-1", region: "eu-central-1" };
  const waiting = {
    id: "d-1",
    environment_id: "e-1",
    plan_id: "plan-1",
    status: "planned",
    healthy: null,
    manifests: ["infra"],
    delivery: { title: "Run it on AWS" },
    report: plannedReport,
  };
  deployments = [waiting];
  server.on("POST /projects/:p/deployments", { deployment: waiting });
  server.on("POST /projects/:p/deployments/:d/turn-down", () => {
    deployments = [{ ...waiting, status: "discarded" }];
    return deployments[0];
  });
  const user = open("manual");
  await user.click(await screen.findByRole("button", { name: "Work it out again" }));
  await waitFor(() => expect(server.made("POST", "/projects/p-1/deployments")).toHaveLength(1));
  await user.click(await screen.findByRole("button", { name: "No, leave it" }));
  await waitFor(() => expect(screen.queryByTestId("agree-to-plan")).not.toBeInTheDocument());
  expect(server.made("POST", "/apply")).toHaveLength(0);
  expect(screen.getByTestId("run-step-0")).toBeEnabled();
});

it("does not start an automatic deployment that has nowhere to go", async () => {
  accounts = [account({ region: null, suggested_region: "eu-central-1" })];
  server.on("PUT /projects/:p/cloud/places/:e", (body: { account_id: string; region: string }) => {
    place = body;
    return { environments: [] };
  });
  const user = open("automatic");
  expect(await screen.findByText(/I will stop once, show you everything/)).toBeInTheDocument();
  const start = screen.getByTestId("start-automatic");
  expect(await screen.findByTestId("choose-aws-place")).toBeDisabled();
  expect(start).toBeDisabled();
  await user.click(screen.getByTestId("take-suggested-region"));
  await user.click(screen.getByTestId("choose-aws-place"));
  await waitFor(() => expect(start).toBeEnabled());
});

it("says that Docker has to run, because the code is built with it", async () => {
  accounts = [account()];
  place = { account_id: "a-1", region: "eu-central-1" };
  has = computer({ docker: false });
  const user = open("manual");
  expect(await screen.findByText(/Docker is not running on your computer/)).toBeInTheDocument();
  expect(screen.getByTestId("run-step-0")).toBeDisabled();
  has = computer();
  await user.click(screen.getByRole("button", { name: "It runs now. Look again" }));
  await waitFor(() => expect(screen.getByTestId("run-step-0")).toBeEnabled());
});
