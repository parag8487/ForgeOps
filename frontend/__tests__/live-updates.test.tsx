// SPDX-License-Identifier: Apache-2.0
/** What changes on the server is on the page without a reload, and what the engineer is told to do is done. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeServer, Frames, LiveFrames, Refusal } from "./support/fake-server";

let pathname = "/deployments";
const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push, replace: vi.fn() }),
}));

import { Everywhere } from "@/features/deployments/Everywhere";
import { Gates } from "@/features/deployments/Gates";
import { Obstacles } from "@/features/engineer/Obstacles";
import { EngineerPanel } from "@/features/engineer/EngineerPanel";
import { LiveUpdates } from "@/features/live/LiveUpdates";
import { useCurrentProjectStore } from "@/lib/current-project";
import { clearSession, setSession } from "@/lib/session";

const PROJECT = "22222222-2222-2222-2222-222222222222";
const one = (more: object = {}) => ({
  id: "d1",
  status: "applied",
  healthy: true,
  kind: "vercel",
  title: "Put the site online",
  address: "https://shop.vercel.app",
  monthly: null,
  error: null,
  created_at: "2026-12-27T11:38:00Z",
  completed_at: "2026-12-27T11:38:33Z",
  ...more,
});
const place = (running: object | null, newest: object) => ({
  project_id: PROJECT,
  project: "Shop",
  environment_id: "e1",
  environment: "live",
  environment_kind: "production",
  account: null,
  region: null,
  deployments: 1,
  running,
  newest,
});

let server: FakeServer;
let stream: LiveFrames;
beforeEach(() => {
  pathname = "/deployments";
  push.mockReset();
  localStorage.clear();
  setSession("a.b.c", { subject: "me", sessionId: null, role: "admin" });
  useCurrentProjectStore.setState({ projectId: PROJECT, gone: [] });
  Element.prototype.scrollIntoView = vi.fn();
  stream = new LiveFrames();
  server = new FakeServer()
    .on("GET /live", stream)
    .on("GET /deployments", { places: [] })
    .on("POST /engineer/observe", { remark: null, why: "nothing_new" })
    .install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  clearSession();
});

function show(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{page}</QueryClientProvider>);
  return userEvent.setup();
}
const change = (more: object) => ({
  topic: "deployments",
  id: "d1",
  project_id: PROJECT,
  gone: false,
  say: null,
  ...more,
});
const say = (text: string, path = "/deployments/x") => ({
  kind: "well_done",
  text,
  because: "",
  open: { path, label: "Open" },
});

describe("what changes", () => {
  it("is on the page at once, and the engineer says it", async () => {
    show(
      <>
        <LiveUpdates />
        <EngineerPanel />
        <Everywhere />
      </>,
    );
    expect(await screen.findByText("Nothing has been deployed yet.")).toBeInTheDocument();
    server.on("GET /deployments", { places: [place(one(), one())] });
    act(() => stream.say("progress", { changes: [change({ say: say("Shop runs now.") })] }));
    expect(await screen.findByRole("link", { name: /shop\.vercel\.app/ })).toHaveAttribute(
      "href",
      "https://shop.vercel.app",
    );
    expect(await screen.findByTestId("engineer-remark")).toHaveTextContent("Shop runs now.");
    expect(server.made("POST", "/engineer/ask")).toHaveLength(0);
  });

  it("does not cover the page it is about", async () => {
    pathname = "/projects/x/run";
    const user = show(
      <>
        <LiveUpdates />
        <EngineerPanel />
      </>,
    );
    await waitFor(() => expect(server.made("GET", "/live")).toHaveLength(1));
    act(() =>
      stream.say("progress", {
        changes: [change({ topic: "runs", say: say("It has started.", "/projects/x/run") })],
      }),
    );
    await user.click(await screen.findByTestId("engineer-open"));
    expect(await screen.findByText("It has started.")).toBeInTheDocument();
    expect(screen.queryByTestId("engineer-remark")).not.toBeInTheDocument();
  });

  it("makes the page forget a project that somebody deleted elsewhere", async () => {
    show(<LiveUpdates />);
    await waitFor(() => expect(server.made("GET", "/live")).toHaveLength(1));
    act(() =>
      stream.say("progress", {
        changes: [change({ topic: "projects", id: PROJECT, gone: true })],
      }),
    );
    await waitFor(() => expect(useCurrentProjectStore.getState().projectId).toBe(""));
  });
});

describe("the engineer who is told to do something", () => {
  const store = (ask: boolean) => ({
    id: "a1",
    label: "Fill in test values for ABLY_KEY",
    calls: [
      { method: "POST", path: "/secrets", body: { key: "ABLY_KEY", value: "placeholder" } },
    ],
    go: "",
    ask,
    done: "Test values for ABLY_KEY are in the vault (dev).",
  });
  const answers = (...actions: object[]) =>
    server.on(
      "POST /engineer/ask",
      new Frames([
        ["token", { text: "I am filling them in." }],
        ["complete", { state: "done", answer: "I am filling them in.", actions }],
      ]),
    );
  async function tell(user: ReturnType<typeof userEvent.setup>, words: string) {
    await user.click(await screen.findByTestId("engineer-open"));
    await user.type(screen.getByLabelText("Ask the engineer"), words);
    await user.click(screen.getByRole("button", { name: "Ask" }));
  }

  it("does it at once and says when it is done", async () => {
    answers(store(false));
    server.on("POST /secrets", { id: "s1" });
    const user = show(<EngineerPanel />);
    await tell(user, "go to the vault and add dummy values");
    expect(await screen.findByText(/are in the vault \(dev\)/)).toBeInTheDocument();
    expect(server.made("POST", "/secrets")[0].body).toEqual({
      key: "ABLY_KEY",
      value: "placeholder",
    });
  });

  it("waits for the button when it costs or deletes something, and does it once", async () => {
    answers({
      ...store(true),
      label: "Deploy it again",
      calls: [
        { method: "POST", path: "/runs/r1/retry", body: null, keep: "id" },
        { method: "POST", path: "/runs/{id}/start", body: null },
      ],
      go: "/runs/{id}",
      done: "It has started.",
    });
    server.on("POST /runs/r1/retry", { id: "r2" }).on("POST /runs/r2/start", { id: "r2" });
    const user = show(<EngineerPanel />);
    await tell(user, "should I try again?");
    const button = await screen.findByRole("button", { name: "Deploy it again" });
    expect(server.made("POST", "/runs")).toHaveLength(0);
    await user.click(button);
    expect(await screen.findByText("It has started.")).toBeInTheDocument();
    expect(server.made("POST", "/runs").map((call) => call.path)).toEqual([
      "/runs/r1/retry",
      "/runs/r2/start",
    ]);
    expect(push).toHaveBeenCalledWith("/runs/r2");
    expect(button).toBeDisabled();
  });

  it("says why something did not work", async () => {
    answers(store(false));
    server.on("POST /secrets", new Refusal(403, "Your role may not write to the vault."));
    const user = show(<EngineerPanel />);
    await tell(user, "add dummy values");
    expect(await screen.findByText(/did not work: Your role may not write/)).toBeInTheDocument();
  });
});

describe("the list of deployments", () => {
  it("takes a website down from the list, after its environment was typed", async () => {
    server
      .on("GET /deployments", { places: [place(one(), one())] })
      .on("POST /projects/:p/deployments/d1/take-down", { deployment: { id: "d2" } });
    const user = show(<Everywhere />);
    const row = await screen.findByTestId("place-Shop-live");
    expect(row).toHaveTextContent("Put the site online, on Vercel");
    await user.click(within(row).getByTestId("take-down"));
    expect(row).toHaveTextContent("The website is removed from Vercel");
    await user.type(within(row).getByTestId("take-down-name"), "live");
    await user.click(within(row).getByTestId("take-down-go"));
    await waitFor(() => expect(server.made("POST", "take-down")).toHaveLength(1));
    expect(server.made("POST", "take-down")[0].body).toEqual({ confirm: "live" });
  });

  it("clears away what does not run", async () => {
    const failed = one({ status: "failed", healthy: false, address: null, error: "it broke" });
    server
      .on("GET /deployments", { places: [place(null, failed)] })
      .on("POST /projects/:p/deployments/d1/forget", {});
    const user = show(<Everywhere />);
    await user.click(await screen.findByRole("button", { name: "Remove from this list" }));
    await waitFor(() => expect(server.made("POST", "forget")).toHaveLength(1));
    expect(screen.queryByTestId("take-down")).not.toBeInTheDocument();
  });
});

it("shows the eight gates, and that a repair is only made when one is needed", () => {
  const names = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8"];
  const status = ["succeeded", "succeeded", "succeeded", "running"] as const;
  render(
    <Gates
      gates={names.map((id, at) => ({
        id,
        name: id,
        what: "x",
        status: status[at] ?? "pending",
        note: "",
      }))}
    />,
  );
  expect(screen.getAllByRole("listitem")).toHaveLength(8);
  expect(screen.getByTestId("gate-G4")).toHaveTextContent("in progress");
  expect(screen.getByTestId("gate-G5")).toHaveTextContent("to come");
  expect(screen.getByTestId("gate-G8")).toHaveTextContent("if needed");
});

it("says before a deployment what would stop it, and early only what no later step can put right", async () => {
  const obstacles = [
    {
      code: "closed-in-aws",
      what: "AWS does not let 'Mine' use containers yet.",
      instead: "Choose your own computer with Docker.",
      open: { path: "/projects/x/deploy", label: "Choose another place" },
    },
    { code: "no-agent", what: "The agent is not connected.", instead: "Start it.", open: null },
  ];
  server.on("GET /plans/p1/check", { obstacles });
  show(<Obstacles planId="p1" early />);
  expect(await screen.findByText(/does not let 'Mine' use containers/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Choose another place" })).toHaveAttribute(
    "href",
    "/projects/x/deploy",
  );
  expect(screen.queryByText("The agent is not connected.")).not.toBeInTheDocument();
});
