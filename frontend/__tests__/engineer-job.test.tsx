// SPDX-License-Identifier: Apache-2.0
/** The engineer does what it was told: each step is made with the user's rights, shown on its page, and can be steered. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { FakeServer, Frames, Refusal } from "./support/fake-server";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/projects",
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push, replace: vi.fn() }),
}));

import { usePairingCodes } from "@/features/agent/pairing-code";
import { EngineerPanel } from "@/features/engineer/EngineerPanel";
import { find, makeWay } from "@/features/engineer/job/hand";
import type { Job, JobStep, Now } from "@/features/engineer/job/types";
import { useJobStore, useShowMe } from "@/features/engineer/job/useJob";
import { useCurrentProjectStore } from "@/lib/current-project";
import { clearSession, setSession } from "@/lib/session";

const PROJECT = "22222222-2222-2222-2222-222222222222";
const step = (more: Partial<JobStep> = {}): JobStep => ({
  id: "s1",
  label: "Fill in test values",
  care: "free",
  state: "todo",
  say: "",
  because: "",
  link: null,
  solved: [],
  ...more,
});
const now = (more: Partial<Now>): Now => ({
  kind: "do",
  say: "Filling them in.",
  path: "/vault",
  spots: [],
  calls: [],
  choices: [],
  token: "t1",
  ...more,
});
const job = (more: Partial<Job> = {}): Job => ({
  id: "j1",
  goal: "Shop has its values",
  status: "running",
  project_id: PROJECT,
  at: 0,
  said: "",
  show: "",
  elsewhere: false,
  now: null,
  steps: [step()],
  ...more,
});
const store = { method: "POST", path: "/secrets", body: { key: "A" }, keep: {} } as const;

let server: FakeServer;
vi.setConfig({ testTimeout: 15_000 });
beforeEach(() => {
  push.mockReset();
  localStorage.clear();
  setSession("a.b.c", { subject: "me", sessionId: null, role: "admin" });
  useCurrentProjectStore.setState({ projectId: PROJECT, gone: [] });
  useJobStore.setState({ job: null, note: "", holding: false });
  usePairingCodes.setState({ codes: {}, minting: "", error: null });
  useShowMe.setState({ on: true });
  Element.prototype.scrollIntoView = vi.fn();
  server = new FakeServer().install();
  server
    .on("GET /engineer/jobs", { jobs: [] })
    .on("POST /engineer/observe", { remark: null, why: null });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  clearSession();
});

function show(more: React.ReactNode = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      {more}
      <EngineerPanel />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

/** Each "what now?" gets the next of these. The last one stays. */
function answers(...views: Job[]) {
  let at = 0;
  server.on("POST /engineer/jobs/j1/go", () => views[Math.min(at++, views.length - 1)]);
}
const said = () =>
  server.made("POST", "/engineer/jobs/j1/go").map((call) => call.body as Record<string, unknown>);

async function tell(user: ReturnType<typeof userEvent.setup>, words: string, made: Job) {
  server.on(
    "POST /engineer/ask",
    new Frames([["complete", { state: "done", answer: "I am on it.", job: made }]]),
  );
  await user.click(await screen.findByTestId("engineer-open"));
  await user.type(screen.getByLabelText("Ask the engineer"), words);
  await user.click(screen.getByRole("button", { name: "Ask" }));
}

it("does what it was told, goes to the page, and says what came of it", async () => {
  server.on("POST /secrets", { id: "s1" });
  answers(
    job({
      now: now({
        calls: [store, { ...store, body: { key: "B" } }],
        spots: [{ at: "id:secret-key", text: "A" }],
      }),
    }),
    job({
      status: "done",
      at: 1,
      said: "Both are there.",
      steps: [step({ state: "done", say: "Both are there." })],
    }),
  );
  const user = show(<input id="secret-key" />);
  await tell(user, "add dummy values", job());
  // The screen glows while it works, and the mouse says what it does.
  expect(await screen.findByTestId("engineer-glow")).toHaveAttribute("data-mood", "works");
  expect(document.body.dataset.engineerWorks).toBe("true");
  expect(await screen.findByText("Both are there.", {}, { timeout: 8000 })).toBeInTheDocument();
  expect(screen.queryByTestId("engineer-glow")).not.toBeInTheDocument();
  expect(document.body.dataset.engineerWorks).toBeUndefined();
  expect(server.made("POST", "/secrets").map((call) => call.body)).toEqual([
    { key: "A" },
    { key: "B" },
  ]);
  expect(push).toHaveBeenCalledWith("/vault");
  expect(said()[1].did).toEqual({ token: "t1", ok: true, kept: {} });
  // The hand pointed at the field and left it as it was.
  expect(screen.getByTestId("engineer-hand")).toBeInTheDocument();
  expect(document.getElementById("secret-key")).toHaveValue("");
  // The panel made room for the page, and what came of it is in the conversation.
  expect(screen.queryByTestId("engineer-panel")).not.toBeInTheDocument();
  await user.click(screen.getByTestId("engineer-open"));
  expect(screen.getByTestId("engineer-panel")).toHaveTextContent("Both are there.");
});

it("does nothing before Start is pressed, and nothing after No", async () => {
  answers(job({ status: "stopped", said: "Stopped." }));
  const user = show();
  await tell(
    user,
    "should I?",
    job({ status: "proposed", steps: [step({ label: "Deploy it", care: "yes" })] }),
  );
  expect(await screen.findByText("Deploy it")).toBeInTheDocument();
  expect(server.made("POST", "/engineer/jobs/j1/go")).toHaveLength(0);
  await user.click(screen.getByRole("button", { name: "No" }));
  await waitFor(() => expect(said()).toEqual([{ by: expect.any(String), word: "stop" }]));
});

it("uses what one call returned in the next, and tells the server what it was asked to keep", async () => {
  server.on("POST /runs", { id: "r7", more: 1 }).on("POST /runs/r7/start", {});
  const calls = [
    { method: "POST", path: "/runs", body: null, keep: { id: "run_id" } },
    { method: "POST", path: "/runs/{run_id}/start", body: null, keep: {} },
  ] as Now["calls"];
  answers(job({ now: now({ calls }) }), job({ status: "done", said: "It runs." }));
  const user = show();
  await tell(user, "deploy it", job());
  await waitFor(() => expect(said()).toHaveLength(2));
  expect(server.made("POST", "/runs/r7/start")).toHaveLength(1);
  expect(said()[1].did).toEqual({ token: "t1", ok: true, kept: { run_id: "r7" } });
});

it("says exactly what went wrong, has it thought about, and goes on", async () => {
  server.on("POST /secrets", new Refusal(409, "It is there already."));
  server.on("POST /engineer/jobs/j1/solve", {});
  answers(
    job({ now: now({ calls: [store] }) }),
    job({ now: now({ kind: "solve", say: "I am looking for the cause.", path: "" }) }),
    job({
      status: "done",
      at: 2,
      said: "Now it is right.",
      steps: [
        step({ state: "changed", say: "It was there." }),
        step({ id: "s2", state: "done", say: "Now it is right." }),
      ],
    }),
  );
  const user = show();
  await tell(user, "add it", job());
  expect(await screen.findByLabelText("Solved in another way")).toBeInTheDocument();
  expect(said()[1].did).toMatchObject({ ok: false, status: 409, detail: "It is there already." });
  expect(server.made("POST", "/engineer/jobs/j1/solve")).toHaveLength(1);
});

it("asks before what cannot be undone, with the words the server chose", async () => {
  const ask = now({
    kind: "ask",
    say: "Delete the project? Nobody can bring it back.",
    choices: [
      { word: "yes", label: "Delete the project" },
      { word: "skip", label: "Leave it out" },
      { word: "stop", label: "Stop" },
    ],
  });
  answers(job({ now: ask }), job({ status: "done", said: "It is deleted." }));
  const user = show();
  await tell(user, "delete it", job());
  const button = await screen.findByRole("button", { name: "Delete the project" });
  expect(screen.getByText(/Nobody can bring it back/)).toBeInTheDocument();
  await user.click(button);
  await waitFor(() => expect(said().at(-1)).toMatchObject({ word: "yes" }));
});

/** The command is written for the computer the page is open on, so a test has to say which one that is. */
function on(platform: string, userAgent: string) {
  vi.spyOn(window.navigator, "platform", "get").mockReturnValue(platform);
  vi.spyOn(window.navigator, "userAgent", "get").mockReturnValue(userAgent);
}

it.each([
  [
    "Windows",
    "Win32",
    "C:\\Users\\me\\New folder/Portfolio",
    "forgeops-agent.exe",
    '"C:\\Users\\me\\New folder\\Portfolio"',
  ],
  [
    "Linux",
    "Linux x86_64",
    "/home/me/new folder/shop",
    "forgeops-agent",
    "'/home/me/new folder/shop'",
  ],
])(
  "gives the whole command to connect a computer with %s, with a code made for it",
  async (_name, platform, folder, program, quoted) => {
    on(platform, platform);
    server
      .on("GET /agents/connection-info", { backend_ws_url: "ws://localhost:18000/api/v1/ws/agent" })
      .on("POST /agents/pairing-codes", {
        code: "ABC234",
        device_id: "d1",
        expires_at: new Date(Date.now() + 300_000).toISOString(),
      });
    const pair = { project_id: PROJECT, folder, installed: true };
    answers(job({ now: now({ kind: "user", say: "Copy this command.", path: "/pairing", pair }) }));
    const user = show();
    await tell(user, "connect my computer", job());
    const command = await screen.findByTestId("job-connect-command", {}, { timeout: 8000 });
    expect(command).toHaveTextContent(
      `${program} connect --code ABC234 --backend ws://localhost:18000/api/v1/ws/agent --project ${PROJECT} ` +
        `--workspace ${quoted} --start-with-computer --replace`,
    );
    expect(screen.getByTestId("copy-job-connect-command")).toBeEnabled();
    // One code, however often the page is drawn: a second one would make the first worthless.
    expect(server.made("POST", "/agents/pairing-codes")).toHaveLength(1);
    // Nothing about the code goes back to the engineer.
    expect(JSON.stringify(said())).not.toContain("ABC234");
    expect(screen.getByTestId("engineer-glow")).toHaveAttribute("data-mood", "yours");
  },
);

it("drops a job that only waits for the user when they ask for something else", async () => {
  const waits = job({ now: now({ kind: "user", say: "Paste it here.", path: "/pairing" }) });
  server.on("GET /engineer/jobs", { jobs: [waits] });
  answers(waits);
  const user = show();
  expect(await screen.findByText("Paste it here.")).toBeInTheDocument();
  const other = { ...job({ status: "proposed", goal: "Something else" }), id: "j2" };
  await tell(user, "something else", other);
  expect(await screen.findByText("Something else")).toBeInTheDocument();
  await waitFor(() => expect(said().at(-1)).toMatchObject({ word: "stop" }));
});

it("goes on with a job from before the page was loaded, and can be paused", async () => {
  const waits = job({ now: now({ kind: "wait", say: "RUN npm install", path: "/run" }) });
  server.on("GET /engineer/jobs", { jobs: [waits] });
  answers(waits);
  const user = show();
  expect(await screen.findByText("RUN npm install")).toBeInTheDocument();
  expect(push).toHaveBeenCalledWith("/run");
  // It runs by itself, so the page is left to whoever watches it: one line, no glow, no hand, and nothing is pointed at.
  expect(screen.queryByTestId("engineer-glow")).toBeNull();
  expect(screen.queryByTestId("engineer-job")).toBeNull();
  await waitFor(() => expect(screen.queryByTestId("engineer-hand")?.dataset.on).toBeUndefined());
  const small = screen.getByTestId("engineer-job-small");
  expect(small).toHaveAttribute("aria-expanded", "false");
  await user.click(small);
  expect(small).toHaveAttribute("aria-expanded", "true");
  answers(job({ status: "paused" }));
  await user.click(screen.getByRole("button", { name: "Pause" }));
  expect(await screen.findByRole("button", { name: "Go on" })).toBeInTheDocument();
  await waitFor(() => expect(said().at(-1)).toMatchObject({ word: "pause" }));
});

it("leaves the pages alone when nobody wants to watch", async () => {
  useShowMe.setState({ on: false });
  server.on("POST /secrets", {});
  answers(job({ now: now({ calls: [store] }) }), job({ status: "done", said: "Done it." }));
  const user = show();
  await tell(user, "quietly, please", job());
  expect(await screen.findByText("Done it.")).toBeInTheDocument();
  expect(push).not.toHaveBeenCalled();
});

it("finds a place by its test id, its id, its label and its words, and never in its own panel", () => {
  render(
    <div>
      <button data-testid="a-b">Save it</button>
      <label htmlFor="name-x">Name</label>
      <input id="name-x" />
      <div data-engineer>
        <button>Stop</button>
      </div>
    </div>,
  );
  expect(find("testid:a-b")).toBe(find("text:Save it"));
  expect(find("label:Name")).toBe(find("id:name-x"));
  expect(find("text:Stop")).toBeNull();
  act(() => undefined);
});

it("comes forward when it needs the user, and steps back when that is done", async () => {
  const runs = job({ now: now({ kind: "wait", say: "Building the image", path: "/run" }) });
  const needs = job({
    now: now({
      kind: "ask",
      say: "Vercel is not ready.",
      path: "/settings/integrations",
      choices: [
        { word: "without", label: "Go on without Vercel" },
        { word: "stop", label: "Stop" },
      ],
    }),
  });
  server.on("GET /engineer/jobs", { jobs: [needs] });
  answers(needs, runs);
  const user = show();
  const answer = await screen.findByRole("button", { name: "Go on without Vercel" });
  expect(screen.getByTestId("engineer-glow")).toHaveAttribute("data-mood", "yours");
  await waitFor(() => expect(push).toHaveBeenLastCalledWith("/settings/integrations"));
  await user.click(answer);
  expect(await screen.findByText("Building the image")).toBeInTheDocument();
  await waitFor(() => expect(push).toHaveBeenLastCalledWith("/run"));
  expect(screen.queryByTestId("engineer-glow")).toBeNull();
  expect(screen.queryByTestId("engineer-job")).toBeNull();
});

it("lets somebody tick several places, with the first one ticked already", async () => {
  const where = job({
    now: now({
      kind: "ask",
      say: "Where shall it go?",
      many: true,
      choices: ["computer", "vercel", "aws", "decide", "stop"].map((word) => ({
        word,
        label: word,
      })),
    }),
  });
  server.on("GET /engineer/jobs", { jobs: [where] });
  answers(where);
  const user = show();
  await user.click(await screen.findByRole("checkbox", { name: "aws" }));
  await user.click(screen.getByRole("button", { name: "Go on with these 2" }));
  await waitFor(() =>
    expect(said()).toContainEqual(expect.objectContaining({ word: "computer+aws" })),
  );
});

it("sends what somebody types when none of the buttons is meant", async () => {
  const which = job({
    now: now({
      kind: "ask",
      say: "Which one do you mean?",
      choices: [{ word: "r0", label: "me/garden" }],
    }),
  });
  const again = job({
    now: now({
      kind: "ask",
      say: "None of your repositories is called 'x'.",
      choices: [{ word: "r0", label: "me/garden" }],
    }),
  });
  server.on("GET /engineer/jobs", { jobs: [which] });
  answers(which, again);
  const user = show();
  const field = await screen.findByLabelText("Type your own answer");
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  await user.type(field, "my portfollio{Enter}");
  await waitFor(() =>
    expect(said()).toContainEqual(expect.objectContaining({ said: "my portfollio" })),
  );
  expect(await screen.findByText(/is called 'x'/)).toBeInTheDocument();
});

it("puts its arrow away when there is nothing on the page to point at", async () => {
  const asks = job({
    now: now({ kind: "ask", say: "Which one?", choices: [{ word: "a", label: "The first" }] }),
  });
  server.on("GET /engineer/jobs", { jobs: [asks] });
  answers(asks);
  show();
  await screen.findByRole("button", { name: "The first" });
  await waitFor(() => expect(said().length).toBeGreaterThan(0));
  expect(screen.queryByTestId("engineer-hand")?.dataset.on).toBeUndefined();
  expect(screen.queryByText("Your turn")).toBeNull();
});

it("goes to the other side when it would hide what it points at", () => {
  const box = (left: number, top: number, width: number, height: number) =>
    ({ left, top, width, height, right: left + width, bottom: top + height }) as DOMRect;
  const dock = document.createElement("div");
  dock.dataset.engineerDock = "";
  const card = document.createElement("div");
  card.dataset.testid = "engineer-job";
  dock.append(card);
  const copy = document.createElement("button");
  document.body.append(dock, copy);
  card.getBoundingClientRect = () =>
    dock.dataset.side === "left" ? box(16, 400, 380, 500) : box(900, 400, 380, 500);
  let at = box(1000, 480, 60, 34);
  copy.getBoundingClientRect = () => at;
  makeWay(() => copy);
  expect(dock.dataset.side).toBe("left");
  at = box(40, 480, 60, 34);
  card.getBoundingClientRect = () =>
    dock.dataset.side === "left" ? box(16, 400, 380, 500) : box(500, 70, 380, 300);
  makeWay(() => copy);
  expect(dock.dataset.side).toBe("top");
  dock.remove();
  copy.remove();
});
