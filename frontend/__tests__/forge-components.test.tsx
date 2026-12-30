// SPDX-License-Identifier: Apache-2.0
import { positionOf } from "@/components/layout/nav-routes";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ProjectMap } from "@/components/forge/ProjectMap";
import { ActivityDaysChart } from "@/components/forge/ActivityDaysChart";
import { DeploySentence } from "@/components/forge/DeploySentence";
import { destinationOf, understandSentence } from "@/components/forge/sentence";
import { CommandFinder } from "@/components/forge/CommandFinder";
import { ProjectStageCard } from "@/components/forge/ProjectStageCard";
import type { Place } from "@/features/deployments/Everywhere";
import { useUiStore } from "@/stores/ui-store";
import { toggleThemeWithSpread, runViewTransition } from "@/lib/view-transitions";

const mockPush = vi.fn();
const mockSetTheme = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush, replace: vi.fn() }),
  usePathname: () => "/",
}));
vi.mock("next-themes", () => ({
  useTheme: () => ({ theme: "light", resolvedTheme: "light", setTheme: mockSetTheme }),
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
vi.mock("@/lib/api", () => ({
  api: {
    get: vi.fn().mockResolvedValue({
      projects: [
        {
          id: "p-1",
          name: "Billing API",
          repo_url: "https://github.com/org/billing",
          path: "/srv/billing",
        },
      ],
    }),
  },
  queryKeys: { projects: { list: (n: number) => ["projects", "list", n] } },
}));
vi.mock("@/lib/session", () => ({
  getSession: () => ({ isAuthenticated: true, user: { subject: "alice" } }),
  subscribe: () => () => undefined,
}));

const SAMPLE_PLACES: Place[] = [
  {
    project_id: "p-1",
    project: "Billing API",
    environment_id: "e-1",
    environment: "production",
    environment_kind: "production",
    account: null,
    region: "eu-central-1",
    deployments: 2,
    running: {
      id: "d-1",
      status: "applied",
      healthy: true,
      kind: "aws",
      title: "App",
      address: "https://billing.example.com",
      monthly: 12,
      error: null,
      created_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
    },
    newest: {
      id: "d-1",
      status: "applied",
      healthy: true,
      kind: "aws",
      title: "App",
      address: "https://billing.example.com",
      monthly: 12,
      error: null,
      created_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
    },
  },
  {
    project_id: "p-2",
    project: "Docs",
    environment_id: "e-2",
    environment: "preview",
    environment_kind: "staging",
    account: null,
    region: null,
    deployments: 1,
    running: null,
    newest: {
      id: "d-2",
      status: "failed",
      healthy: false,
      kind: "docker",
      title: "Docs container",
      address: null,
      monthly: null,
      error: "Exited with 1",
      created_at: new Date().toISOString(),
      completed_at: null,
    },
  },
];

describe("ProjectMap", () => {
  it("renders real projects and places, highlights on hover, and filters on place click", async () => {
    const onFilter = vi.fn();
    render(
      <ProjectMap
        projects={[
          { id: "p-1", name: "Billing API", state: "1 place", href: "/projects/p-1", mood: "ok" },
          { id: "p-2", name: "Docs", state: "Needs attention", href: "/projects/p-2", mood: "bad" },
        ]}
        places={SAMPLE_PLACES}
        onFilterPlace={onFilter}
      />,
    );
    const map = screen.getByTestId("project-map");
    const awsBtn = screen.getByRole("button", { name: /AWS/i });
    fireEvent.pointerEnter(awsBtn);
    expect(map).toHaveAttribute("data-lit", "aws");
    fireEvent.pointerLeave(map);
    expect(map).not.toHaveAttribute("data-lit");
    await userEvent.click(awsBtn);
    expect(onFilter).toHaveBeenCalledWith("aws");
  });

  it("renders null when empty", () => {
    const { container } = render(<ProjectMap projects={[]} places={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("ActivityDaysChart", () => {
  it("renders honest empty message when no deployments are in the last 14 days", () => {
    render(<ActivityDaysChart events={[]} />);
    expect(screen.getByTestId("activity-days-empty")).toHaveTextContent(
      "No deployments recorded in the last 14 days.",
    );
  });

  it("buckets real deployments by outcome", () => {
    const now = new Date("2026-12-30T12:00:00Z");
    render(
      <ActivityDaysChart
        now={now}
        events={[
          { id: "1", created_at: "2026-12-30T10:00:00Z", status: "applied" },
          { id: "2", created_at: "2026-12-29T10:00:00Z", status: "applied", repaired: true },
          { id: "3", created_at: "2026-12-28T10:00:00Z", status: "failed" },
          { id: "4", created_at: "2026-10-01T10:00:00Z", status: "applied" },
        ]}
      />,
    );
    expect(screen.getByTestId("activity-days-chart")).toBeInTheDocument();
    expect(screen.getByText("Went through (1)")).toBeInTheDocument();
    expect(screen.getByText("Rolled back (1)")).toBeInTheDocument();
    expect(screen.getByText("Failed or stopped (1)")).toBeInTheDocument();
  });
});

describe("DeploySentence", () => {
  const projects = [
    { id: "p-1", name: "Billing API", repo_url: "https://github.com/org/billing-api" },
    { id: "p-2", name: "Portfolio", repo_url: null },
  ];

  it("matches real projects and supported places accurately", () => {
    const result = understandSentence("Deploy billing-api to Vercel and Docker", projects);
    expect(result.project?.id).toBe("p-1");
    expect(result.places).toEqual(["vercel", "docker"]);
  });

  it("rewrites sentence when toggling a destination node and submits into PlanFlow", async () => {
    const onSubmit = vi.fn();
    const onMode = vi.fn();
    render(
      <DeploySentence
        projects={projects}
        selectedProjectId="p-1"
        mode="manual"
        onSelectProject={vi.fn()}
        onModeChange={onMode}
        onSubmit={onSubmit}
      />,
    );

    const vercelNode = screen.getByRole("button", { name: "Vercel: not included, press to add" });
    await userEvent.click(vercelNode);
    const input = screen.getByTestId("deploy-sentence-input");
    expect(input).toHaveValue("Deploy Billing API to Vercel");

    await userEvent.click(screen.getByRole("radio", { name: "Automatic" }));
    expect(onMode).toHaveBeenCalledWith("automatic");

    await userEvent.click(screen.getByTestId("deploy-sentence-start"));
    expect(onSubmit).toHaveBeenCalledWith("p-1", "Deploy Billing API to Vercel", "manual");
  });

  it("hands the exact sentence to the engineer when no project matches", async () => {
    const onSubmit = vi.fn();
    const onAskEngineer = vi.fn();
    const sentence =
      "get the project alpha from GitHub, deploy it to Vercel and Docker, push it to a private repo named alpha-deploy";
    render(
      <DeploySentence
        projects={projects}
        selectedProjectId=""
        mode="manual"
        onSelectProject={vi.fn()}
        onModeChange={vi.fn()}
        onSubmit={onSubmit}
        onAskEngineer={onAskEngineer}
      />,
    );

    const input = screen.getByTestId("deploy-sentence-input");
    await userEvent.click(input);
    await userEvent.paste(sentence);
    const start = screen.getByTestId("deploy-sentence-start");
    expect(start).toBeEnabled();
    expect(start).toHaveTextContent("Ask the engineer");
    await userEvent.click(start);
    expect(onAskEngineer).toHaveBeenCalledWith(sentence);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it.each([
    ["get the project foo from GitHub and deploy it to Vercel", null, true],
    ["Deploy foo to Vercel", null, true],
    ["Deploy it to Vercel and Docker", "p-1", false],
    ["Deploy Billing API to Vercel", "p-1", false],
    ["get the project billing api from github, push it to a private repo named b2", "p-1", true],
    ["put https://github.com/me/other on docker", null, true],
  ])("never lets a selected project stand in for another one: %s", (text, project, engineer) => {
    const goes = destinationOf(text, understandSentence(text, projects), projects[0]);
    expect(goes.project?.id ?? null).toBe(project);
    expect(goes.engineer).toBe(engineer);
  });

  it("gives a sentence about another project to the engineer although one is selected", async () => {
    const onSubmit = vi.fn();
    const onAskEngineer = vi.fn();
    render(
      <DeploySentence
        projects={projects}
        selectedProjectId="p-1"
        mode="manual"
        onSelectProject={vi.fn()}
        onModeChange={vi.fn()}
        onSubmit={onSubmit}
        onAskEngineer={onAskEngineer}
      />,
    );
    await userEvent.click(screen.getByTestId("deploy-sentence-input"));
    await userEvent.paste("get the project foo from GitHub and deploy it to Vercel");
    await userEvent.click(screen.getByTestId("deploy-sentence-start"));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(onAskEngineer).toHaveBeenCalledWith(
      "get the project foo from GitHub and deploy it to Vercel",
    );
  });

  it("completes word with Tab", async () => {
    render(
      <DeploySentence
        projects={projects}
        selectedProjectId=""
        mode="manual"
        onSelectProject={vi.fn()}
        onModeChange={vi.fn()}
        onSubmit={vi.fn()}
      />,
    );
    const input = screen.getByTestId("deploy-sentence-input");
    await userEvent.type(input, "Deploy Portf");
    fireEvent.keyDown(input, { key: "Tab" });
    expect(input).toHaveValue("Deploy Portfolio");
  });
});

describe("CommandFinder", () => {
  beforeEach(() => {
    mockPush.mockClear();
    mockSetTheme.mockClear();
    useUiStore.setState({ commandPaletteOpen: false });
  });

  it("opens on Ctrl+K, searches pages and real projects, and navigates on Enter", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <CommandFinder />
      </QueryClientProvider>,
    );

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const search = await screen.findByLabelText("Search");
    expect(search).toBeInTheDocument();

    await userEvent.type(search, "Billing");
    expect(await screen.findByRole("option", { name: /Billing API/i })).toBeInTheDocument();

    fireEvent.keyDown(search, { key: "ArrowDown" });
    fireEvent.keyDown(search, { key: "ArrowUp" });
    fireEvent.keyDown(search, { key: "Enter" });
    expect(mockPush).toHaveBeenCalledWith("/projects/p-1");
  });

  it("closes on Escape and shows empty state when nothing matches", async () => {
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <CommandFinder />
      </QueryClientProvider>,
    );
    useUiStore.getState().setCommandPaletteOpen(true);
    const search = await screen.findByLabelText("Search");
    await userEvent.type(search, "zzzz-no-such-item");
    expect(screen.getByText("Nothing with that name")).toBeInTheDocument();
    fireEvent.keyDown(search, { key: "Escape" });
    expect(useUiStore.getState().commandPaletteOpen).toBe(false);
  });
});

describe("ProjectStageCard", () => {
  const lane = { address: "https://shop.example.org", href: "/a", live: true };

  it("shows how long a real call took, and the state of what cannot be asked", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({}));
    render(
      <ProjectStageCard
        title="Shop"
        summary="Running across 2 environments."
        lanes={[
          { ...lane, id: "1", name: "production", status: "applied" },
          { id: "2", name: "local", address: null, status: "failed", live: false, href: "/b" },
        ]}
      />,
    );
    expect(screen.getByRole("heading", { level: 1, name: "Shop" })).toBeInTheDocument();
    // Nothing is shown as measured before something was.
    expect(screen.queryByText("ms")).toBeNull();
    expect(screen.getAllByText("Failed")).toHaveLength(2);
    expect(await screen.findByText(/^\s*ms$/, {}, { timeout: 3000 })).toHaveTextContent(/^\d+ ms$/);
    expect(screen.getByRole("link", { name: "Open production" })).toHaveAttribute("href", "/a");
    vi.unstubAllGlobals();
  });

  it("lets somebody choose the place that the page below is about", async () => {
    const choose = vi.fn();
    render(
      <ProjectStageCard
        title="Shop"
        summary=""
        lanes={[{ ...lane, id: "1", name: "production", status: "applying", live: false }]}
        selected="1"
        onSelect={choose}
      />,
    );
    const button = screen.getByRole("button", { name: /production/ });
    expect(button).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(button);
    expect(choose).toHaveBeenCalledWith("1");
  });
});

describe("view-transitions helpers", () => {
  it("runs callbacks cleanly without startViewTransition and maps tab order", () => {
    const cb = vi.fn();
    runViewTransition(cb);
    toggleThemeWithSpread(cb, null);
    expect(cb).toHaveBeenCalledTimes(2);
    const along = [
      "/",
      "/deploy",
      "/deployments",
      "/incidents",
      "/projects/abc/autonomous-deploy/1",
      "/projects",
      "/projects/abc",
      "/approvals",
      "/settings",
      "/audit",
    ].map(positionOf);
    expect(along).toEqual([...along].sort((a, b) => a - b));
    expect(new Set(along).size).toBe(along.length);
  });
});
