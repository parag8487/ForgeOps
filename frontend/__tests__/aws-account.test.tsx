// SPDX-License-Identifier: Apache-2.0
/** Connecting an AWS account from the page, with a login that is there already before one that has to be kept. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AccountCard } from "@/features/cloud/AccountCard";
import { ConnectAws } from "@/features/cloud/ConnectAws";
import { account, computer, done } from "./support/aws";
import { FakeServer, Refusal } from "./support/fake-server";

let server: FakeServer;
beforeEach(() => {
  server = new FakeServer()
    .on("GET /projects/:p/cloud/computer", computer())
    .on("GET /projects/:p/cloud/actions/:id", done)
    .on("GET /cloud/accounts/:id", account({ resources: [], prices: [] }));
  server.install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(page: ReactElement) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {page}
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

it("signs in with the browser of the user's own computer, and keeps nothing but that", async () => {
  server
    .on("POST /projects/:p/cloud/sign-in", { change_set_id: "c-1", status: "applying" })
    .on("POST /projects/:p/cloud/accounts", account({ kind: "browser" }));
  const connected = vi.fn();
  const user = open(<ConnectAws projectId="p-1" onConnected={connected} />);
  expect(await screen.findByTestId("aws-way-browser")).toBeChecked();
  await user.click(screen.getByRole("button", { name: "Open the AWS sign-in" }));
  expect(await screen.findByText(/Sign in on the page that has opened/)).toBeInTheDocument();
  await waitFor(() => expect(connected).toHaveBeenCalled(), { timeout: 4000 });
  expect(server.made("POST", "/cloud/accounts")[0].body).toEqual({ kind: "browser" });
});

it("says why the sign-in did not work, and does not go on", async () => {
  server.on("POST /projects/:p/cloud/sign-in", { change_set_id: "c-1", status: "applying" });
  server.on("GET /projects/:p/cloud/actions/:id", {
    ended: true,
    worked: false,
    result: { error: "Nobody signed in within ten minutes." },
  });
  const user = open(<ConnectAws projectId="p-1" />);
  await user.click(await screen.findByRole("button", { name: "Open the AWS sign-in" }));
  expect(
    await screen.findByText("Nobody signed in within ten minutes.", undefined, { timeout: 4000 }),
  ).toBeInTheDocument();
  expect(server.made("POST", "/cloud/accounts")).toHaveLength(0);
});

it("takes a login that is there when the command line is too old to sign in", async () => {
  const has = computer();
  server
    .on("GET /projects/:p/cloud/computer", {
      ...has,
      logins: { ...has.logins, cli: "2.22.28", can_sign_in: false },
    })
    .on("POST /projects/:p/cloud/accounts", account());
  const user = open(<ConnectAws projectId="p-1" />);
  expect(await screen.findByTestId("aws-way-profile")).toBeChecked();
  expect(screen.getByRole("option", { name: /work · your company's sign-in/ })).toBeInTheDocument();
  await user.click(screen.getByTestId("aws-way-browser"));
  expect(screen.getByText(/2\.22\.28\. Signing in with the browser came with 2\.32/)).toBeVisible();
  expect(screen.getByText("Run winget install.")).toBeVisible();
  expect(screen.getByTestId("connect-aws-submit")).toBeDisabled();
  await user.click(screen.getByTestId("aws-way-profile"));
  await user.click(screen.getByTestId("connect-aws-submit"));
  await waitFor(() => expect(server.made("POST", "/cloud/accounts")).toHaveLength(1));
  expect(server.made("POST", "/cloud/accounts")[0].body).toEqual({
    kind: "profile",
    profile: "work",
  });
});

it("sends a key once and has forgotten it afterwards", async () => {
  let answer: unknown = new Refusal(422, "AWS does not know this access key.");
  server.on("POST /projects/:p/cloud/accounts", () => answer);
  const user = open(<ConnectAws projectId="p-1" />);
  await user.click(await screen.findByTestId("aws-way-key"));
  await user.type(screen.getByLabelText("Access key ID"), "EXAMPLEACCESSKEY01");
  const secret = screen.getByLabelText("Secret access key");
  expect(secret).toHaveAttribute("type", "password");
  await user.type(secret, "a-secret-that-is-long-enough");
  await user.click(screen.getByTestId("connect-aws-submit"));
  expect(await screen.findByText("AWS does not know this access key.")).toBeInTheDocument();
  expect(secret).toHaveValue("a-secret-that-is-long-enough"); // to be corrected and not typed again
  answer = account({ kind: "key" });
  await user.click(screen.getByTestId("connect-aws-submit"));
  await waitFor(() => expect(secret).toHaveValue(""));
  expect(server.made("POST", "/cloud/accounts")[1].body).toMatchObject({
    kind: "key",
    access_key_id: "EXAMPLEACCESSKEY01",
    secret_access_key: "a-secret-that-is-long-enough",
  });
});

it("takes the region from the account and not from anywhere else", async () => {
  server.on("PATCH /cloud/accounts/:id", account());
  const user = open(
    <AccountCard
      projectId="p-1"
      account={account({ region: null, suggested_region: "eu-central-1", state_bucket: null })}
    />,
  );
  expect(screen.getByTestId("prepare-account")).toBeDisabled(); // there is no region to make the bucket in
  expect(screen.getByTestId("aws-region")).toHaveDisplayValue("Choose one");
  expect(
    screen.getByRole("option", {
      name: "Europe (Frankfurt), eu-central-1 · 21 ms away · 18 % above the cheapest · 7 of your things are there",
    }),
  ).toBeInTheDocument();
  expect(screen.getByText(/has most of what you have already/)).toBeInTheDocument();
  await user.click(screen.getByTestId("take-suggested-region"));
  expect(server.made("PATCH", "/cloud/accounts/a-1")[0].body).toEqual({ region: "eu-central-1" });
});

it("is called what its owner calls it", async () => {
  server.on("PATCH /cloud/accounts/:id", account());
  const user = open(
    <AccountCard projectId="p-1" account={account({ name: "AWS 123456789012" })} />,
  );
  await user.click(screen.getByRole("button", { name: "Rename" }));
  const name = screen.getByLabelText("What you call this account");
  await user.clear(name);
  await user.type(name, "The shop{Enter}");
  await waitFor(() => expect(screen.queryByLabelText("What you call this account")).toBeNull());
  expect(server.made("PATCH", "/cloud/accounts/a-1")[0].body).toEqual({ name: "The shop" });
});

it("makes the one bucket it needs, when asked to", async () => {
  server.on("POST /projects/:p/cloud/accounts/:id/prepare", { change_set_id: "c-2" });
  const user = open(<AccountCard projectId="p-1" account={account({ state_bucket: null })} />);
  await user.click(screen.getByTestId("prepare-account"));
  await waitFor(() => expect(server.made("GET", "/cloud/actions/c-2")).toHaveLength(1), {
    timeout: 3000,
  });
  expect(server.made("POST", "/prepare")[0].body).toEqual({ show_everything: true });
});

it("says when somebody has deleted that bucket, and makes another one", async () => {
  server.on("POST /projects/:p/cloud/accounts/:id/prepare", { change_set_id: "c-2" });
  const user = open(<AccountCard projectId="p-1" account={account({ state_gone: true })} />);
  expect(screen.getByText(/is gone\. ForgeOps remembered in it/)).toBeInTheDocument();
  expect(screen.queryByText(/remembers what it makes/)).toBeNull();
  await user.click(screen.getByTestId("prepare-account"));
  await waitFor(() => expect(server.made("POST", "/prepare")).toHaveLength(1));
});

it("warns of what an engineer would warn of", () => {
  open(
    <AccountCard
      projectId="p-1"
      account={account({ root: true, who: "the root user", may_not: ["iam:CreateRole"] })}
    />,
  );
  expect(screen.getByText(/keep the root user for emergencies/)).toBeInTheDocument();
  expect(screen.getByText(/refuses this login iam:CreateRole/)).toBeInTheDocument();
});

it("says that EC2 is not open yet, what waits for it, and what does not", () => {
  open(
    <AccountCard
      projectId="p-1"
      account={account({
        may_not: ["ec2:CreateSecurityGroup", "ecs:CreateService"],
        not_allowed: ["networks", "prices"],
      })}
    />,
  );
  expect(screen.getByText(/EC2 is not open to this login/)).toHaveTextContent(
    /website or a function/,
  );
  expect(screen.getByText(/could not be read: networks, prices/)).toHaveTextContent(
    /without what it costs/,
  );
});

it("says nothing about what could be read", () => {
  open(<AccountCard projectId="p-1" account={account({ may_not: [], not_allowed: [] })} />);
  expect(screen.queryByText(/could not be read/)).not.toBeInTheDocument();
  expect(screen.queryByText(/EC2 is not open/)).not.toBeInTheDocument();
});

it("does not let go of an account by accident while something runs there", async () => {
  server.on("DELETE /cloud/accounts/:id", null);
  const user = open(
    <AccountCard projectId="p-1" account={account({ used_by: ["Shop / production"] })} />,
  );
  await user.click(screen.getByRole("button", { name: "Forget" }));
  expect(screen.getByText(/Shop \/ production run in this account\. They go on/)).toBeVisible();
  expect(server.made("DELETE", "/cloud/accounts")).toHaveLength(0);
  await user.click(screen.getByTestId("forget-account"));
  await waitFor(() => expect(server.made("DELETE", "/cloud/accounts/a-1")).toHaveLength(1));
});

it("finds what is in the account by name, kind or region, whoever made it", async () => {
  const whole = account({
    kind: "browser",
    resource_count: 2,
    resources_complete: false,
    resources: [
      { arn: "arn:1", type: "s3:bucket", region: "eu-central-1", name: "pictures" },
      { arn: "arn:2", type: "rds:db", region: "us-east-1", name: "orders", project: "p-1" },
    ],
    prices: [{ what: "A small container", unit: "month", dollars: 9.02 }],
  });
  server
    .on("GET /cloud/accounts/:id", whole)
    .on("POST /projects/:p/cloud/accounts/:id/prepare", { change_set_id: "c-2" });
  const user = open(<AccountCard projectId="p-1" account={whole} />);
  expect(screen.getByText(/signed in with the browser/)).toBeInTheDocument();
  await user.click(screen.getByText(/What is in it: 2 things/));
  expect(await screen.findByText("made by ForgeOps")).toBeInTheDocument();
  expect(screen.getByText("A small container")).toBeInTheDocument();
  const search = screen.getByLabelText("Search in this account");
  await user.type(search, "rds us-east");
  expect(screen.getByText("orders")).toBeInTheDocument();
  expect(screen.queryByText("pictures")).toBeNull();
  await user.clear(search);
  await user.type(search, "a queue");
  expect(screen.getByText("Nothing like that is in it.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Set it up" }));
  await waitFor(() => expect(server.made("POST", "/prepare")).toHaveLength(1));
});

it("looks again when asked to, and keeps an account that was not to be forgotten", async () => {
  server.on("POST /projects/:p/cloud/accounts/:id/look", { change_set_id: "c-3" });
  const user = open(
    <AccountCard projectId="p-1" account={account({ kind: "key", access_key_hint: "…2345" })} />,
  );
  expect(screen.getByText(/with the access key …2345/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Forget" }));
  await user.click(screen.getByRole("button", { name: "Keep it" }));
  expect(screen.queryByTestId("forget-account")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Look again" }));
  await waitFor(() => expect(server.made("POST", "/look")).toHaveLength(1));
  expect(server.made("DELETE", "/cloud/accounts")).toHaveLength(0);
});

it("asks for the token that belongs to a temporary key, and for a role in somebody else's account", async () => {
  server.on("POST /projects/:p/cloud/accounts", account({ kind: "key" }));
  const user = open(<ConnectAws projectId="p-1" />);
  await user.click(await screen.findByTestId("aws-way-key"));
  expect(screen.queryByLabelText(/Session token/)).toBeNull();
  const temporary = ["AS", "IA-MADE-UP-FOR-A-TEST"].join("");
  await user.type(screen.getByLabelText("Access key ID"), temporary);
  await user.type(screen.getByLabelText("Secret access key"), "a-secret-that-is-long-enough");
  await user.type(screen.getByLabelText(/Session token/), "the-token-of-it");
  await user.type(screen.getByLabelText("Role"), "arn:aws:iam::123456789012:role/deploy");
  await user.type(screen.getByLabelText(/External ID/), "shop-42");
  await user.click(screen.getByTestId("connect-aws-submit"));
  await waitFor(() => expect(server.made("POST", "/cloud/accounts")).toHaveLength(1));
  expect(server.made("POST", "/cloud/accounts")[0].body).toMatchObject({
    access_key_id: temporary,
    session_token: "the-token-of-it",
    role_arn: "arn:aws:iam::123456789012:role/deploy",
    external_id: "shop-42",
  });
});
