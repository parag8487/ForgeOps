// SPDX-License-Identifier: Apache-2.0
/**
 * The page of an automatic deployment, against a server that keeps the run. The stream is only a doorbell: everything
 * shown has to come from the record, so these tests lose, repeat and cut messages and expect the page to stay right.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  AutonomousRunPublicResponse,
  DeliveredPlace,
  RunLogLine,
  StageStatus,
} from "@/features/deployments/run-types";
import { plannedReport } from "./support/aws";
import { FakeServer, LiveFrames, Refusal } from "./support/fake-server";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useParams: () => ({ projectId: "p-1", runId: "r-1" }),
  useRouter: () => ({ push }),
}));

import RunPage from "@/app/(shell)/projects/[projectId]/autonomous-deploy/[runId]/page";

const STAGES = ["G1_blueprint", "G2_artifact", "deliver_1", "G7_verification"];

function stage(name: string, status: StageStatus, more: Record<string, unknown> = {}) {
  return {
    id: name,
    run_id: "r-1",
    stage_name: name,
    position: STAGES.indexOf(name) + 1,
    status,
    progress_pct: status === "succeeded" ? 100 : 0,
    ...more,
  };
}

let server: FakeServer;
let run: AutonomousRunPublicResponse;
let lines: RunLogLine[];
let doors: LiveFrames[];

function say(message: string, name = "G2_artifact", level = "INFO") {
  lines = [
    ...lines,
    { log_seq: lines.length + 1, stage_name: name, level, message, created_at: null },
  ];
}

function ring(event_seq: number, event_type = "stage_running") {
  act(() => doors.at(-1)!.say("status", { event_seq, event_type, payload: {} }));
}

beforeEach(() => {
  push.mockReset();
  doors = [];
  lines = [];
  run = {
    id: "r-1",
    project_id: "p-1",
    attempt_number: 1,
    status: "running",
    strategy: "plan",
    progress_pct: 20,
    current_stage: "G2_artifact",
    started_at: "2026-12-22T10:00:00Z",
    agent_connected: true,
    configuration: {
      plan_id: "plan-1",
      plan_steps: [
        { kind: "docker", title: "Run it on this computer" },
        { kind: "manual", title: "Point your domain at it", what_happens: "At your registrar." },
      ],
    },
    stages: [
      stage("G7_verification", "pending"),
      stage("G1_blueprint", "succeeded"),
      stage("G2_artifact", "running"),
      stage("deliver_1", "pending"),
    ],
  };
  say("Reading the project", "G1_blueprint");
  server = new FakeServer()
    .on("GET /projects/:p", { id: "p-1", name: "Shop" })
    .on("GET /projects/:p/deployments", { deployments: [] })
    .on("GET /plans/:p", { history: [] })
    .on("GET /projects/:p/autonomous-deploy/:r", () => run)
    .on("GET /projects/:p/autonomous-deploy/:r/logs", (_body: never, path: string) => {
      const after = Number(new URLSearchParams(path.split("?")[1]).get("since_log_seq"));
      const rest = lines.filter((line) => line.log_seq > after);
      return { logs: rest.slice(0, 2), has_more: rest.length > 2 };
    })
    .on("GET /projects/:p/autonomous-deploy/:r/events", () => {
      doors = [...doors, new LiveFrames()];
      return doors.at(-1);
    })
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

describe("a run as it happens", () => {
  it("names each step the way the plan does, in the order they are done", async () => {
    open();
    const stages = await screen.findByTestId("run-stages");
    expect(
      within(stages)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual([
      "Read the project",
      "Write the files",
      "Run it on this computer",
      "Look at whether it really runs",
    ]);
    expect(screen.getByTestId("run-status")).toHaveTextContent("Running");
  });

  it("asks for the record when something happens, and for new log lines only", async () => {
    open();
    await waitFor(() => expect(doors).toHaveLength(1));
    for (const n of [2, 3, 4, 5]) say(`line ${n}`);
    run = { ...run, stages: [...run.stages.slice(1), stage("deliver_1", "running")].slice(-4) };
    ring(7);
    await waitFor(() => expect(screen.getByTestId("run-log")).toHaveTextContent("line 5"));
    expect(screen.getByTestId("run-log").textContent?.match(/line \d/g)).toEqual([
      "line 2",
      "line 3",
      "line 4",
      "line 5",
    ]);
    const asked = server
      .made("GET", "/logs")
      .map((call) => /since_log_seq=(\d+)/.exec(call.path)![1]);
    expect(asked[0]).toBe("0");
    expect(asked.slice(1).every((after) => Number(after) > 0)).toBe(true);
  });

  it("stays right when the last message is lost, and stops listening once it is over", async () => {
    open();
    await waitFor(() => expect(doors).toHaveLength(1));
    run = {
      ...run,
      status: "succeeded",
      progress_pct: 100,
      stages: STAGES.map((name) =>
        stage(
          name,
          "succeeded",
          name === "deliver_1" ? { metadata: { address: "http://localhost:4100" } } : {},
        ),
      ),
    };
    act(() => doors[0].end());
    await waitFor(() => expect(screen.getByTestId("run-status")).toHaveTextContent("Deployed"));
    expect(screen.getByRole("link", { name: /open it/i })).toHaveAttribute(
      "href",
      "http://localhost:4100",
    );
    expect(screen.getByText("Point your domain at it.")).toBeInTheDocument();
    await waitFor(() => expect(server.made("GET", "/events")[0].init.signal?.aborted).toBe(true));
    expect(doors).toHaveLength(1);
  });

  it("says that the page lost its connection, not that the deployment did", async () => {
    server.on("GET /projects/:p/autonomous-deploy/:r/events", new Refusal(503, "no broker"));
    open();
    expect(await screen.findByText(/the deployment itself goes on/i)).toBeInTheDocument();
    expect(screen.getByTestId("run-status")).toHaveTextContent("Running");
  });

  it("goes on after a repair instead of calling the run failed", async () => {
    server.on("GET /plans/:p", () => ({
      history: [
        {
          at: "2026-12-22T10:01:00Z",
          source: { autonomous_run_id: "r-1" },
          what_happened: "The image could not be built.",
          cause: "The lockfile is not copied.",
          changes: [{ path: "Dockerfile", why: "Copy it" }],
          user_must: [],
          evidence: [],
          log_quote: "",
          sure: "certain",
          phase: "image build",
        },
      ],
    }));
    open();
    await waitFor(() => expect(doors).toHaveLength(1));
    run = {
      ...run,
      stages: [
        ...run.stages.filter((s) => s.stage_name !== "deliver_1"),
        stage("deliver_1", "failed", { error_message: "npm ci failed" }),
      ],
    };
    ring(8, "recovery_attempted");
    expect(await screen.findByText("The lockfile is not copied.")).toBeInTheDocument();
    expect(await screen.findByText("npm ci failed")).toBeInTheDocument();
    expect(screen.getByTestId("run-status")).toHaveTextContent("Running");
    expect(screen.queryByTestId("diagnose")).toBeNull();
  });
});

describe("what the user can do", () => {
  it("stops a run", async () => {
    server.on("POST /projects/:p/autonomous-deploy/:r/cancel", () => {
      run = { ...run, status: "cancelling" };
      return run;
    });
    const user = open();
    await user.click(await screen.findByTestId("cancel-run"));
    await waitFor(() => expect(screen.getByTestId("run-status")).toHaveTextContent("Stopping"));
  });

  it("shows every place with its links as it gets there, and what is left when one fails", async () => {
    const place = (
      kind: string,
      name: string,
      state: DeliveredPlace["state"],
      links: string[] = [],
    ) => ({
      stage: kind,
      kind,
      place: name,
      title: "",
      state,
      links: links.map((url) => ({ label: url.replace("https://", ""), url })),
      error: state === "failed" ? "'super' keyword outside a method" : "",
    });
    const here = place("docker", "this computer, with Docker", "online", ["http://localhost:3000"]);
    run = {
      ...run,
      places: [here, place("vercel", "Vercel", "working"), place("github", "GitHub", "waiting")],
    };
    server
      .on("POST /projects/:p/autonomous-deploy/:r/retry", { id: "r-2" })
      .on("POST /projects/:p/autonomous-deploy/:r/start", {});
    const user = open();
    const panel = await screen.findByTestId("run-places");
    expect(within(panel).getByText("1 of 3 places done")).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: /localhost:3000/ })).toHaveAttribute(
      "href",
      "http://localhost:3000",
    );
    expect(within(panel).getByTestId("place-vercel")).toHaveTextContent("On its way");
    expect(within(panel).getByTestId("place-github")).toHaveTextContent("Has its turn later");

    run = {
      ...run,
      status: "failed",
      error_summary: "1 of 3 places did not work.\n- this computer: …",
      places: [
        here,
        place("vercel", "Vercel", "failed"),
        place("github", "GitHub", "sent", ["https://github.com/me/shop"]),
      ],
    };
    ring(9);
    expect(await screen.findByText("1 of 3 places did not work.")).toBeInTheDocument();
    expect(screen.getByTestId("run-status")).toHaveTextContent("2 of 3 places done");
    expect(within(panel).getByRole("link", { name: /github.com\/me\/shop/ })).toBeInTheDocument();
    expect(within(panel).getByTestId("place-vercel")).toHaveTextContent("'super' keyword");
    expect(screen.getByTestId("retry-run")).toHaveTextContent("Try the rest again");
    await user.click(screen.getByTestId("retry-run"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/projects/p-1/autonomous-deploy/r-2"));
  });

  it("has a failure explained, or tries again as it is", async () => {
    run = { ...run, status: "failed", error_summary: "The image could not be built." };
    server
      .on("POST /projects/:p/autonomous-deploy/:r/retry", { id: "r-2" })
      .on("POST /projects/:p/autonomous-deploy/:r/start", {});
    const user = open();
    expect(await screen.findByText("The image could not be built.")).toBeInTheDocument();
    expect(screen.getByTestId("diagnose")).toBeInTheDocument();
    expect(doors).toHaveLength(0);
    await user.click(screen.getByTestId("retry-run"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/projects/p-1/autonomous-deploy/r-2"));
  });

  it("reads what ended the run and what is left to do, without asking for it again", async () => {
    run = {
      ...run,
      status: "failed",
      error_summary: "Docker is not running. What you have to do: …",
    };
    const history = [
      {
        at: "2026-12-22T10:01:00Z",
        source: { autonomous_run_id: "r-1", deployment_id: "d-1" },
        what_happened: "Nothing could be started.",
        cause: "Docker is not running on this computer.",
        changes: [],
        user_must: ["Start Docker Desktop."],
        evidence: [],
        log_quote: "",
        sure: "certain",
        phase: "docker",
      },
    ];
    server
      .on("GET /plans/:p", { id: "plan-1", history })
      .on("GET /projects/:p/plans", { plans: [{ id: "plan-1", history }] })
      .on("POST /projects/:p/autonomous-deploy/:r/retry", { id: "r-2" })
      .on("POST /projects/:p/autonomous-deploy/:r/start", {});
    const user = open();
    expect(await screen.findByText("Start Docker Desktop.")).toBeInTheDocument();
    expect(screen.getAllByText(/Docker is not running on this computer/)).toHaveLength(1);
    expect(screen.queryByTestId("diagnose")).toBeNull();
    await user.click(screen.getByTestId("retry-step"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/projects/p-1/autonomous-deploy/r-2"));
  });

  it("confirms a delivery where the environment asks for it, without leaving the page", async () => {
    let approved: unknown = null;
    server
      .on("GET /projects/:p/deployments", {
        deployments: [
          {
            id: "d-1",
            plan_id: "plan-1",
            change_set_id: "cs-1",
            status: "pending_approval",
            delivery: { kind: "compose", title: "Run it on this computer" },
          },
        ],
      })
      .on("GET /approvals/:c", { id: "cs-1", status: "pending_approval", version: 2, items: [] })
      .on("POST /approvals/:c/approve", (body: unknown) => {
        approved = body;
        return {};
      });
    const user = open();
    const confirm = await screen.findByTestId("confirm-step");
    expect(screen.getByText(/this environment asks for a confirmation/i)).toBeInTheDocument();
    await waitFor(() => expect(confirm).toBeEnabled());
    await user.click(confirm);
    await waitFor(() => expect(approved).toEqual({ comment: null, expected_version: 2 }));
  });

  it("shows what it would make in AWS and what that costs, and takes the yes right there", async () => {
    server
      .on("GET /projects/:p/deployments", {
        deployments: [
          { id: "d-0", plan_id: "plan-0", status: "planned", report: plannedReport },
          {
            id: "d-1",
            plan_id: "plan-1",
            change_set_id: null,
            status: "planned",
            delivery: { kind: "opentofu", cloud: "aws", title: "Run it on AWS" },
            report: plannedReport,
          },
        ],
      })
      .on("POST /projects/:p/deployments/:d/apply", {});
    const user = open();
    await user.click(await screen.findByRole("button", { name: /Make it for about \$41\.51/ }));
    await waitFor(() => expect(server.made("POST", "/d-1/apply")).toHaveLength(1));
  });

  it("is told when the agent is not there", async () => {
    run = { ...run, agent_connected: false };
    open();
    expect(await screen.findByText(/agent on your computer is not connected/i)).toBeInTheDocument();
  });

  it("reads the log of one step, searches it and copies it", async () => {
    say("writing Dockerfile");
    say("Dockerfile has no tag 99", "G2_artifact", "ERROR");
    const user = open();
    const log = await screen.findByTestId("run-log");
    await waitFor(() => expect(log).toHaveTextContent("Reading the project"));
    await user.click(screen.getByRole("button", { name: "Write the files" }));
    expect(log).not.toHaveTextContent("Reading the project");
    expect(log).toHaveTextContent("ERROR Dockerfile has no tag 99");
    await user.type(screen.getByLabelText("Search the log"), "no tag");
    expect(log).not.toHaveTextContent("writing Dockerfile");
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(await navigator.clipboard.readText()).toBe(" ERROR Dockerfile has no tag 99");
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();
  });
});
