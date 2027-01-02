// SPDX-License-Identifier: Apache-2.0
import { lineOfPlace } from "@/features/dashboard/DashboardStage";
import { clearSession, setSession } from "@/lib/session";
import { describe, expect, it, vi, afterEach, beforeEach } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { buildRunLineModel } from "@/features/deployments/run-line";
import type { AutonomousRunPublicResponse } from "@/features/deployments/run-types";
import { useRunSignalStore } from "@/components/forge/RunSignal";
import { useLiveRunsStore } from "@/features/live/live-runs-store";

const mockGet = vi.fn();
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, get: (path: string) => mockGet(path) } };
});
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/",
}));
vi.mock("next/link", () => ({
  default: ({
    children,
    href,
    ...props
  }: {
    children: React.ReactNode;
    href: string;
  } & React.AnchorHTMLAttributes<HTMLAnchorElement>) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import HomePage from "@/app/(shell)/page";

function renderWithClient(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const BASE_RUN: AutonomousRunPublicResponse = {
  id: "r-1",
  project_id: "p-1",
  attempt_number: 1,
  status: "running",
  strategy: "automatic",
  progress_pct: 42,
  stages: [
    {
      id: "s-1",
      run_id: "r-1",
      stage_name: "G1_blueprint",
      gate_id: "G1",
      position: 0,
      status: "succeeded",
      progress_pct: 100,
    },
    {
      id: "s-2",
      run_id: "r-1",
      stage_name: "G2_artifact",
      gate_id: "G2",
      position: 1,
      status: "running",
      progress_pct: 0,
    },
  ],
  places: [
    {
      stage: "deliver_1",
      kind: "vercel",
      place: "Vercel",
      title: "Deploy to Vercel",
      state: "working",
      links: [],
      error: "",
    },
  ],
  gates: [
    { id: "G8", name: "Repair", what: "Repair", status: "skipped", note: "Not needed so far" },
  ],
};

describe("buildRunLineModel (no invented progress or repairs)", () => {
  it("ends at the places and calls them by their short names", () => {
    const stages = ["G3_consistency", "deliver_1", "vercel_deploy", "G7_verification"];
    const model = buildRunLineModel(
      {
        ...BASE_RUN,
        stages: stages.map((stage_name, i) => ({
          id: stage_name, run_id: "r-1", stage_name, position: i + 1, status: "succeeded", progress_pct: 100,
        })), // prettier-ignore
        places: [
          {
            stage: "deliver_1",
            kind: "docker",
            place: "this computer, with Docker",
            state: "online",
          },
          { stage: "vercel_deploy", kind: "vercel", place: "Vercel", state: "online" },
        ],
      } as unknown as AutonomousRunPublicResponse,
      [],
      0,
    );
    expect(model.trunkDefs.map((one) => one.name)).toEqual(["Checks"]);
    expect(model.placeDefs.map((one) => one.name)).toEqual(["Docker", "Vercel"]);
  });

  describe("the build", () => {
    const at = (second: number) => new Date(Date.UTC(2027, 0, 1, 21, 0, second)).toISOString();
    const line = (build: object | null, delivery: string) =>
      buildRunLineModel(
        {
          ...BASE_RUN,
          stages: [
            { id: "1", run_id: "r-1", stage_name: "G3_consistency", position: 1, status: "succeeded", progress_pct: 100 },
            { id: "2", run_id: "r-1", stage_name: "deliver_1", position: 2, status: delivery, progress_pct: 0, started_at: at(0), completed_at: delivery === "succeeded" ? at(50) : null },
          ], // prettier-ignore
          places: [{ stage: "deliver_1", kind: "docker", place: "x", state: "working" }],
          build: build && { stage: "deliver_1", started_at: at(0), completed_at: null, progress_pct: 0, ...build },
        } as unknown as AutonomousRunPublicResponse,
        [],
        Date.parse(at(55)),
      ); // prettier-ignore

    it("is the last step before the places, with the percentage Docker gives", () => {
      const now = line({ status: "running", progress_pct: 62 }, "running");
      expect(now.trunkDefs.map((one) => one.name)).toEqual(["Checks", "Build"]);
      expect(now.lineStates.build).toEqual({ st: "run", p: 0.62, sub: "62%" });
      // Only one thing glows: what is built has not got to its place yet.
      expect(now.lineStates.deliver_1.st).toBe("wait");
    });

    it("keeps its time, and the place counts its own", () => {
      const { lineStates } = line({ status: "succeeded", completed_at: at(40) }, "succeeded");
      expect(lineStates.build).toMatchObject({ st: "done", sub: "40s" });
      expect(lineStates.deliver_1).toMatchObject({ st: "done", sub: "10s" });
    });

    it("does not light the place while a failed build is repaired", () => {
      const { lineStates } = line({ status: "failed", progress_pct: 62 }, "running");
      expect(lineStates.build.st).toBe("bad");
      expect(lineStates.deliver_1.st).toBe("wait");
    });

    it("says where it failed, and is not there when nothing is built", () => {
      expect(line({ status: "failed" }, "failed").lineStates.build).toMatchObject({ st: "bad" });
      expect(line(null, "running").trunkDefs.map((one) => one.name)).toEqual(["Checks"]);
    });
  });

  it("never draws a repair loop when G8 is skipped, failed, or pending without repairs", () => {
    for (const status of ["skipped", "failed", "pending"] as const) {
      const model = buildRunLineModel(
        {
          ...BASE_RUN,
          status: status === "failed" ? "failed" : "running",
          gates: [{ id: "G8", name: "Repair", what: "Repair", status, note: "" }],
        },
        [],
        Date.now(),
      );
      expect(model.loopState).toBeNull();
    }
  });

  it("draws a repair loop only with the real count and starts at the stage that failed", () => {
    const failedRun: AutonomousRunPublicResponse = {
      ...BASE_RUN,
      status: "failed",
      stages: [
        ...BASE_RUN.stages,
        {
          id: "s-3",
          run_id: "r-1",
          stage_name: "G3_consistency",
          gate_id: "G3",
          position: 2,
          status: "failed",
          progress_pct: 0,
        },
      ],
      gates: [{ id: "G8", name: "Repair", what: "Repair", status: "failed", note: "" }],
    };
    const model = buildRunLineModel(
      failedRun,
      [
        {
          what_happened: "Syntax error",
          cause: "Bad port",
          log_quote: "",
          evidence: [],
          sure: "certain",
          changes: [],
          user_must: [],
          phase: "check",
          at: "2026-12-30T10:00:00Z",
        },
        {
          what_happened: "Missing env",
          cause: "Unset var",
          log_quote: "",
          evidence: [],
          sure: "certain",
          changes: [],
          user_must: [],
          phase: "check",
          at: "2026-12-30T10:01:00Z",
        },
      ],
      Date.now(),
    );
    expect(model.loopState).toEqual({
      fromId: "G3_consistency",
      toId: "G2_artifact",
      p: 1,
      text: "2 repairs",
    });
  });

  it("uses p: 0 (glow at node) when a running stage reports 0% or a working place has no stage", () => {
    const model = buildRunLineModel(BASE_RUN, [], Date.now());
    expect(model.lineStates.G2_artifact.st).toBe("run");
    expect(model.lineStates.G2_artifact.p).toBe(0);
    expect(model.lineStates.G2_artifact.sub).not.toContain("%");
    expect(model.lineStates.deliver_1.st).toBe("run");
    expect(model.lineStates.deliver_1.p).toBe(0);
  });

  it("shows Repairing without fake count or progress bar while G8 is actively running", () => {
    const repairingRun: AutonomousRunPublicResponse = {
      ...BASE_RUN,
      stages: [
        BASE_RUN.stages[0],
        { ...BASE_RUN.stages[1], status: "succeeded", progress_pct: 100 },
        {
          id: "s-3",
          run_id: "r-1",
          stage_name: "G3_consistency",
          gate_id: "G3",
          position: 2,
          status: "failed",
          progress_pct: 0,
        },
      ],
      gates: [{ id: "G8", name: "Repair", what: "Repair", status: "running", note: "" }],
    };
    const model = buildRunLineModel(repairingRun, [], Date.now());
    expect(model.loopState).toEqual({
      fromId: "G3_consistency",
      toId: "G2_artifact",
      p: 0,
      text: "Repairing",
    });
  });
});

describe("DashboardStage honesty", () => {
  afterEach(() => act(() => clearSession()));
  beforeEach(() => {
    mockGet.mockReset();
    setSession("not-a-real-token", { subject: "somebody", role: null } as never);
    act(() => {
      useLiveRunsStore.getState().clear();
      useRunSignalStore.getState().clear();
    });
  });

  it("draws the states the server keeps of a deployment that is no run, and no figure", async () => {
    mockGet.mockImplementation((path: string) => {
      if (path === "/health")
        return Promise.resolve({ status: "ok", version: "1.0", commit: "abc" });
      if (path.startsWith("/projects?")) {
        return Promise.resolve({
          projects: [
            {
              id: "p-1",
              name: "Billing",
              path: "/srv/billing",
              repo_url: null,
              archived_at: null,
              updated_at: "2026-12-30T10:00:00Z",
              indexed_file_count: 10,
              tags: [],
              favourite: false,
            },
          ],
        });
      }
      if (path.startsWith("/projects/p-1/deployments")) {
        return Promise.resolve({ deployments: [] });
      }
      if (path === "/deployments") {
        return Promise.resolve({
          places: [
            {
              project_id: "p-1",
              project: "Billing",
              environment_id: "e-1",
              environment: "production",
              environment_kind: "production",
              account: null,
              region: null,
              deployments: 1,
              running: null,
              newest: {
                id: "d-1",
                status: "applying",
                healthy: null,
                kind: "docker",
                title: "Docker",
                address: null,
                monthly: null,
                error: null,
                created_at: "2026-12-30T10:00:00Z",
                completed_at: null,
              },
            },
          ],
        });
      }
      if (path.startsWith("/agents/devices")) return Promise.resolve({ devices: [] });
      if (path === "/generation/models") return Promise.resolve([{ available: true }]);
      if (path.startsWith("/approvals")) return Promise.resolve({ change_sets: [] });
      if (path === "/ai/limits")
        return Promise.resolve({ reached: [], models: 1, nothing_left: false });
      return Promise.resolve({});
    });

    renderWithClient(<HomePage />);
    const stage = await screen.findByTestId("dashboard-stage");
    await screen.findByText("production: Being delivered");
    expect(stage).toHaveAttribute("data-source", "deployment");
    // It is being delivered, so it was allowed. That it was read, planned or checked is said nowhere.
    const drawn = [...stage.querySelectorAll("[data-id]")].map((one) => [
      one.getAttribute("data-id"),
      one.getAttribute("data-st"),
    ]);
    expect(drawn).toEqual([
      ["allowed", "done"],
      ["deliver", "run"],
      ["docker", "wait"],
    ]);
    expect(stage).not.toHaveTextContent("%");
    expect(useRunSignalStore.getState().progress).toBe(0);
  });

  it("loads and renders the real stages and progress when /live announces an automatic run", async () => {
    act(() => {
      useLiveRunsStore.getState().record("p-1", "r-1");
    });
    mockGet.mockImplementation((path: string) => {
      if (path === "/projects/p-1/autonomous-deploy/r-1") return Promise.resolve(BASE_RUN);
      if (path === "/health")
        return Promise.resolve({ status: "ok", version: "1.0", commit: "abc" });
      if (path.startsWith("/projects?")) {
        return Promise.resolve({
          projects: [
            {
              id: "p-1",
              name: "Billing",
              path: "/srv/billing",
              repo_url: null,
              archived_at: null,
              updated_at: "2026-12-30T10:00:00Z",
              indexed_file_count: 10,
              tags: [],
              favourite: false,
            },
          ],
        });
      }
      if (path.startsWith("/projects/p-1/deployments")) return Promise.resolve({ deployments: [] });
      if (path === "/deployments") return Promise.resolve({ places: [] });
      if (path.startsWith("/agents/devices")) return Promise.resolve({ devices: [] });
      if (path === "/generation/models") return Promise.resolve([{ available: true }]);
      if (path.startsWith("/approvals")) return Promise.resolve({ change_sets: [] });
      if (path === "/ai/limits")
        return Promise.resolve({ reached: [], models: 1, nothing_left: false });
      return Promise.resolve({});
    });

    renderWithClient(<HomePage />);
    expect(await screen.findByText(/· 42%$/)).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-stage")).toHaveAttribute("data-source", "run");
    expect(screen.getByTestId("dashboard-stage")).toHaveTextContent("Read");
    expect(screen.getByTestId("dashboard-stage")).toHaveTextContent("Files");
    expect(screen.getByTestId("dashboard-stage")).toHaveTextContent("Vercel");
    expect(useRunSignalStore.getState().progress).toBe(42);
  });

  it("finds a run that was on its way before the page was opened", async () => {
    // Nothing is announced: the page only asks. It once showed an empty line until the next message came.
    mockGet.mockImplementation((path: string) => {
      if (path === "/projects/p-1/autonomous-deploy/r-1") return Promise.resolve(BASE_RUN);
      if (path === "/deployments") {
        return Promise.resolve({
          places: [],
          runs: [{ id: "r-1", project_id: "p-1", project: "Billing", status: "running" }],
        });
      }
      if (path.startsWith("/projects?")) return Promise.resolve({ projects: [] });
      if (path.startsWith("/agents/devices")) return Promise.resolve({ devices: [] });
      if (path === "/generation/models") return Promise.resolve([]);
      if (path.startsWith("/approvals")) return Promise.resolve({ change_sets: [] });
      if (path === "/ai/limits")
        return Promise.resolve({ reached: [], models: 1, nothing_left: false });
      return Promise.resolve({});
    });
    renderWithClient(<HomePage />);
    expect(await screen.findByText(/· 42%$/)).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-stage")).toHaveAttribute("data-source", "run");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "One deployment is running.",
    );
  });

  it("claims no step of a deployment that failed, because nobody knows at which it did", () => {
    const place = (status: string, kind: string) =>
      ({ project: "Billing", newest: { status, kind }, running: null }) as never;
    expect(lineOfPlace(place("failed", "docker")).steps.map((one) => one.id)).toEqual(["project"]);
    expect(lineOfPlace(place("planning", "aws")).states).toMatchObject({
      plan: { st: "run" },
      allowed: { st: "wait" },
      deliver: { st: "wait" },
    });
    expect(lineOfPlace(place("pending_approval", "vercel")).states).toMatchObject({
      allowed: { st: "ask" },
    });
  });
});
