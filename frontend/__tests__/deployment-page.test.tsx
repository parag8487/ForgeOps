// SPDX-License-Identifier: Apache-2.0
/** One deployment from its priced plan to its end, and the page that shows all of them. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Deployment } from "@/features/deployments/DeploymentDashboard";
import { DeploymentPage } from "@/features/deployments/DeploymentPage";
import { Everywhere, type Place } from "@/features/deployments/Everywhere";
import { busyness } from "@/features/deployments/LookAfter";
import { losesData, stateOf, thing } from "@/features/deployments/states";
import { done, plannedReport } from "./support/aws";
import { FakeServer, Frames, Refusal } from "./support/fake-server";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), usePathname: () => "/" }));

const DIGEST = plannedReport.plan_digest;
const at = "/projects/p-1/deployments";

const deployment = (more: Partial<Deployment> = {}): Deployment => ({
  id: "d-1",
  environment_id: "e-1",
  change_set_id: "c-1",
  status: "applied",
  healthy: true,
  stable: true,
  manifests: ["infra"],
  manifest_digest: "",
  cluster_context: null,
  namespace: null,
  report: {
    ...plannedReport,
    healthy: true,
    address: "https://shop.example",
    images: { web: "registry/shop/web:1" },
  },
  plan_id: "plan-1",
  delivery: { kind: "opentofu", cloud: "aws", title: "Run it on AWS", step: 0 },
  created_at: "2026-12-20 10:00:00+00",
  completed_at: "2026-12-20 10:06:00+00",
  ...more,
});

let server: FakeServer;
let list: Deployment[];
beforeEach(() => {
  push.mockReset();
  list = [deployment()];
  server = new FakeServer()
    .on("GET /projects/:p/deployments", () => ({ deployments: list }))
    .on("GET /projects/:p/cloud/places", {
      environments: [
        { id: "e-1", name: "live", account_id: "a-1", account_name: "The shop", region: "eu-1" },
      ],
    })
    .on("GET /projects/:p/deployments/:d/now", {
      kind: "aws",
      parts: [
        {
          address: "aws_ecs_service.web",
          name: "web",
          type: "aws_ecs_service",
          state: "running 1 of 1",
          healthy: true,
          console: "https://console.aws.amazon.com/ecs",
          figures: { cpu_average: 3.2, cpu_most: 11.4 },
        },
      ],
      address: "https://shop.example",
      answers: "200",
      observed_at: "2026-12-23T10:00:00Z",
    })
    .on("GET /projects/:p/deployments/:d/events", { events: [] })
    .on("GET /projects/:p/plans", { plans: [] })
    .on("GET /plans/:id", { id: "plan-1", delivery: [{ title: "Run it on AWS" }] })
    .on("GET /projects/:p/cloud/actions/:id", done);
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
const show = (id = "d-1") =>
  open(<DeploymentPage projectId="p-1" projectName="Shop" deploymentId={id} />);

describe("a plan that waits for its yes", () => {
  it("shows what is made and what it costs, and agrees to exactly that", async () => {
    list = [deployment({ status: "planned", healthy: null, stable: false, report: plannedReport })];
    server.on("POST /projects/:p/deployments/:d/apply", deployment({ status: "applying" }));
    const user = show();
    const plan = await screen.findByTestId("infrastructure-plan");
    expect(within(plan).getByTestId("plan-create")).toHaveTextContent("New: 2");
    expect(within(plan).getByTestId("plan-create")).toHaveTextContent("load balancer web");
    const costs = within(plan).getByTestId("plan-costs");
    expect(costs).toHaveTextContent(
      "About $41.51 a month, and up to $60.20 when it has scaled to its limit.",
    );
    expect(costs).toHaveTextContent("I know no price for: wafv2 web acl.");
    await user.click(screen.getByRole("button", { name: "Make it for about $41.51 a month" }));
    expect(server.made("POST", "/d-1/apply")[0].body).toEqual({ plan_digest: DIGEST });
    expect(screen.queryByTestId("deployment-now")).toBeNull();
  });

  it("does not hide that data would be lost", async () => {
    const report = {
      ...plannedReport,
      destroys: true,
      monthly_now: 41.51,
      estimate: { ...plannedReport.estimate, monthly: 0 },
      actions: [
        { address: "aws_db_instance.main", type: "aws_db_instance", action: "delete" },
        { address: "aws_lb.web", type: "aws_lb", action: "delete" },
      ],
    };
    list = [deployment({ status: "planned", report, delivery: { cloud: "aws", destroy: true } })];
    show();
    expect(await screen.findByTestId("loses-data")).toHaveTextContent(
      "What is stored in the database aws_db_instance.main is gone afterwards",
    );
    expect(screen.getByText(/You no longer pay about \$41\.51 a month/)).toBeInTheDocument();
    expect(screen.getByTestId("agree-to-plan")).toHaveTextContent("Delete all of it");
  });

  it("says why somebody else's yes came first", async () => {
    list = [deployment({ status: "planned", report: { ...plannedReport, monthly_now: 41.51 } })];
    server.on(
      "POST /projects/:p/deployments/:d/apply",
      new Refusal(409, "This plan is not waiting for a yes any more."),
    );
    const user = show();
    const button = await screen.findByTestId("agree-to-plan");
    expect(button).toHaveTextContent("Change it, for about $41.51 a month from then on");
    await user.click(button);
    expect(await screen.findByText(/not waiting for a yes any more/)).toBeInTheDocument();
  });
});

describe("something that runs", () => {
  it("is looked at now, with how busy it was", async () => {
    server.on("GET /projects/:p/deployments/:d/log", { log: "listening on 3000" });
    const user = show();
    const part = await screen.findByTestId("part-web");
    expect(part).toHaveTextContent("container service");
    expect(screen.getByTestId("busy-web")).toHaveTextContent(
      "Last two weeks: processor 3 %, at most 11 %",
    );
    expect(screen.getByTestId("deployment-state")).toHaveTextContent("Runs");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Shop in live");
    await user.click(screen.getByTestId("log-web"));
    expect(await screen.findByText("listening on 3000")).toBeInTheDocument();
    expect(server.made("GET", "/log")[0].path).toContain("part=aws_ecs_service.web");
  });

  it("is paused and started again", async () => {
    server.on("POST /projects/:p/deployments/:d/actions", {
      asked: [{ change_set_id: "c-9", status: "applying", target: "infra" }],
    });
    const user = show();
    await screen.findByTestId("part-web");
    server.on("GET /projects/:p/deployments/:d/now", {
      kind: "aws",
      paused: true,
      parts: [
        { address: "x", name: "web", type: "aws_ecs_service", state: "paused", healthy: null },
        {
          address: "y",
          name: "shop",
          type: "aws_lb_target_group",
          state: "0 of 1 answer the health check",
          healthy: null,
          has_log: false,
        },
      ],
      observed_at: null,
    });
    await user.click(screen.getByTestId("act-pause"));
    expect(server.made("POST", "/actions")[0].body).toEqual({ action: "pause" });
    expect(
      await screen.findByTestId("act-resume", undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("act-restart")).toBeNull();
    expect(screen.queryByTestId("log-shop")).toBeNull(); // a load balancer writes none
  });

  it("asks where the environment asks", async () => {
    server
      .on("POST /projects/:p/deployments/:d/actions", {
        asked: [{ change_set_id: "c-9", status: "pending_approval", target: "infra" }],
      })
      .on("GET /approvals/:id", { id: "c-9", status: "pending_approval", version: 1, items: [] });
    const user = show();
    await screen.findByTestId("part-web");
    await user.click(screen.getByTestId("act-restart"));
    expect(await screen.findByTestId("confirm-step")).toBeInTheDocument();
  });

  it("does not go on asking once it has been answered", async () => {
    // Seen in the walk: the box for the pause was still there, and the click meant for "resume" went to it.
    server
      .on("POST /projects/:p/deployments/:d/actions", {
        asked: [{ change_set_id: "c-9", status: "pending_approval", target: "infra" }],
      })
      .on("GET /approvals/:id", { id: "c-9", status: "pending_approval", version: 1, items: [] })
      .on("POST /approvals/:id/approve", { status: "applying" });
    const user = show();
    await screen.findByTestId("part-web");
    await user.click(screen.getByTestId("act-restart"));
    await user.click(await screen.findByTestId("confirm-step"));
    await waitFor(() => expect(server.made("POST", "/approve")).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId("confirm-step")).toBeNull());
  });

  it("is delivered again with the code as it is now", async () => {
    server.on("POST /projects/:p/deployments", { deployment: deployment({ id: "d-2" }) });
    const user = show();
    await user.click(await screen.findByTestId("deliver-again"));
    await waitFor(() => expect(push).toHaveBeenCalledWith(`${at}/d-2`));
    expect(server.made("POST", "/deployments")[0].body).toEqual({
      environment_id: "e-1",
      plan_id: "plan-1",
      step: 0,
      auto_approve: true,
    });
  });

  it("only asks for the real bill on purpose", async () => {
    const user = show();
    await screen.findByTestId("part-web");
    expect(server.made("GET", "costs=true")).toHaveLength(0);
    server.on("GET /projects/:p/deployments/:d/now", {
      kind: "aws",
      parts: [],
      bill: {
        months: [
          {
            from: "2026-12-01",
            dollars: 29.4,
            services: [{ name: "Load Balancing", dollars: 12.8 }],
          },
        ],
      },
      observed_at: null,
    });
    await user.click(screen.getByTestId("look-at-bill"));
    const costs = await screen.findByText("$29.40");
    expect(costs.closest("li")).toHaveTextContent("Load Balancing$12.80");
  });

  it("is taken down only by somebody who types its name", async () => {
    server.on("POST /projects/:p/deployments/:d/take-down", {
      deployment: deployment({ id: "d-3", status: "planning" }),
    });
    const user = show();
    await user.click(await screen.findByTestId("take-down"));
    const go = screen.getByTestId("take-down-go");
    await user.type(screen.getByTestId("take-down-name"), "liv");
    expect(go).toBeDisabled();
    await user.type(screen.getByTestId("take-down-name"), "e");
    expect(go).toHaveTextContent("Show me what is deleted");
    await user.click(go);
    await waitFor(() => expect(push).toHaveBeenCalledWith(`${at}/d-3`));
    expect(server.made("POST", "/take-down")[0].body).toEqual({ confirm: "live" });
  });
});

it("finds a deployment that was started a moment ago, and says when there is none", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 60_000 } },
  });
  client.setQueryData(["deployments", "list", "p-1"], { deployments: [deployment()] });
  const page = (id: string) => (
    <QueryClientProvider client={client}>
      <DeploymentPage key={id} projectId="p-1" projectName="Shop" deploymentId={id} />
    </QueryClientProvider>
  );
  list = [deployment({ id: "d-new", status: "planned", report: plannedReport }), deployment()];
  const { rerender } = render(page("d-new"));
  expect(screen.queryByText(/There is no such deployment/)).toBeNull();
  expect(await screen.findByTestId("infrastructure-plan")).toBeInTheDocument();
  rerender(page("d-never"));
  expect(await screen.findByText(/There is no such deployment/)).toBeInTheDocument();
});

describe("the history", () => {
  const older = deployment({
    id: "d-0",
    created_at: "2026-12-19 10:00:00+00",
    report: { ...plannedReport, images: { web: "registry/shop/web:0" } },
  });

  it("goes back to an earlier version, and not to one that never worked", async () => {
    const broken = deployment({
      id: "d-b",
      status: "failed",
      stable: false,
      healthy: null,
      report: { phase: "infrastructure plan", error: "no such argument" },
    });
    const elsewhere = deployment({ id: "d-e", environment_id: "e-2" });
    list = [broken, deployment(), older, elsewhere];
    server.on("POST /projects/:p/deployments/:d/go-back", {
      deployment: deployment({ id: "d-4" }),
    });
    const user = show();
    const history = await screen.findByTestId("place-history");
    expect(within(history).getAllByRole("listitem")).toHaveLength(3);
    expect(within(history).getByTestId("history-d-1")).toHaveTextContent("There now");
    expect(screen.queryByTestId("go-back-d-1")).toBeNull();
    expect(screen.queryByTestId("go-back-d-b")).toBeNull();
    await user.click(screen.getByTestId("go-back-d-0"));
    await waitFor(() => expect(push).toHaveBeenCalledWith(`${at}/d-4`));
  });

  it("leads from an earlier one to what runs now", async () => {
    list = [deployment(), older];
    show("d-0");
    expect(await screen.findByText("Go to what runs there now")).toHaveAttribute(
      "href",
      `${at}/d-1`,
    );
    expect(screen.queryByTestId("deployment-now")).toBeNull();
    expect(screen.queryByTestId("take-down")).toBeNull();
  });

  it("says that a deployment which stopped half way costs money", async () => {
    const half = deployment({
      id: "d-h",
      status: "failed",
      stable: false,
      healthy: null,
      report: { ...plannedReport, phase: "infrastructure apply", error: "AccessDenied" },
    });
    list = [half];
    show("d-h");
    expect(await screen.findByText(/That part exists, and costs, until/)).toBeInTheDocument();
    expect(screen.getByTestId("take-down")).toBeInTheDocument();
    expect(screen.getByTestId("diagnose")).toBeInTheDocument();
  });

  it("says when something broke that had worked", async () => {
    list = [
      deployment({
        status: "degraded",
        healthy: false,
        stable: false,
        report: {
          ...plannedReport,
          phase: "running",
          error: "web: exit code 7",
          logs: { web: "cannot find the orders table" },
        },
      }),
    ];
    show();
    const failure = await screen.findByTestId("deployment-failure");
    expect(failure).toHaveTextContent("It worked, and stopped working");
    expect(failure).toHaveTextContent("cannot find the orders table");
    expect(screen.getByTestId("diagnose")).toBeInTheDocument();
    expect(await screen.findByTestId("deployment-now")).toBeInTheDocument();
  });

  it("shows nothing as running after it was taken down", async () => {
    list = [
      deployment({
        id: "d-9",
        stable: false,
        delivery: { kind: "opentofu", cloud: "aws", destroy: true, title: "Take down live" },
      }),
      deployment(),
    ];
    show("d-9");
    expect(await screen.findByTestId("deployment-state")).toHaveTextContent("Taken down");
    expect(screen.queryByTestId("deployment-now")).toBeNull();
    expect(screen.queryByText("There now")).toBeNull();
  });

  it("says who did what, and what they said yes to", async () => {
    server.on("GET /projects/:p/deployments/:d/events", {
      events: [
        {
          id: "c-1",
          what: "deployed",
          status: "applied",
          error: null,
          by: "Sam",
          said: "Saw the plan: 2 to create, about $41.51 a month.",
          at: "2026-12-20 10:00:00+00",
        },
        {
          id: "c-2",
          what: "restart",
          status: "rolled_back",
          error: "There is nothing here that could be started again.",
          by: "Kim",
          said: null,
          at: "2026-12-21 10:00:00+00",
        },
      ],
    });
    show();
    const events = await screen.findByTestId("deployment-events");
    expect(events).toHaveTextContent("Sam deployed it");
    expect(events).toHaveTextContent("Saw the plan: 2 to create, about $41.51 a month.");
    expect(events).toHaveTextContent("Kim restarted it (did not work)");
  });
});

describe("changing what runs", () => {
  const idea = (more: Record<string, unknown>) => ({
    id: "smaller",
    title: "Half the memory",
    why: "It never used more than a third.",
    saves_monthly: 3.1,
    while_it_changes: "",
    recommended: true,
    changes: [{ path: "infra/main.tf", why: "memory = 512" }],
    new_plan: false,
    ...more,
  });
  const entry = {
    kind: "improvement",
    wish: "It should cost less.",
    summary: "It is bigger than it has to be.",
    ideas: [
      idea({}),
      idea({ id: "spot", title: "Use spare capacity", recommended: false, saves_monthly: 5 }),
      idea({ id: "eks", title: "Move it to Kubernetes", new_plan: true, changes: [] }),
    ],
    chosen: [],
    changes: [],
    source: { deployment_id: "d-1" },
    at: "2026-12-23T10:00:00Z",
  };
  const plan = { id: "plan-1", stage: "generated", generation_run_id: null, history: [entry] };

  it("works out a wish, lets the user pick, writes it and delivers it", async () => {
    server
      .on("POST /projects/:p/improve", () => new Frames([["complete", { state: "done", plan }]]))
      .on("PUT /plans/:id/ideas", plan)
      .on(
        "POST /generation/runs",
        () =>
          new Frames([
            ["complete", { state: "unchanged", files: ["infra/main.tf"], notes: [], dropped: [] }],
          ]),
      )
      .on("POST /projects/:p/deployments", { deployment: deployment({ id: "d-5" }) });
    const user = show();
    await user.type(await screen.findByTestId("improve-wish"), "It should cost less.");
    await user.click(screen.getByTestId("request-change"));
    expect(await screen.findByText("It is bigger than it has to be.")).toBeInTheDocument();
    expect(server.made("POST", "/improve")[0].body).toEqual({
      deployment_id: "d-1",
      wish: "It should cost less.",
      bill: false,
    });
    expect(screen.getByTestId("idea-smaller")).toHaveTextContent("saves about $3.10 a month");
    expect(within(screen.getByTestId("idea-smaller")).getByRole("checkbox")).toBeChecked();
    expect(within(screen.getByTestId("idea-eks")).getByRole("link")).toHaveAttribute(
      "href",
      "/projects/p-1/deploy?wish=Move%20it%20to%20Kubernetes",
    );
    await user.click(within(screen.getByTestId("idea-spot")).getByRole("checkbox"));
    const write = screen.getByTestId("do-ideas");
    expect(write).toHaveTextContent("Write these changes, saving about $8.10 a month");
    await user.click(write);
    await waitFor(() =>
      expect(server.made("PUT", "/ideas")[0].body).toEqual({ ideas: ["smaller", "spot"] }),
    );
    expect(server.made("POST", "/generation/runs")[0].body).toEqual({
      plan_id: "plan-1",
      repair: true,
    });
    await user.click(await screen.findByTestId("deploy-change"));
    await waitFor(() => expect(push).toHaveBeenCalledWith(`${at}/d-5`));
  });

  it("keeps the ideas of another deployment to that one", async () => {
    server.on("GET /projects/:p/plans", {
      plans: [{ ...plan, history: [{ ...entry, source: { deployment_id: "d-0" } }] }],
    });
    show();
    await screen.findByTestId("engineer-improve");
    expect(screen.queryByText("It is bigger than it has to be.")).toBeNull();
  });
});

describe("everything that runs", () => {
  const one = {
    id: "d-1",
    status: "applied",
    healthy: true,
    kind: "aws",
    title: "Run it on AWS",
    address: "https://shop.example",
    monthly: 41.51,
    error: null,
    created_at: "2026-12-20 10:00:00+00",
    completed_at: "2026-12-20 10:06:00+00",
  };
  const place = (more: Partial<Place>): Place => ({
    project_id: "p-1",
    project: "Shop",
    environment_id: "e-1",
    environment: "live",
    environment_kind: "production",
    account: "The shop",
    region: "eu-central-1",
    deployments: 3,
    running: one,
    newest: one,
    ...more,
  });

  it("adds up what it costs and says what is waiting", async () => {
    server.on("GET /deployments", {
      places: [
        place({ newest: { ...one, id: "d-2", status: "planned" } }),
        place({
          environment: "here",
          running: { ...one, id: "d-3", kind: "docker", monthly: null, title: "Run it here" },
          newest: { ...one, id: "d-3", kind: "docker", monthly: null },
        }),
        place({
          project_id: "p-2",
          project: "Blog",
          running: null,
          newest: { ...one, id: "d-4", monthly: 12 },
        }),
      ],
    });
    open(<Everywhere />);
    expect(await screen.findByTestId("all-costs")).toHaveTextContent("about $41.51 a month");
    const live = screen.getByTestId("place-Shop-live");
    expect(live).toHaveTextContent("Run it on AWS, in eu-central-1 of The shop");
    expect(live).toHaveTextContent("The newest change: waits for your yes");
    expect(screen.getByTestId("place-Shop-here")).toHaveTextContent(
      "Run it here, on your computer",
    );
    const blog = screen.getByTestId("place-Blog-live");
    expect(blog).toHaveTextContent("Taken down");
    expect(blog).not.toHaveTextContent("a month");
  });

  it("leads to the first deployment when there is none", async () => {
    server.on("GET /deployments", { places: [] });
    open(<Everywhere />);
    expect(await screen.findByRole("link", { name: "Deploy a project" })).toBeInTheDocument();
  });
});

it("says things in words", () => {
  expect(stateOf("applied", true).label).toBe("Taken down");
  expect(stateOf("something_new").label).toBe("something new");
  expect([thing("aws_lb"), thing("aws_sqs_queue"), thing("google_cloud_run_service")]).toEqual([
    "load balancer",
    "sqs queue",
    "cloud run service",
  ]);
  const action = (type: string, what: "delete" | "replace" | "update") => ({
    address: `${type}.x`,
    type,
    action: what,
  });
  expect(
    losesData([
      action("aws_db_instance", "replace"),
      action("aws_db_instance", "update"),
      action("aws_lb", "delete"),
    ]).map((lost) => lost.action),
  ).toEqual(["replace"]);
  expect(busyness({ calls: 12000, errors: 3 })).toBe("12,000 calls; 3 errors");
  expect(busyness(undefined)).toBe("");
});
