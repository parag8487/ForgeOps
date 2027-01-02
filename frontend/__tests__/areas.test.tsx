// SPDX-License-Identifier: Apache-2.0
/**
 * The pages of the six areas, with the real client and the real components. Only the network is played. Each test does what
 * somebody comes to the page for, and looks at what they see and at what the server was asked.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Place } from "@/features/deployments/Everywhere";
import { clearSession, setSession } from "@/lib/session";
import { FakeServer, Refusal } from "./support/fake-server";

const at = vi.hoisted(() => ({ path: "/", search: "", params: {} as Record<string, string> }));
const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  usePathname: () => at.path,
  useParams: () => at.params,
  useSearchParams: () => new URLSearchParams(at.search),
}));
const asked = vi.hoisted(() => vi.fn());
vi.mock("@/features/engineer/EngineerPanel", () => ({ askEngineer: asked }));

import DeployPage from "@/app/(shell)/deploy/page";
import DeploymentsPage from "@/app/(shell)/deployments/page";
import IncidentsPage from "@/app/(shell)/incidents/page";
import ProjectPageRoute from "@/app/(shell)/projects/[projectId]/page";
import PlanRoute from "@/app/(shell)/projects/[projectId]/deploy/page";
import DeploymentRoute from "@/app/(shell)/projects/[projectId]/deployments/[deploymentId]/page";
import ReadinessPage from "@/app/(shell)/readiness/page";
import SettingsPage from "@/app/(shell)/settings/page";
import { useRunSignalStore } from "@/components/forge/RunSignal";
import { RunWatcher } from "@/components/forge/RunWatcher";
import { Tip } from "@/components/forge/Tip";
import { TopBarNotifications } from "@/components/layout/top-bar-notifications";
import { NeedsYou } from "@/features/dashboard/NeedsYou";
import { ProjectsSection } from "@/features/dashboard/ProjectsSection";
import { WaitingChanges } from "@/features/dashboard/WaitingChanges";
import { CloudflareConnection } from "@/features/integrations/CloudflareConnection";
import {
  GitHubDestination,
  VercelDestination,
  defaultGitHub,
  type GitHubConfig,
  type VercelConfig,
} from "@/features/integrations/Destinations";
import { useLiveRunsStore } from "@/features/live/live-runs-store";
import type { ProjectResponse } from "@/features/projects/types";
import { useCurrentProjectStore } from "@/lib/current-project";
import { toggleThemeWithSpread } from "@/lib/view-transitions";

const project = (id: string, name: string, more: Partial<ProjectResponse> = {}) =>
  ({
    id,
    name,
    path: `/srv/${name.toLowerCase()}`,
    repo_url: null,
    archived_at: null,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-30T10:00:00Z",
    indexed_file_count: 10,
    tags: [],
    favourite: false,
    ...more,
  }) as unknown as ProjectResponse;

const place = (id: string, kind: string, status: string, more: Partial<Place> = {}): Place => {
  const one = {
    id: `d-${id}`,
    status,
    healthy: status === "applied",
    kind,
    title: kind,
    address: null,
    monthly: null,
    error: status === "failed" ? "The image could not be built.\nexit code 1" : null,
    created_at: "2026-12-30T10:00:00Z",
    completed_at: null,
  };
  return {
    project_id: "p-1",
    project: "Billing",
    environment_id: `e-${id}`,
    environment: `env-${id}`,
    environment_kind: "staging",
    account: null,
    region: null,
    deployments: 1,
    running: null,
    newest: one,
    ...more,
  } as Place;
};

let server: FakeServer;
function open(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
  return userEvent.setup();
}

beforeEach(() => {
  push.mockReset();
  asked.mockReset();
  Object.assign(at, { path: "/", search: "", params: {} });
  setSession("not-a-real-token", { subject: "somebody", role: "administrator" } as never);
  server = new FakeServer()
    .on("GET /projects", { projects: [project("p-1", "Billing"), project("p-2", "Shop")] })
    .on("GET /projects/:p", project("p-1", "Billing"))
    .on("GET /deployments", { places: [], runs: [] })
    .install();
});
afterEach(() => {
  cleanup();
  act(() => {
    clearSession();
    useRunSignalStore.getState().clear();
    useLiveRunsStore.getState().clear();
    useCurrentProjectStore.setState({ projectId: "" } as never);
  });
  vi.unstubAllGlobals();
});

describe("what needs somebody", () => {
  const change = {
    id: "c-1",
    project_id: "p-1",
    operation: "apply_files",
    origin: "generation",
    status: "pending_approval",
    version: 3,
    because: "It adds a health check",
    items: [
      { ordinal: 1, file_path: "b.yaml", old_content: null, new_content: "one" },
      {
        ordinal: 0,
        file_path: "Dockerfile",
        old_content: "FROM a\nRUN x",
        new_content: "FROM b\nRUN x",
      },
    ],
  };
  const names = new Map([["p-1", "Billing"]]);

  it("is read and approved on the dashboard, in the version that was read", async () => {
    server.on("GET /approvals/:c", change).on("POST /approvals/:c/approve", { id: "c-1" });
    const user = open(<WaitingChanges ids={["c-1", "c-2", "c-3", "c-4"]} projectNames={names} />);
    expect(screen.getByTestId("waiting-for-you")).toHaveTextContent("4 changes wait");
    expect(server.made("GET", "/approvals/")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Read them" }));
    expect(screen.getByRole("link", { name: "1 more on the approvals page" })).toBeInTheDocument();
    const [first] = await screen.findAllByRole("article");
    expect(first).toHaveTextContent("It adds a health check");
    expect(first).toHaveTextContent("FROM b");
    await user.click(within(first).getByRole("button", { name: "Approve" }));
    await waitFor(() =>
      expect(server.made("POST", "/approvals/c-1/approve")[0]?.body).toEqual({
        comment: null,
        expected_version: 3,
      }),
    );
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("article")).toBeNull();
  });

  it("says why an approval was refused, and why a change cannot be read", async () => {
    server
      .on("GET /approvals/c-1", change)
      .on("GET /approvals/c-2", new Refusal(403, "It belongs to somebody else."))
      .on("POST /approvals/:c/approve", new Refusal(409, "It was changed in the meantime."));
    const user = open(<WaitingChanges ids={["c-1", "c-2"]} projectNames={new Map()} />);
    await user.click(screen.getByRole("button", { name: "Read them" }));
    expect(await screen.findByText(/It belongs to somebody else/)).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText(/It was changed in the meantime/)).toBeInTheDocument();
  });

  it("is counted in the bar, with a way to each of them, and closes with Escape and a press beside it", async () => {
    server.on("GET /approvals", { change_sets: [{ id: "c-1" }] }).on("GET /deployments", {
      places: [place("1", "docker", "failed"), place("2", "vercel", "applied")],
    });
    const user = open(<TopBarNotifications />);
    await user.click(
      await screen.findByRole("button", { name: "Notifications, 2 need attention" }),
    );
    const box = screen.getByRole("dialog", { name: "Notifications" });
    expect(
      within(box).getByRole("link", { name: "1 change waits for approval" }),
    ).toBeInTheDocument();
    expect(within(box).getByRole("link", { name: /Billing/ })).toHaveAttribute(
      "href",
      "/projects/p-1/deployments/d-1",
    );
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(screen.getByRole("button", { name: /Notifications/ }));
    await user.click(document.body);
    expect(screen.queryByRole("dialog")).toBeNull();
    for (const name of [/change waits/, /Billing/, "Approvals", "Deployments"]) {
      await user.click(screen.getByRole("button", { name: /Notifications/ }));
      const link = screen.getByRole("link", { name });
      link.addEventListener("click", (event) => event.preventDefault());
      await user.click(link);
      expect(screen.queryByRole("dialog")).toBeNull();
    }
  });

  it("is nothing when nothing waits", async () => {
    server.on("GET /approvals", { change_sets: [] });
    const user = open(<TopBarNotifications />);
    await user.click(screen.getByRole("button", { name: "Notifications" }));
    expect(screen.getByText("Nothing waits for you right now.")).toBeInTheDocument();
  });
});

describe("the projects on the dashboard", () => {
  const places = [
    place("1", "docker", "failed"),
    place("2", "vercel", "applied", { project_id: "p-2", project: "Shop" }),
    place("3", "compose", "applying", { project_id: "p-3", project: "Blog" }),
  ];
  const all = [
    project("p-1", "Billing"),
    project("p-2", "Shop", { tags: ["web"] }),
    project("p-3", "Blog"),
    project("p-4", "Empty"),
  ];
  const rows = () => within(screen.getByTestId("dashboard-projects")).getAllByRole("listitem");

  it("are a map or a list, and the list shows those of one place", async () => {
    const user = open(
      <ProjectsSection projects={all} places={places} isPending={false} error={null} />,
    );
    expect(screen.queryByRole("group", { name: "Filter by place" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "List" }));
    expect(rows()).toHaveLength(4);
    expect(rows()[0]).toHaveTextContent("Needs attention");
    expect(rows()[2]).toHaveTextContent("Being deployed");
    expect(rows()[3]).toHaveTextContent("Not deployed");
    await user.click(screen.getByRole("button", { name: "Vercel" }));
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(rows()[0]).toHaveTextContent("Shop");
    await user.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(rows()).toHaveLength(4));
    await user.click(screen.getByRole("button", { name: "Map" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Map" })).toHaveAttribute("aria-pressed", "true"),
    );
  });

  it("have no map before something is deployed", () => {
    open(<ProjectsSection projects={all} places={[]} isPending={false} error={null} />);
    expect(screen.queryByRole("group", { name: "Show projects as" })).toBeNull();
    expect(rows()).toHaveLength(4);
  });
});

describe("the run that is on its way, wherever somebody is", () => {
  const run = (status: string, progress: number) => ({
    id: "r-1",
    project_id: "p-1",
    attempt_number: 1,
    status,
    strategy: "plan",
    progress_pct: progress,
    stages: [
      {
        id: "1",
        run_id: "r-1",
        stage_name: "G1_blueprint",
        position: 1,
        status: "running",
        progress_pct: progress,
      },
    ],
  });
  const title = (progress: number) => {
    server
      .on("GET /deployments", {
        places: [],
        runs: [{ id: "r-1", project_id: "p-1", project: "Billing", status: "running" }],
      })
      .on("GET /projects/:p/autonomous-deploy/:r", run("running", progress));
    open(<RunWatcher />);
  };

  it("stands in the title of the tab, with a figure only when there is one", async () => {
    at.path = "/vault";
    title(42);
    await waitFor(() => expect(document.title).toBe("42 % · Vault · ForgeOps"));
    act(() => useRunSignalStore.getState().set("hot", 0));
    await waitFor(() => expect(document.title).toBe("Deploying · Vault · ForgeOps"));
    act(() => useRunSignalStore.getState().set("ask", 0));
    await waitFor(() => expect(document.title).toBe("Needs your OK · Vault · ForgeOps"));
  });

  it("leaves the title alone when nothing runs", async () => {
    at.path = "/projects/p-1";
    open(<RunWatcher />);
    await waitFor(() => expect(document.title).toBe("Projects · ForgeOps"));
  });
});

describe("the settings", () => {
  it("say what is set up, in the words of what the server answered", async () => {
    server
      .on("GET /generation/models", [{ id: "m", available: true }])
      .on("GET /agents/devices", { devices: [{ status: "active", heartbeat_fresh: true }] })
      .on("GET /integrations/github", { connected: true })
      .on("GET /integrations/vercel", { connected: false })
      .on("GET /integrations/cloudflare", { connected: true })
      .on("GET /cloud/accounts", { accounts: [{ id: "a" }] });
    open(<SettingsPage />);
    expect(await screen.findByTestId("state-/models")).toHaveTextContent("A model is ready");
    expect(await screen.findByTestId("state-/pairing")).toHaveTextContent("1 agent is running");
    await waitFor(() =>
      expect(screen.getByTestId("state-/settings/integrations")).toHaveTextContent(
        "GitHub, Cloudflare, AWS",
      ),
    );
  });

  it("say what is missing, and nothing about what did not answer", async () => {
    server
      .on("GET /generation/models", [{ id: "m", available: false }])
      .on("GET /agents/devices", { devices: [] })
      .on("GET /integrations/:name", { connected: false })
      .on("GET /cloud/accounts", new Refusal(503, "away"));
    open(<SettingsPage />);
    expect(await screen.findByTestId("state-/models")).toHaveTextContent("Needs a key");
    expect(await screen.findByTestId("state-/pairing")).toHaveTextContent("No agent is running");
    expect(screen.queryByTestId("state-/settings/integrations")).toBeNull();
  });
});

describe("Cloudflare", () => {
  it("is connected with a token that does not stay on the page, and disconnected again", async () => {
    let connected = false;
    const status = () => ({ connected, account: connected ? "Mine" : null, token_hint: "wxyz" });
    server
      .on("GET /integrations/cloudflare", status)
      .on("PUT /integrations/cloudflare/token", () => ((connected = true), status()))
      .on("DELETE /integrations/cloudflare", () => ((connected = false), status()));
    const user = open(<CloudflareConnection />);
    const field = await screen.findByTestId("cloudflare-token");
    await user.type(field, "short");
    expect(screen.getByRole("button", { name: "Connect" })).toBeDisabled();
    const made = "x".repeat(24);
    await user.clear(field);
    await user.type(field, made);
    await user.type(screen.getByLabelText(/Account id/), " acc ");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByText(/with a token that ends in/)).toHaveTextContent("Mine");
    expect(server.made("PUT", "cloudflare")[0].body).toEqual({ token: made, account_id: "acc" });
    await user.click(screen.getByTestId("cloudflare-disconnect"));
    expect(await screen.findByTestId("cloudflare-token")).toHaveValue("");
  });

  it("says what Cloudflare refused", async () => {
    server
      .on("GET /integrations/cloudflare", { connected: false, account: null, token_hint: null })
      .on("PUT /integrations/cloudflare/token", new Refusal(422, "It may not edit Pages."));
    const user = open(<CloudflareConnection />);
    await user.type(await screen.findByTestId("cloudflare-token"), "x".repeat(24));
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByText(/It may not edit Pages/)).toBeInTheDocument();
  });
});

describe("where a project is sent to", () => {
  function GitHub({ seen }: { seen: (config: GitHubConfig) => void }) {
    const [value, setValue] = useState(defaultGitHub("My Shop", "https://github.com/me/shop.git"));
    seen(value);
    return <GitHubDestination value={value} onChange={setValue} />;
  }
  function Vercel({ seen }: { seen: (config: VercelConfig) => void }) {
    const [value, setValue] = useState({ project_name: "shop", production_deploy: false });
    seen(value);
    return <VercelDestination value={value} onChange={setValue} />;
  }

  it("is the repository it has, or a new private one, and a branch", async () => {
    server
      .on("GET /integrations/github", { connected: true, login: "me" })
      .on("GET /integrations/github/repos", { repositories: [], count: 0 });
    const seen = vi.fn();
    const user = open(<GitHub seen={seen} />);
    const last = () => seen.mock.lastCall?.[0] as GitHubConfig;
    expect(await screen.findByText("@me")).toBeInTheDocument();
    expect(last()).toMatchObject({ repository_name: "me/shop", publishing_mode: "pull_request" });
    await user.click(screen.getByRole("radio", { name: /Commit straight/ }));
    expect(last().publishing_mode).toBe("direct_push");
    await user.click(screen.getByRole("radio", { name: /Open a pull request/ }));
    expect(last().publishing_mode).toBe("pull_request");
    await user.click(screen.getByRole("radio", { name: /A new repository/ }));
    expect(last()).toMatchObject({ repository_mode: "new", repository_visibility: "private" });
    await user.type(screen.getByLabelText("Name"), "bad name");
    expect(screen.getByRole("alert")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Name"));
    await user.type(screen.getByLabelText("Name"), "shop-2");
    expect(screen.queryByRole("alert")).toBeNull();
    await user.selectOptions(screen.getByLabelText("Who can see it"), "public");
    await user.clear(screen.getByLabelText("Branch"));
    expect(last()).toMatchObject({
      repository_name: "shop-2",
      repository_visibility: "public",
      target_branch: null,
    });
    await user.click(screen.getByRole("radio", { name: /A repository I have/ }));
    expect(last()).toMatchObject({ repository_mode: "existing", repository_name: "" });
  });

  it("can be chosen anew when it is another repository", async () => {
    server
      .on("GET /integrations/github", { connected: true, login: null })
      .on("GET /integrations/github/repos", { repositories: [], count: 0 });
    const seen = vi.fn();
    const user = open(<GitHub seen={seen} />);
    await user.click(await screen.findByRole("button", { name: "Choose another" }));
    expect((seen.mock.lastCall?.[0] as GitHubConfig).repository_name).toBe("");
  });

  it("is a preview on Vercel until somebody says production", async () => {
    server.on("GET /integrations/vercel", { connected: true });
    const seen = vi.fn();
    const user = open(<Vercel seen={seen} />);
    await user.selectOptions(await screen.findByLabelText("Deploy as"), "production");
    await user.type(screen.getByLabelText("Vercel project"), "-web");
    expect(seen.mock.lastCall?.[0]).toEqual({ project_name: "shop-web", production_deploy: true });
  });

  it("says where to connect what is not connected", async () => {
    server.on("GET /integrations/:name", { connected: false });
    open(
      <>
        <GitHub seen={vi.fn()} />
        <Vercel seen={vi.fn()} />
      </>,
    );
    expect(await screen.findByRole("link", { name: "Connect GitHub" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Connect Vercel" })).toBeInTheDocument();
  });
});

describe("the way into a deployment", () => {
  it("hands a sentence about an unknown project to the engineer, and says so", async () => {
    const user = open(<DeployPage />);
    await screen.findByRole("option", { name: "Shop" });
    const sentence = screen.getByRole("textbox");
    await user.type(sentence, "Get my weather station from GitHub and deploy it here");
    await user.keyboard("{Enter}");
    expect(await screen.findByTestId("deploy-handed-to-engineer")).toHaveTextContent(
      "weather station",
    );
    expect(asked).toHaveBeenCalledWith({
      text: "Get my weather station from GitHub and deploy it here",
    });
  });

  it("goes on to the plan of the chosen project, by itself or step by step", async () => {
    const user = open(<DeployPage />);
    await screen.findByRole("option", { name: "Shop" });
    await user.selectOptions(screen.getByLabelText("Project"), "p-2");
    const ways = [...document.querySelectorAll("a.fg-option")].map((a) => a.getAttribute("href"));
    expect(ways).toEqual(
      expect.arrayContaining(["/projects/p-2/deploy", "/projects/p-2/deploy?mode=automatic"]),
    );
  });

  it("has the page of a plan under the name of its project", async () => {
    at.params = { projectId: "p-1" };
    at.search = "mode=automatic&wish=on+Vercel";
    open(<PlanRoute />);
    expect(
      await screen.findByRole("heading", { level: 1, name: "Deploy Billing" }),
    ).toBeInTheDocument();
  });

  it("says when the project cannot be read", async () => {
    at.params = { projectId: "p-9" };
    server.on("GET /projects/:p", new Refusal(403, "No."));
    open(<PlanRoute />);
    expect(await screen.findByText(/There is no/)).toHaveTextContent(
      "There is no project to show you here.",
    );
  });
});

describe("what runs", () => {
  it("is listed for every project, and nothing is claimed to be on its way", async () => {
    server.on("GET /deployments", { places: [place("1", "docker", "applied")], runs: [] });
    open(<DeploymentsPage />);
    expect(await screen.findByText(/env-1/)).toBeInTheDocument();
    expect(screen.queryByTestId("dashboard-stage")).toBeNull();
  });

  it("has a page for each, which says when it is gone", async () => {
    at.params = { projectId: "p-1", deploymentId: "d-9" };
    server.on("GET /projects/:p/deployments", { deployments: [] });
    open(<DeploymentRoute />);
    expect(await screen.findByText(/There is no such deployment/)).toBeInTheDocument();
  });

  const put = (kind: string, status: string, more: object = {}, environment = "development") => {
    const one = {
      id: `d-${kind}-${environment}`,
      status,
      kind,
      title: null,
      address: `https://${kind}.example.com`,
      error: null,
      created_at: "2027-01-02T10:00:00Z",
      completed_at: null,
    };
    return {
      key: `${environment} ${kind}`,
      project_id: "p-1",
      project: "Shop",
      environment_id: environment,
      environment,
      environment_kind: kind,
      account: null,
      region: null,
      deployments: 1,
      running: status === "applied" ? one : null,
      newest: one,
      ...more,
    };
  };

  it("shows every place of a project on its page, although all of them are one environment", async () => {
    at.params = { projectId: "p-1" };
    server.on("GET /deployments", {
      places: [
        put("cloudflare", "applied"),
        put("vercel", "applied"),
        put("docker", "applied"),
        put("vercel", "applied", { project_id: "p-2" }),
      ],
    });
    const user = open(<ProjectPageRoute />);
    const lanes = await screen.findByRole("group", { name: "Where it runs" });
    await waitFor(() => expect(within(lanes).getAllByRole("button")).toHaveLength(3));
    for (const name of [/Cloudflare Pages/, /Vercel/, /This computer/]) {
      await user.click(within(lanes).getByRole("button", { name }));
      await waitFor(() =>
        expect(within(lanes).getByRole("button", { name })).toHaveAttribute("aria-pressed", "true"),
      );
    }
    expect(screen.getByRole("region", { name: "How fast This computer answers" })).toBeVisible();
    expect(
      screen.getByText("Runs on Cloudflare Pages, Vercel and this computer."),
    ).toBeInTheDocument();
  });

  it("lists every place under Deployments, and takes down the one that was chosen", async () => {
    at.params = { projectId: "p-1" };
    at.search = "part=deployments";
    server
      .on("GET /deployments", {
        places: [
          put("cloudflare", "applied"),
          put("vercel", "applied"),
          put("docker", "applied"),
          put("aws", "applied"),
          put("vercel", "applied", { project_id: "p-2" }),
        ],
      })
      .on("POST /projects/:p/deployments/:d/take-down", { deployment: { id: "d-new" } });
    const user = open(<ProjectPageRoute />);
    const list = await screen.findByTestId("project-places");
    expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    expect(within(list).getAllByTestId("take-down")).toHaveLength(4);
    const vercel = within(list).getByRole("link", { name: "Vercel" }).closest("li")!;
    await user.click(within(vercel).getByTestId("take-down"));
    await user.type(within(vercel).getByTestId("take-down-name"), "development");
    await user.click(within(vercel).getByTestId("take-down-go"));
    await waitFor(() => expect(server.made("POST", "/take-down")).toHaveLength(1));
    expect(server.made("POST", "/take-down")[0].path).toContain("/d-vercel-development/");
    // What costs money in AWS is never only forgotten.
    const aws = within(list).getByRole("link", { name: "AWS" }).closest("li")!;
    expect(within(aws).queryByRole("button", { name: /remove it from this list/ })).toBeNull();
  });

  it("says under Deployments that a project is nowhere yet", async () => {
    at.params = { projectId: "p-1" };
    at.search = "part=deployments";
    server.on("GET /deployments", { places: [] });
    open(<ProjectPageRoute />);
    expect(await screen.findByTestId("project-places-empty")).toBeInTheDocument();
  });

  it("tells places of several environments apart, and says what does not run", async () => {
    at.params = { projectId: "p-1" };
    const gone = { running: null };
    server.on("GET /deployments", {
      places: [
        put("vercel", "applied", {}, "live"),
        put("vercel", "failed", {}, "test"),
        put("cloudflare", "applied", gone, "test"),
      ],
    });
    open(<ProjectPageRoute />);
    const lanes = await screen.findByRole("group", { name: "Where it runs" });
    await waitFor(() => expect(within(lanes).getAllByRole("button")).toHaveLength(2));
    expect(within(lanes).getByRole("button", { name: /Vercel live/ })).toBeInTheDocument();
    expect(screen.getByText("Runs on Vercel. Vercel (test) failed.")).toBeInTheDocument();
  });

  it.each(["environments", "computer", "notifications", "files"])(
    "has the part %s, which asks only for its own things",
    async (part) => {
      at.params = { projectId: "p-1" };
      at.search = `part=${part}`;
      open(<ProjectPageRoute />);
      const nav = await screen.findByRole("navigation", { name: "Parts of this project" });
      expect(within(nav).getByRole("link", { current: "page" })).toHaveAttribute(
        "href",
        `/projects/p-1?part=${part}`,
      );
      await waitFor(() => expect(server.calls.length).toBeGreaterThan(2));
      expect(server.made("GET", "/secrets")).toHaveLength(0);
    },
  );
});

describe("how ready a project is", () => {
  const report = {
    project_id: "p-1",
    score: 40,
    level: "Needs work",
    summary_report: "Something is missing.",
    recommendations: [],
    categories: { iac_score: 40 },
    indexed: true,
    evaluated_paths: 1,
    checks: [],
  };
  beforeEach(() => {
    at.search = "project=p-1";
    server
      .on("GET /projects/:p/readiness", report)
      .on("GET /projects/:p/source", { state: "here" });
  });

  it("is measured again when somebody asks for it", async () => {
    server.on("POST /projects/:p/scan", { status: "ok" });
    const user = open(<ReadinessPage />);
    expect(await screen.findByTestId("readiness-provenance")).toHaveTextContent("1 indexed path");
    await user.click(screen.getByRole("button", { name: "Read the project again" }));
    expect(await screen.findByText(/was read again/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Project"), "p-2");
    expect(screen.queryByText(/was read again/)).toBeNull();
  });

  it("says why it could not be measured", async () => {
    server.on("POST /projects/:p/scan", new Refusal(409, "Its folder is gone."));
    const user = open(<ReadinessPage />);
    await user.click(await screen.findByRole("button", { name: "Read the project again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Its folder is gone.");
  });
});

describe("incidents", () => {
  it("close the open one when another project is chosen", async () => {
    at.search = "project=p-1";
    server
      .on("GET /projects/:p/incidents", { incidents: [], total: 0, explanation: "Nothing failed." })
      .on("GET /incidents", { incidents: [], total: 0, explanation: "Nothing failed." });
    const user = open(<IncidentsPage />);
    await screen.findByRole("option", { name: "Shop" });
    await user.selectOptions(screen.getByLabelText("Project"), "p-2");
    await waitFor(() => expect(server.calls.some((call) => call.path.includes("p-2"))).toBe(true));
  });
});

describe("small things", () => {
  it("has the word for a sign at once, and takes it away", async () => {
    const user = open(
      <>
        <button data-tip="Opens the menu">M</button>
        <p>beside it</p>
        <Tip />
      </>,
    );
    await user.hover(screen.getByRole("button"));
    expect(document.querySelector(".fg-tip")).toHaveTextContent("Opens the menu");
    await user.hover(screen.getByText("beside it"));
    expect(document.querySelector(".fg-tip")).toBeNull();
    act(() => screen.getByRole("button").focus());
    expect(document.querySelector(".fg-tip")).not.toBeNull();
    act(() => void window.dispatchEvent(new Event("scroll")));
    expect(document.querySelector(".fg-tip")).toBeNull();
  });

  it("changes the theme inside a transition where the browser has one, and cleans up after it", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: false }));
    const start = vi.fn((update: () => void) => {
      update();
      return { ready: Promise.reject(new Error("skipped")), finished: Promise.resolve() };
    });
    Object.assign(document, { startViewTransition: start });
    const apply = vi.fn();
    toggleThemeWithSpread(apply, document.body);
    expect(start).toHaveBeenCalledOnce();
    expect(apply).toHaveBeenCalledOnce();
    await waitFor(() => expect(document.documentElement).not.toHaveClass("theming"));
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    toggleThemeWithSpread(apply);
    expect(start).toHaveBeenCalledOnce();
    expect(apply).toHaveBeenCalledTimes(2);
    Reflect.deleteProperty(document, "startViewTransition");
  });
});
