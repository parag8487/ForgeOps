// SPDX-License-Identifier: Apache-2.0
/** Where a deployment goes and the values only the user has: asked for before it runs, not after it failed. */
import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeServer, Refusal } from "./support/fake-server";

let search = "";
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(search) }));

import { EnvironmentChoice, useValues, ValuesNeeded } from "@/features/engineer/Values";
import type { Environment } from "@/features/environments/EnvironmentManager";
import { useCurrentProjectStore, useProjectSelection } from "@/lib/current-project";

const PRODUCTION = {
  id: "env-p",
  name: "live",
  kind: "production",
  requires_approval: true,
  k8s_context: null,
  position: 1,
} as unknown as Environment;
let server: FakeServer;

beforeEach(() => {
  search = "";
  server = new FakeServer()
    .on("GET /projects/:p/environments/:e/variables", { variables: [] })
    .on("GET /secrets", [])
    .install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  useCurrentProjectStore.setState({ projectId: "" });
});

function show(element: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
  return userEvent.setup();
}

function Choice() {
  const [id, setId] = useState("");
  return (
    <>
      <EnvironmentChoice projectId="p-1" value={id} onChange={setId} />
      <output>{id}</output>
    </>
  );
}

describe("where it goes", () => {
  it("is asked in words when the project has no environment, and production asks for a confirmation", async () => {
    let made: unknown[] = [];
    server
      .on("GET /projects/:p/environments", () => ({ environments: made }))
      .on("POST /projects/:p/environments", (body: object) => {
        made = [{ id: "env-1", ...body }];
        return made[0];
      });
    const user = show(<Choice />);
    await user.click(await screen.findByRole("button", { name: /the real thing/i }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("env-1"));
    expect(server.made("POST", "/environments")[0].body).toEqual({
      name: "production",
      kind: "production",
      requires_approval: true,
    });
  });

  it("starts with the first one, and says which ask for a confirmation", async () => {
    server.on("GET /projects/:p/environments", {
      environments: [
        { ...PRODUCTION, id: "env-s", name: "staging", requires_approval: false },
        PRODUCTION,
      ],
    });
    show(<Choice />);
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("env-s"));
    expect(
      screen.getByRole("option", { name: "live (asks for a confirmation)" }),
    ).toBeInTheDocument();
  });
});

describe("the values it needs", () => {
  const onPlan = vi.fn();
  function Needs({ names = ["DATABASE_URL", "STRIPE_KEY"] }: { names?: string[] }) {
    const values = useValues("p-1", PRODUCTION, names);
    return (
      <>
        <ValuesNeeded
          projectId="p-1"
          planId="plan-1"
          environment={PRODUCTION}
          values={values}
          onPlan={onPlan}
        />
        <output data-testid="lacks">{String(values.lacks(["STRIPE_KEY"]))}</output>
      </>
    );
  }
  const needs = <Needs />;

  it("asks only for what is stored nowhere, for exactly this environment", async () => {
    server
      .on("GET /projects/:p/environments/:e/variables", { variables: [{ key: "DATABASE_URL" }] })
      .on("GET /secrets", [{ key: "STRIPE_KEY", environment: "dev" }]);
    show(needs);
    // The Stripe key is stored for development, which does not help a production deployment.
    expect(await screen.findByLabelText("STRIPE_KEY")).toHaveAttribute("type", "password");
    expect(screen.getByTestId("lacks")).toHaveTextContent("true");
    expect(screen.queryByLabelText("DATABASE_URL")).toBeNull();
  });

  it("makes up what only has to be random, and nothing that somebody else gave out", async () => {
    server.on("PUT /projects/:p/environments/:e/variables", {});
    const user = show(<Needs names={["DJANGO_SECRET_KEY", "STRIPE_SECRET_KEY", "DATABASE_URL"]} />);
    await user.click(await screen.findByRole("button", { name: "Make up DJANGO_SECRET_KEY" }));
    expect(screen.queryByRole("button", { name: "Make up STRIPE_SECRET_KEY" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Make up DATABASE_URL" })).toBeNull();
    const made = (screen.getByLabelText("DJANGO_SECRET_KEY") as HTMLInputElement).value;
    expect(made).toMatch(/^[A-Za-z0-9_-]{43}$/);
    await user.click(screen.getByRole("button", { name: "Make up DJANGO_SECRET_KEY" }));
    const again = (screen.getByLabelText("DJANGO_SECRET_KEY") as HTMLInputElement).value;
    expect(again).not.toBe(made);
    await user.click(screen.getByTestId("save-values"));
    await waitFor(() => expect(server.made("PUT", "/variables")).toHaveLength(1));
    expect(server.made("PUT", "/variables")[0].body).toMatchObject({
      key: "DJANGO_SECRET_KEY",
      value: again,
      is_secret: true,
    });
  });

  it("asks nothing when everything is there, whichever of the two places it is in", async () => {
    server
      .on("GET /projects/:p/environments/:e/variables", { variables: [{ key: "DATABASE_URL" }] })
      .on("GET /secrets", [{ key: "STRIPE_KEY", environment: "prod" }]);
    show(needs);
    expect(await screen.findByText(/are stored for live/)).toBeInTheDocument();
    expect(screen.queryByTestId("values-needed")).toBeNull();
  });

  it("keeps what was typed when it could not be stored, and says why", async () => {
    server.on(
      "PUT /projects/:p/environments/:e/variables",
      new Refusal(503, "The secret store is not reachable."),
    );
    const user = show(needs);
    await user.type(await screen.findByLabelText("DATABASE_URL"), "postgres://x");
    await user.click(screen.getByTestId("save-values"));
    expect(await screen.findByText("The secret store is not reachable.")).toBeInTheDocument();
    expect(screen.getByLabelText("DATABASE_URL")).toHaveValue("postgres://x");
  });

  it("takes the user's word that it starts without one", async () => {
    server.on("PUT /plans/:p/values", { id: "plan-1", delivery: [] });
    const user = show(needs);
    await user.click(await screen.findByRole("button", { name: "It starts without STRIPE_KEY" }));
    await waitFor(() => expect(onPlan).toHaveBeenCalledWith({ id: "plan-1", delivery: [] }));
    expect(server.made("PUT", "/values")[0].body).toEqual({ not_needed: ["STRIPE_KEY"] });
  });

  it("can be left to the project's own .env file", async () => {
    const user = show(needs);
    await user.click(await screen.findByRole("button", { name: /my project's \.env file/i }));
    expect(screen.queryByLabelText("DATABASE_URL")).toBeNull();
    expect(screen.getByText(/says so if one is missing/i)).toBeInTheDocument();
    expect(screen.getByTestId("lacks")).toHaveTextContent("false");
  });
});

describe("the project being worked on", () => {
  it("follows the address, then the user's own choice", () => {
    search = "project=p-9";
    const { result } = renderHook(() => useProjectSelection());
    expect(result.current[0]).toBe("p-9");
    act(() => result.current[1]("p-2"));
    expect(result.current[0]).toBe("p-2");
  });

  it("is still there on the next page", () => {
    useCurrentProjectStore.setState({ projectId: "p-2" });
    const { result } = renderHook(() => useProjectSelection());
    expect(result.current[0]).toBe("p-2");
  });
});
