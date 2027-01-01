// SPDX-License-Identifier: Apache-2.0
/** What somebody can do on the page of a run besides watching it: go through its steps, read its log, and ask about it. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  AutonomousRunPublicResponse,
  RunLogLine,
  StagePublicResponse,
} from "@/features/deployments/run-types";
import { FakeServer, LiveFrames, Refusal } from "./support/fake-server";

const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  useParams: () => ({ projectId: "p-1", runId: "r-1" }),
  useRouter: () => ({ push }),
  usePathname: () => "/",
}));
const asked = vi.hoisted(() => vi.fn());
vi.mock("@/features/engineer/EngineerPanel", () => ({ askEngineer: asked }));

import RunPage from "@/app/(shell)/projects/[projectId]/autonomous-deploy/[runId]/page";

const stage = (
  position: number,
  stage_name: string,
  status: StagePublicResponse["status"],
  more: Partial<StagePublicResponse> = {},
): StagePublicResponse => ({
  id: stage_name,
  run_id: "r-1",
  stage_name,
  position,
  status,
  progress_pct: 0,
  ...more,
});
const line = (log_seq: number, stage_name: string, level: string, message: string): RunLogLine => ({
  log_seq,
  stage_name,
  level,
  message,
  created_at: "2026-12-22T10:00:05Z",
});

const RUN: AutonomousRunPublicResponse = {
  id: "r-1",
  project_id: "p-1",
  attempt_number: 2,
  status: "succeeded",
  strategy: "plan",
  progress_pct: 100,
  started_at: "2026-12-22T10:00:00Z",
  completed_at: "2026-12-22T10:02:10Z",
  configuration: {
    plan_steps: [
      {
        kind: "docker",
        title: "Run it here",
        what_happens: "It is built and started.",
        files: ["Dockerfile"],
      },
      { kind: "vercel", title: "Put it online", files: [] },
      { kind: "github", title: "Send it to GitHub", files: [] },
      { kind: "manual", title: "Point your domain at it", what_happens: "At your registrar." },
    ],
  },
  stages: [
    stage(1, "G1_blueprint", "succeeded", { gate_id: "G1" }),
    stage(2, "G2_artifact", "succeeded", {
      gate_id: "G2",
      started_at: "2026-12-22T10:00:00Z",
      completed_at: "2026-12-22T10:00:42Z",
    }),
    stage(3, "deliver_1", "succeeded", { stage_metadata: { address: "http://localhost:3000" } }),
    stage(4, "vercel_deploy", "succeeded"),
    stage(5, "github_release", "skipped"),
  ],
  gates: [
    { id: "G1", name: "Plan", what: "Reads the project", status: "succeeded", note: "12 files" },
    { id: "G2", name: "Files", what: "Writes the files", status: "succeeded", note: "" },
  ],
  places: [
    {
      stage: "vercel_deploy",
      kind: "vercel",
      place: "Vercel",
      title: "Put it online",
      state: "online",
      links: [{ label: "shop.vercel.app", url: "https://shop.vercel.app" }],
      error: "",
    },
    {
      stage: "github_release",
      kind: "github",
      place: "GitHub",
      title: "Send it",
      state: "sent",
      links: [],
      error: "",
    },
  ],
};

let server: FakeServer;
let run: AutonomousRunPublicResponse;
beforeEach(() => {
  push.mockReset();
  asked.mockReset();
  run = structuredClone(RUN);
  const logs = [
    line(1, "G1_blueprint", "INFO", "Reading the project"),
    line(2, "G2_artifact", "WARN", "The lock file is old"),
    line(3, "deliver_1", "ERROR", "exit code 1"),
  ];
  server = new FakeServer()
    .on("GET /projects/:p", { id: "p-1", name: "Shop" })
    .on("GET /projects/:p/deployments", { deployments: [] })
    .on("GET /projects/:p/autonomous-deploy/:r", () => run)
    .on("GET /projects/:p/autonomous-deploy/:r/logs", (_body: never, path: string) => ({
      logs: path.includes("since_log_seq=0") || !path.includes("since_log_seq") ? logs : [],
      has_more: false,
    }))
    .on("GET /projects/:p/autonomous-deploy/:r/events", () => new LiveFrames())
    .install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RunPage />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}
const step = () => screen.getByTestId("step-detail");

describe("the end of a run", () => {
  it("is what it brought about, with a link to each place and what is left to do", async () => {
    open();
    const end = await screen.findByTestId("run-finished");
    expect(end).toHaveTextContent("It's live");
    expect(end).toHaveTextContent("It took 2m 10s.");
    expect(within(end).getByRole("link", { name: "shop.vercel.app" })).toHaveAttribute(
      "href",
      "https://shop.vercel.app",
    );
    expect(end).toHaveTextContent("GitHubDone");
    expect(screen.getByText(/Point your domain at it/)).toBeInTheDocument();
    expect(screen.getByText("Attempt 2")).toBeInTheDocument();
  });

  it("claims nothing to be online that was only sent, or was only done", async () => {
    run.places = [run.places![1]];
    open();
    expect(await screen.findByTestId("run-finished")).toHaveTextContent("It's delivered");
    cleanup();
    run.places = [];
    open();
    expect(await screen.findByTestId("run-finished")).toHaveTextContent("It's done");
  });
});

describe("the steps of a run", () => {
  it("are gone through with the arrow keys, and not past the first or the last", async () => {
    open();
    await screen.findByTestId("run-finished");
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(step()).toHaveTextContent("Reads the project.");
    expect(step()).toHaveTextContent("Done. 12 files");
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    expect(step()).toHaveTextContent("Reads the project.");
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(step()).toHaveTextContent("Took42s");
    expect(step()).toHaveTextContent("FileDockerfile");
    fireEvent.keyDown(window, { key: "ArrowRight", ctrlKey: true });
    expect(step()).toHaveTextContent("Took42s");
    for (let i = 0; i < 9; i += 1) fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(step()).toHaveAccessibleName("Send it to GitHub");
    expect(step()).toHaveTextContent("Not done");
  });

  it("are opened by a press, and closed by another", async () => {
    const user = open();
    const list = await screen.findByTestId("run-stages");
    const online = within(list).getByRole("button", { name: "Deploy it to Vercel" });
    await user.click(online);
    expect(within(step()).getByRole("link", { name: /shop.vercel.app/ })).toBeInTheDocument();
    await user.click(online);
    expect(screen.queryByTestId("step-detail")).toBeNull();
  });

  it("show the one that failed first, with what it said", async () => {
    run.status = "failed";
    run.error_summary = "It did not start.";
    run.stages[2] = stage(3, "deliver_1", "failed", { error_message: "port is already allocated" });
    open();
    await waitFor(() => expect(step()).toHaveAccessibleName("Run it here"));
    expect(step()).toHaveTextContent("It is built and started.");
    expect(step()).toHaveTextContent("port is already allocated");
  });
});

describe("the log of a run", () => {
  const log = () => screen.getByRole("log");

  it("is searched, kept to one step, and copied as it is shown", async () => {
    const user = open();
    const copied = vi.spyOn(navigator.clipboard, "writeText");
    await waitFor(() => expect(log()).toHaveTextContent("Reading the project"));
    await user.type(screen.getByLabelText("Search the log"), "LOCK");
    expect(log()).not.toHaveTextContent("Reading the project");
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(copied).toHaveBeenCalledWith("2026-12-22T10:00:05Z WARN The lock file is old");
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Search the log"), "nothing like it");
    expect(log()).toHaveTextContent("No line matches that.");
    await user.clear(screen.getByLabelText("Search the log"));
    await user.selectOptions(screen.getByLabelText("Step"), "deliver_1");
    expect(log()).toHaveTextContent("exit code 1");
    expect(log()).not.toHaveTextContent("The lock file is old");
    await user.selectOptions(screen.getByLabelText("Step"), "");
    await user.click(within(log()).getByRole("button", { name: /Write the files/ }));
    expect(log()).toHaveTextContent("The lock file is old");
    expect(log()).not.toHaveTextContent("exit code 1");
  });

  it("says when the browser does not allow copying", async () => {
    const user = open();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
    await waitFor(() => expect(log()).toHaveTextContent("Reading the project"));
    fireEvent.scroll(log());
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(await screen.findByText("Your browser did not allow it")).toBeInTheDocument();
  });
});

describe("questions about a run", () => {
  it("go to the engineer with the project, typed or ready-made", async () => {
    const user = open();
    const field = await screen.findByLabelText("Ask about this run");
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    fireEvent.submit(field);
    expect(asked).not.toHaveBeenCalled();
    await user.type(field, "  Where is it?  {Enter}");
    expect(asked).toHaveBeenLastCalledWith({ text: "Where is it?", projectId: "p-1" });
    expect(field).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "Can I undo this?" }));
    expect(asked).toHaveBeenLastCalledWith({ text: "Can I undo this?", projectId: "p-1" });
    expect(screen.queryByRole("button", { name: "Why did it fail?" })).toBeNull();
  });
});

describe("a run that somebody starts or stops", () => {
  it("is started by hand when it waits, and says why it could not be", async () => {
    run.status = "pending";
    server.on(
      "POST /projects/:p/autonomous-deploy/:r/start",
      new Refusal(409, "No agent is there."),
    );
    const user = open();
    await user.click(await screen.findByRole("button", { name: "Start" }));
    expect(await screen.findByText(/No agent is there/)).toBeInTheDocument();
    expect(server.made("POST", "/start")).toHaveLength(1);
  });

  it("is stopped, and says so when the agent is away", async () => {
    run.status = "running";
    run.agent_connected = false;
    run.stages[2] = stage(3, "deliver_1", "running");
    server.on("POST /projects/:p/autonomous-deploy/:r/cancel", {});
    const user = open();
    expect(await screen.findByText(/agent on your computer is not connected/)).toBeInTheDocument();
    await user.click(screen.getByTestId("cancel-run"));
    await waitFor(() => expect(server.made("POST", "/cancel")).toHaveLength(1));
  });
});
