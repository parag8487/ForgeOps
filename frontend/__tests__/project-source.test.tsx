// SPDX-License-Identifier: Apache-2.0
/** Before a project can be scored it has to be on the user's computer, and the page has to say how far that is. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlanFlow } from "@/features/engineer/PlanFlow";
import type { PlanMode } from "@/features/engineer/types";
import { ProjectSource, type ProjectSourceInfo } from "@/features/projects/ProjectSource";
import { FakeServer, Refusal } from "./support/fake-server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

const FOLDER = "C:\\Users\\sam\\New folder/shop";
const WAITING: ProjectSourceInfo = {
  state: "waiting",
  folder: FOLDER,
  repository: "octo/shop",
  agent_connected: true,
  agent_folder: "",
  files: 0,
  problem: "",
  can_fetch: true,
  busy: false,
};

let server: FakeServer;
beforeEach(() => {
  server = new FakeServer();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function show(now: Partial<ProjectSourceInfo>, element = <ProjectSource projectId="p-1" />) {
  server.on("GET /projects/:p/source", { ...WAITING, ...now }).install();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
  return userEvent.setup();
}

describe("where the project is", () => {
  it("gets a project from GitHub and says how far it is until it is read", async () => {
    const user = show({});
    server.on("POST /projects/:p/source", { ...WAITING, state: "copying", busy: true });
    expect(await screen.findByText(/still on GitHub/i)).toBeInTheDocument();
    expect(screen.getByText(/octo\/shop to C:/)).toBeInTheDocument();
    server.on("GET /projects/:p/source", { ...WAITING, state: "reading", busy: true });
    await user.click(screen.getByRole("button", { name: "Get and read the project" }));
    expect(await screen.findByText(/copying the project to your computer/i)).toBeInTheDocument();
    expect(await screen.findByText(/^reading the project/i, {}, { timeout: 4_000 })).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
    server.on("GET /projects/:p/source", { ...WAITING, state: "here", files: 12 });
    await waitFor(() => expect(screen.queryByTestId("project-source")).toBeNull(), {
      timeout: 4_000,
    });
  }, 15_000);

  it("asks for the agent first when it is not running", async () => {
    show({ agent_connected: false });
    expect(await screen.findByTestId("agent-away")).toHaveTextContent(/not running/i);
    expect(screen.getByRole("link", { name: /how to start it/i })).toHaveAttribute(
      "href",
      "/pairing?project=p-1",
    );
    expect(screen.getByRole("button", { name: "Get and read the project" })).toBeDisabled();
  });

  it("says why a copy did not work, and what to do about a folder that is in use", async () => {
    show({ state: "failed", problem: `the clone target exists and is not empty: ${FOLDER}` });
    expect(await screen.findByRole("alert")).toHaveTextContent("is not empty");
    expect(screen.getByText(/nothing in that folder was touched/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  it.each([
    [{ state: "gone" as const }, /folder of this project is gone/i, "Get it again"],
    [{ state: "gone" as const, can_fetch: false }, /put it back/i, "Read the project"],
    [{ state: "unread" as const, can_fetch: false }, /have not read this/i, "Read the project"],
    [
      { state: "empty" as const, can_fetch: false, agent_folder: "C:/other" },
      /was started for C:\/other/i,
      "Read the project",
    ],
  ])("has its own words for %o", async (now, words, button) => {
    show(now);
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: button })).toBeEnabled();
  });

  it("sends the user to the approvals when a rule asks for one", async () => {
    show({ state: "approval", can_fetch: false });
    expect(await screen.findByRole("link", { name: /go to the approvals/i })).toHaveAttribute(
      "href",
      "/approvals",
    );
  });

  it("shows what refused the button", async () => {
    const user = show({});
    server.on("POST /projects/:p/source", new Refusal(409, "No GitHub account is linked."));
    await user.click(await screen.findByRole("button", { name: "Get and read the project" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No GitHub account is linked.");
  });

  it("is said although there still is a score from before the folder was deleted", async () => {
    server
      .on("GET /projects/:p/plans", { plans: [] })
      .on("GET /generation/models", [])
      .on("GET /projects/:p/readiness", {
        score: 46,
        indexed: true,
        evaluated_paths: 16,
        categories: {},
        checks: [],
        recommendations: [],
      });
    const project = { id: "p-1", name: "Shop", repo_url: null };
    show({ state: "gone", files: 16 }, <PlanFlow project={project} />);
    expect(await screen.findByText(/folder of this project is gone/i)).toBeInTheDocument();
    expect(screen.getByTestId("plan-score")).toHaveTextContent("46");
  });

  it.each<PlanMode>(["manual", "automatic"])("is the first step in %s mode too", async (mode) => {
    server
      .on("GET /projects/:p/plans", { plans: [] })
      .on("GET /generation/models", [])
      .on("GET /projects/:p/readiness", {
        score: 0,
        indexed: false,
        evaluated_paths: 0,
        categories: {},
        checks: [],
        recommendations: [],
      });
    const project = { id: "p-1", name: "Shop", repo_url: null };
    show({}, <PlanFlow project={project} startMode={mode} />);
    expect(await screen.findByText(/still on GitHub/i)).toBeInTheDocument();
    expect(screen.queryByTestId("start-plan")).toBeNull();
  });
});
