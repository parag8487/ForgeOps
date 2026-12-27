// SPDX-License-Identifier: Apache-2.0
/**
 * The planner, from the score to something that runs, against a server that keeps a plan the way the real one does.
 *
 * What these protect are the promises the page makes: nothing is asked before there is a score, no prompt is written
 * before its button is pressed, what is switched off is not written, and both ways of working go through the same plan.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Plan, PlanMode } from "@/features/engineer/types";
import { FakeServer, Frames, LiveFrames, Refusal } from "./support/fake-server";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), usePathname: () => "/" }));

import { PlanFlow } from "@/features/engineer/PlanFlow";

const PROJECT = { id: "p-1", name: "Shop", repo_url: null };
const BRIEF =
  "## Goal\nRun the shop.\n\n## Files\n\n### Dockerfile\nNode 22.\n\n## Rules\nNothing else.\n";
const SOURCE = {
  state: "unread",
  folder: "/srv/shop",
  repository: "",
  agent_connected: true,
  agent_folder: "",
  files: 0,
  problem: "",
  can_fetch: false,
  busy: false,
};
const EVIDENCE = [{ path: "server.js", quote: "listen(PORT)", line: 3 }];

const QUESTIONS: Plan["questions"] = [
  {
    id: "target",
    topic: "target",
    ask: "Where should it run?",
    why: "Everything else follows from it.",
    kind: "one",
    options: [
      { id: "laptop", label: "On my computer", detail: "Free, and only while it is on." },
      { id: "aws", label: "On AWS", detail: "About 15 dollars a month." },
    ],
    recommended: ["laptop"],
    because: "It is a first try.",
    only_if: null,
    evidence: EVIDENCE,
  },
  {
    id: "region",
    topic: "target",
    ask: "In which AWS region?",
    why: "It decides how far the data travels.",
    kind: "text",
    options: [],
    recommended: ["eu-central-1"],
    because: "Your users are in Europe.",
    only_if: { question: "target", any_of: ["aws"] },
    evidence: [],
  },
  {
    id: "extras",
    topic: "recovery",
    ask: "What should happen when it crashes?",
    why: "Nothing restarts it today.",
    kind: "many",
    options: [
      { id: "restart", label: "Start it again", detail: "" },
      { id: "alert", label: "Tell me", detail: "" },
    ],
    recommended: ["restart"],
    because: "It costs nothing.",
    only_if: null,
    evidence: [],
  },
];

const EMPTY: Plan = {
  id: "plan-1",
  project_id: PROJECT.id,
  mode: "manual",
  stage: "created",
  endpoint_id: null,
  wish: "",
  readiness: { score: 41, checks: [] },
  understanding: null,
  questions: [],
  settled: [],
  answers: {},
  files: [],
  delivery: [],
  left_out: [],
  brief: null,
  brief_edited: false,
  history: [],
  working: null,
  problem: null,
  generation_run_id: null,
  written: [],
  stale: false,
  warnings: [],
  created_at: null,
};
const CONSULTED: Partial<Plan> = {
  stage: "consulted",
  questions: QUESTIONS,
  understanding: {
    summary: "A small shop in Node.",
    services: [{ name: "shop", path: ".", kind: "api", runs_with: "node server.js", port: 4100 }],
    concerns: [
      {
        title: "Sessions live in memory",
        detail: "A restart logs everybody out.",
        severity: "warning",
        evidence: EVIDENCE,
      },
    ],
  },
  settled: [
    {
      topic: "data",
      decision: "Postgres.",
      because: "The code already uses it.",
      evidence: EVIDENCE,
    },
  ],
};
const PROPOSED: Partial<Plan> = {
  stage: "proposed",
  files: [
    {
      path: "Dockerfile",
      action: "create",
      kind: "deployment",
      purpose: "Builds the image",
      because: "Nothing builds one today.",
      needed: true,
      details: [
        {
          id: "health",
          label: "Health check",
          why: "Docker sees when it hangs.",
          recommended: true,
          on: null,
        },
        { id: "debug", label: "Debug tools", why: "", recommended: false, on: null },
      ],
      fixes: ["dockerfile_present"],
      include: true,
      note: "",
    },
    {
      path: "ops/backup.sh",
      action: "create",
      kind: "deployment",
      purpose: "Copies the database every night",
      because: "",
      needed: false,
      details: [],
      fixes: [],
      include: true,
      note: "",
    },
  ],
  delivery: [
    {
      kind: "docker",
      title: "Run it on this computer",
      what_happens: "Builds the image and starts it.",
      files: ["Dockerfile"],
      settings: { environment: ["DATABASE_URL"] },
      needs: [],
      missing: [],
    },
  ],
  left_out: [{ what: "Kubernetes", because: "One container is enough.", findings: [] }],
};

let server: FakeServer;
let plan: Plan | null;

function keep(change: Partial<Plan>): Plan {
  plan = { ...(plan ?? EMPTY), ...change };
  return plan;
}

function streams(change: Partial<Plan>): () => Frames {
  return () =>
    new Frames([
      ["status", { state: "working" }],
      ["progress", { state: "note", text: "Reading the whole project" }],
      ["progress", { state: "thinking", text: "It listens on 4100." }],
      ["complete", { state: "done", plan: keep(change) }],
    ]);
}

beforeEach(() => {
  plan = null;
  push.mockReset();
  localStorage.clear();
  /** The change set of every writing, by its number. */
  const changeSets: string[] = [];
  const deployments: Record<string, unknown>[] = [];
  const variables: { key: string }[] = [];
  server = new FakeServer()
    .on("GET /projects/:p/plans", () => ({ plans: plan ? [plan] : [] }))
    .on("GET /projects/:p/readiness", {
      project_id: PROJECT.id,
      score: 41,
      level: "needs_improvement",
      indexed: true,
      evaluated_paths: 12,
      categories: {},
      recommendations: [],
      summary_report: "",
      checks: [
        {
          id: "dockerfile_present",
          category: "containerization",
          passed: false,
          points: 0,
          max_points: 40,
          evidence: "",
          why_it_matters: "",
        },
      ],
    })
    .on("GET /generation/models", [
      {
        endpoint_id: null,
        model: "gemini-3.8-flash",
        provider: "google",
        available: true,
        reason: null,
      },
    ])
    .on("POST /projects/:p/plans", (body: { mode: PlanMode; wish: string }) =>
      keep({ ...EMPTY, mode: body.mode, wish: body.wish }),
    )
    .on("POST /plans/:p/consult", streams(CONSULTED))
    .on("PUT /plans/:p/answers", (body: { answers: Plan["answers"] }) =>
      keep({ stage: "answered", answers: body.answers }),
    )
    .on("POST /plans/:p/files", streams(PROPOSED))
    .on("PUT /plans/:p/files", (body: { files: { path: string; include: boolean }[] }) =>
      keep({
        stage: "chosen",
        files: (plan?.files ?? []).map((f) => ({
          ...f,
          include: body.files.find((d) => d.path === f.path)?.include ?? true,
        })),
      }),
    )
    .on("POST /plans/:p/prompt", streams({ stage: "briefed", brief: BRIEF }))
    .on("PUT /plans/:p/prompt", (body: { text: string }) =>
      keep({ stage: "briefed", brief: body.text, brief_edited: true }),
    )
    .on("POST /generation/runs", ({ repair }: { repair?: boolean }) => {
      const number = changeSets.push("pending_approval");
      const history = plan?.history ?? [];
      keep({
        stage: "generated",
        generation_run_id: `run-${number}`,
        history: repair
          ? [...history.slice(0, -1), { ...history.at(-1)!, corrected_by: `run-${number}` }]
          : history,
      });
      return new Frames([
        ["progress", { state: "writing" }],
        ["token", { path: "Dockerfile", text: "FROM node", attempt: 1 }],
        [
          "validation",
          { passed: false, findings: ["Dockerfile: no such image tag"], advice: [], dropped: [] },
        ],
        ["token", { path: "Dockerfile", text: "FROM node:22-slim\n", attempt: 2 }],
        [
          "complete",
          {
            state: "accepted",
            files: ["Dockerfile"],
            notes: [{ path: "Dockerfile", message: "Pin the digest later." }],
            dropped: [],
            reviewed: true,
            change_set_id: `cs-${number}`,
            change_set_status: "pending_approval",
            readiness: {
              before: 41,
              after: 66,
              gained: [{ id: "dockerfile_present", before: 0, after: 40 }],
              lost: [],
            },
          },
        ],
      ]);
    })
    .on("GET /generation/runs/:r", (_: undefined, path: string) => {
      const number = Number(path.split("-").at(-1));
      return { change_set_id: `cs-${number}`, change_set_status: changeSets[number - 1] };
    })
    .on("GET /approvals/:c", (_: undefined, path: string) => ({
      id: path.split("/").at(-1),
      status: changeSets[Number(path.split("-").at(-1)) - 1],
      version: 7,
      items: [
        {
          file_path: "Dockerfile",
          action: "create",
          old_content: null,
          new_content: "FROM node:22-slim\n",
        },
      ],
    }))
    .on("POST /approvals/:c/approve", (_: undefined, path: string) => {
      changeSets[Number(path.replace("/approve", "").split("-").at(-1)) - 1] = "applied";
      return {};
    })
    .on("GET /projects/:p/environments", {
      environments: [
        {
          id: "env-1",
          name: "staging",
          kind: "staging",
          requires_approval: false,
          k8s_context: null,
          position: 0,
        },
      ],
    })
    .on("GET /projects/:p/environments/:e/variables", () => ({ variables }))
    .on("PUT /projects/:p/environments/:e/variables", (body: { key: string }) => {
      variables.push({ key: body.key });
      return {};
    })
    .on("GET /secrets", [])
    .on("GET /projects/:p/learning/preferences", { preferences: [] })
    .on("GET /projects/:p/deployments", () => ({ deployments }))
    .on("POST /projects/:p/deployments", (body: { step: number; plan_id: string }) => {
      const broken = deployments.length === 0;
      deployments.unshift({
        id: `d-${deployments.length + 1}`,
        environment_id: "env-1",
        change_set_id: "cs-2",
        status: broken ? "failed" : "applied",
        healthy: broken ? null : true,
        stable: !broken,
        manifests: ["Dockerfile"],
        plan_id: body.plan_id,
        delivery: { kind: "docker", title: "Run it on this computer" },
        report: broken
          ? {
              phase: "image build",
              error: "the image could not be built",
              output: "npm ci: no lockfile",
            }
          : { address: "http://localhost:4100", healthy: true },
      });
      return { deployment: deployments[0], requires_approval: false };
    })
    .install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(mode?: PlanMode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <PlanFlow project={PROJECT} startMode={mode} />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

async function upTo(step: "questions" | "files" | "prompt", mode: PlanMode = "manual") {
  const user = open(mode);
  await user.click(await screen.findByTestId("start-plan"));
  await screen.findByTestId("decide-for-me");
  if (step === "questions") return user;
  await user.click(screen.getByRole("radio", { name: /on my computer/i }));
  await user.click(screen.getByRole("checkbox", { name: /start it again/i }));
  await user.click(screen.getByTestId("answers-done"));
  await screen.findByTestId("file-Dockerfile");
  if (step === "files") return user;
  await user.click(screen.getByTestId("files-done"));
  await screen.findByTestId("generate-prompt");
  return user;
}

/** The engineer finds out why the first deployment failed. */
function foundTheLockfile() {
  server.on(
    "POST /projects/:p/fix",
    () =>
      new Frames([
        [
          "complete",
          {
            state: "done",
            plan: keep({
              history: [
                {
                  what_happened: "The image could not be built.",
                  cause: "The lockfile is not copied.",
                  log_quote: "no lockfile",
                  evidence: [],
                  sure: "certain",
                  changes: [{ path: "Dockerfile", why: "Copy package-lock.json" }],
                  user_must: [],
                  phase: "image build",
                  source: { deployment_id: "d-1" },
                  at: "2026-12-22T10:00:00Z",
                },
              ],
            }),
          },
        ],
      ]),
  );
}

describe("before anything is asked", () => {
  it("starts from the score, with what the user wants to say first", async () => {
    const user = open();
    expect(await screen.findByTestId("plan-score")).toHaveTextContent("41");
    await user.type(screen.getByLabelText(/anything i should know/i), "It must be cheap.");
    await user.click(screen.getByTestId("start-plan"));
    await screen.findByTestId("question-target");
    expect(server.made("POST", "/plans")[0].body).toMatchObject({
      wish: "It must be cheap.",
      mode: "manual",
    });
  });

  it("reads the project first when it has never been read", async () => {
    server
      .on("GET /projects/:p/readiness", {
        score: 0,
        indexed: false,
        evaluated_paths: 0,
        categories: {},
        checks: [],
        recommendations: [],
      })
      .on("GET /projects/:p/source", SOURCE)
      .on("POST /projects/:p/source", { ...SOURCE, state: "reading", busy: true });
    const user = open();
    await user.click(await screen.findByTestId("scan-first"));
    expect(screen.queryByTestId("start-plan")).toBeNull();
    expect(await screen.findByText(/reading the project/i)).toBeInTheDocument();
    expect(server.made("POST", "/source")).toHaveLength(1);
  });

  it("says what refused the first step, although a plan was made", async () => {
    server.on(
      "POST /plans/:p/consult",
      new Refusal(403, "You do not have permission to perform this action."),
    );
    const user = open();
    await user.click(await screen.findByTestId("start-plan"));
    expect(await screen.findByText(/You do not have permission/)).toBeInTheDocument();
    expect(screen.getByTestId("start-plan")).toBeEnabled();
  });

  it("says why it cannot think, and where that is put right", async () => {
    server.on(
      "POST /projects/:p/plans",
      new Refusal(422, "No AI model is ready. Add a Google Gemini API key on the Models page."),
    );
    const user = open();
    await user.click(await screen.findByTestId("start-plan"));
    expect(await screen.findByRole("link", { name: /open the models page/i })).toHaveAttribute(
      "href",
      "/models",
    );
  });
});

describe("the questions", () => {
  it("show what was understood, and ask only what the answers so far make matter", async () => {
    const user = await upTo("questions");
    expect(screen.getByText("A small shop in Node.")).toBeInTheDocument();
    expect(screen.getByText("Sessions live in memory")).toBeInTheDocument();
    expect(screen.getAllByText("server.js:3").length).toBeGreaterThan(0);
    expect(screen.queryByTestId("question-region")).toBeNull();
    expect(screen.getByTestId("answers-done")).toBeDisabled();

    await user.click(screen.getByRole("radio", { name: /on aws/i }));
    const region = await screen.findByTestId("question-region");
    await user.type(within(region).getByRole("textbox"), "eu-west-1");
    await user.click(screen.getByRole("checkbox", { name: /start it again/i }));
    await user.click(screen.getByRole("checkbox", { name: /tell me/i }));
    await user.click(screen.getByTestId("answers-done"));
    await screen.findByTestId("file-Dockerfile");

    const [sent] = server.made("PUT", "/answers");
    expect(sent.body).toEqual({
      decide_for_me: false,
      answers: {
        target: { choice: ["aws"], text: "", by: "user" },
        region: { choice: [], text: "eu-west-1", by: "user" },
        extras: { choice: ["restart", "alert"], text: "", by: "user" },
      },
    });
  });

  it("do not insist on an answer that only the user could have, and may not have", async () => {
    const user = await upTo("questions");
    await user.click(screen.getByRole("radio", { name: /on aws/i }));
    await screen.findByTestId("question-region");
    await user.click(screen.getByRole("checkbox", { name: /start it again/i }));
    expect(screen.queryByText(/questions? left/)).toBeNull();
    await user.click(screen.getByTestId("answers-done"));
    await waitFor(() => expect(server.made("PUT", "/answers")).toHaveLength(1));
  });

  it("can be left to the engineer, who then goes on to the files by itself", async () => {
    const user = await upTo("questions");
    await user.click(screen.getByTestId("decide-for-me"));
    expect(await screen.findByTestId("file-Dockerfile")).toBeInTheDocument();
    expect(server.made("PUT", "/answers")[0].body).toMatchObject({ decide_for_me: true });
  });
});

describe("the files", () => {
  it("are written the way the user switched them", async () => {
    const user = await upTo("files");
    expect(screen.getByText("Kubernetes.")).toBeInTheDocument();
    const health = screen.getByRole("switch", { name: "Health check in Dockerfile" });
    expect(health).toHaveAttribute("aria-checked", "true");
    await user.click(health);
    await user.click(screen.getByRole("switch", { name: "Write ops/backup.sh" }));
    await user.type(screen.getByLabelText("Anything else for Dockerfile"), "Use port 8080");
    await user.click(screen.getByTestId("files-done"));
    await screen.findByTestId("generate-prompt");
    expect(server.made("PUT", "/files")[0].body).toEqual({
      files: [
        {
          path: "Dockerfile",
          include: true,
          details: { health: false, debug: false },
          note: "Use port 8080",
        },
        { path: "ops/backup.sh", include: false, details: {}, note: "" },
      ],
      add: [],
    });
  });

  it("can be more than the engineer thought of", async () => {
    const user = await upTo("files");
    const add = async (path: string, purpose: string) => {
      await user.type(screen.getByLabelText("Path of the file"), path);
      await user.type(screen.getByLabelText("What it is for"), purpose);
      await user.click(screen.getByRole("button", { name: "Add it" }));
    };
    await user.click(screen.getByText("Add another file"));
    await add("docs/runbook.md", "What to do at night");
    await add("ops/old.sh", "Not needed after all");
    expect(screen.getByLabelText("Path of the file")).toHaveValue("");
    await user.click(screen.getAllByRole("button", { name: "Remove" })[1]);
    expect(screen.queryByText("ops/old.sh")).toBeNull();
    await user.click(screen.getByTestId("files-done"));
    await screen.findByTestId("generate-prompt");
    expect(server.made("PUT", "/files")[0].body).toMatchObject({
      add: [{ path: "docs/runbook.md", purpose: "What to do at night" }],
    });
  });

  it("warn before a file goes that the deployment needs", async () => {
    const user = await upTo("files");
    await user.click(screen.getByRole("switch", { name: "Write Dockerfile" }));
    expect(screen.getByText("The deployment cannot work without this file.")).toBeInTheDocument();
    expect(screen.getByText(/cannot run while Dockerfile is off/i)).toBeInTheDocument();
  });
});

describe("the prompt", () => {
  it("does not exist until its button is pressed", async () => {
    const user = await upTo("prompt");
    expect(server.made("POST", "/prompt")).toHaveLength(0);
    expect(screen.queryByTestId("prompt-text")).toBeNull();
    await user.click(screen.getByTestId("generate-prompt"));
    expect(await screen.findByTestId("prompt-text")).toHaveValue(BRIEF);
    expect(server.made("POST", "/generation/runs")).toHaveLength(0);
  });

  it("is the user's to change, and says what a change does to the files", async () => {
    const user = await upTo("prompt");
    await user.click(screen.getByTestId("generate-prompt"));
    const text = await screen.findByTestId("prompt-text");
    await user.click(text);
    await user.keyboard("{Control>}{End}{/Control}Never use root.");
    await user.click(screen.getByTestId("prompt-done"));
    await screen.findByTestId("write-files");
    expect(server.made("PUT", "/prompt")[0].body).toEqual({ text: `${BRIEF}Never use root.` });
  });
});

describe("step by step", () => {
  it("writes, waits for the user, delivers, and repairs what failed", async () => {
    const user = await upTo("prompt");
    await user.click(screen.getByTestId("generate-prompt"));
    await user.click(await screen.findByTestId("prompt-done"));
    await user.click(await screen.findByTestId("write-files"));

    expect(await screen.findByTestId("score-move")).toHaveTextContent("from 41 to 66");
    expect(screen.getByTestId("file-text")).toHaveTextContent("FROM node:22-slim");
    expect(screen.getByText(/pin the digest later/i)).toBeInTheDocument();
    expect(server.made("POST", "/approve")).toHaveLength(0);
    await user.click(await screen.findByTestId("place-files"));
    expect(server.made("POST", "/approve")[0].body).toEqual({ comment: null, expected_version: 7 });
    await user.click(await screen.findByTestId("write-done"));

    await user.type(await screen.findByLabelText("DATABASE_URL"), "postgres://db/shop");
    // Without the value the step could only fail, so it cannot be started yet.
    expect(screen.getByTestId("run-step-0")).toBeDisabled();
    await user.click(screen.getByTestId("save-values"));
    await waitFor(() => expect(screen.queryByTestId("values-needed")).toBeNull());
    expect(server.made("PUT", "/variables")[0].body).toEqual({
      key: "DATABASE_URL",
      value: "postgres://db/shop",
      is_secret: true,
    });

    await user.click(screen.getByTestId("run-step-0"));
    expect(await screen.findByTestId("deployment-failure")).toHaveTextContent(
      "npm ci: no lockfile",
    );
    expect(server.made("POST", "/deployments")[0].body).toEqual({
      environment_id: "env-1",
      plan_id: "plan-1",
      step: 0,
      auto_approve: true,
    });
    foundTheLockfile();
    // The cause can lie outside the files, for example Docker that was not started, so running it again needs no diagnosis.
    expect(screen.getByTestId("run-step-0")).toHaveTextContent("Run it again");
    await user.click(screen.getByTestId("diagnose"));
    expect(
      await screen.findByText("The lockfile is not copied.", { exact: false }),
    ).toBeInTheDocument();
    expect(server.made("POST", "/fix")[0].body).toEqual({ deployment_id: "d-1" });
    await user.click(screen.getByTestId("correct-files"));
    // The correction stays beside the failure it corrects, and waits for the user like every other file.
    await user.click(await screen.findByTestId("place-files"));
    expect(screen.getByText("The lockfile is not copied.", { exact: false })).toBeInTheDocument();
    expect(server.made("POST", "/approve").at(-1)?.path).toContain("cs-2");
    await user.click(await screen.findByTestId("retry-step"));
    expect(server.made("POST", "/generation/runs").at(-1)?.body).toEqual({
      plan_id: "plan-1",
      repair: true,
    });
    expect(await screen.findByRole("link", { name: "http://localhost:4100" })).toBeInTheDocument();
  });
});

describe("a page that is opened again", () => {
  it("keeps the correction beside the failure it corrects, at every point of it", async () => {
    const user = await upTo("prompt");
    await user.click(screen.getByTestId("generate-prompt"));
    await user.click(await screen.findByTestId("prompt-done"));
    await user.click(await screen.findByTestId("write-files"));
    await user.click(await screen.findByTestId("place-files"));
    await user.click(await screen.findByTestId("write-done"));
    await user.type(await screen.findByLabelText("DATABASE_URL"), "postgres://db/shop");
    await user.click(screen.getByTestId("save-values"));
    await waitFor(() => expect(screen.getByTestId("run-step-0")).toBeEnabled());
    await user.click(screen.getByTestId("run-step-0"));
    await screen.findByTestId("deployment-failure");
    foundTheLockfile();

    const again = async (expected: string) => {
      cleanup();
      open();
      await screen.findByTestId(expected);
      expect(screen.getByTestId("deployment-failure")).toBeInTheDocument();
    };
    await again("diagnose");
    await user.click(screen.getByTestId("diagnose"));
    await screen.findByTestId("correct-files");
    await again("correct-files");
    await user.click(screen.getByTestId("correct-files"));
    await screen.findByTestId("place-files");
    await again("place-files");
    await user.click(screen.getByTestId("place-files"));
    await screen.findByTestId("retry-step");
    await again("retry-step");
    expect(server.made("POST", "/fix")).toHaveLength(1);
    expect(server.made("POST", "/generation/runs")).toHaveLength(2);
  });
});

describe("automatic", () => {
  it("asks the same questions and then runs the same plan without the user", async () => {
    server
      .on("POST /projects/:p/autonomous-deploy", { id: "auto-1" })
      .on("POST /projects/:p/autonomous-deploy/:r/start", {});
    const user = await upTo("prompt", "automatic");
    await user.click(screen.getByTestId("generate-prompt"));
    await user.click(await screen.findByTestId("prompt-done"));
    const start = await screen.findByTestId("start-automatic");
    await user.type(await screen.findByLabelText("DATABASE_URL"), "postgres://db/shop");
    expect(start).toBeDisabled();
    await user.click(screen.getByTestId("save-values"));
    await waitFor(() => expect(start).toBeEnabled());
    expect(screen.queryByTestId("write-files")).toBeNull();
    await user.click(start);
    await waitFor(() =>
      expect(push).toHaveBeenCalledWith("/projects/p-1/autonomous-deploy/auto-1"),
    );
    expect(server.made("POST", "/autonomous-deploy")[0].body).toEqual({
      strategy: "plan",
      plan_id: "plan-1",
      environment_id: "env-1",
    });
  });
});

describe("coming back", () => {
  it("is still automatic when the plan was, unless the link says otherwise", async () => {
    keep({ ...CONSULTED, mode: "automatic" });
    open();
    expect(await screen.findByTestId("mode-automatic")).toHaveAttribute("aria-checked", "true");
    cleanup();
    open("manual");
    expect(await screen.findByTestId("mode-manual")).toHaveAttribute("aria-checked", "true");
  });

  it("finds the plan where it was left", async () => {
    keep({
      ...CONSULTED,
      ...PROPOSED,
      answers: { target: { choice: ["laptop"], text: "", by: "user" } },
    });
    open();
    expect(await screen.findByTestId("file-Dockerfile")).toBeInTheDocument();
    expect(screen.getByTestId("step-2")).toHaveAttribute("data-state", "done");
  });

  it("says when the project changed since", async () => {
    keep({ ...CONSULTED, ...PROPOSED, stale: true });
    const user = open();
    await user.click(await screen.findByRole("button", { name: "plan it again" }));
    expect(await screen.findByTestId("start-plan")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /go back to the plan i have/i }));
    expect(await screen.findByTestId("file-Dockerfile")).toBeInTheDocument();
  });

  it("keeps what the user had said when the engineer could not answer", async () => {
    keep({ wish: "It must be cheap.", problem: "The AI provider is overloaded right now." });
    open();
    expect(await screen.findByText("The AI provider is overloaded right now.")).toBeInTheDocument();
    expect(screen.getByLabelText(/anything i should know/i)).toHaveValue("It must be cheap.");
  });

  it("says in words that the connection broke off while the engineer was thinking", async () => {
    keep({ ...EMPTY });
    const line = new LiveFrames();
    server.on("POST /plans/:id/consult", line);
    const user = open();
    await user.click(await screen.findByTestId("start-plan"));
    line.say("progress", { state: "note", text: "Reading the whole project" });
    expect(await screen.findByText("Reading the whole project")).toBeInTheDocument();
    line.breakOff();
    expect(await screen.findByText(/the connection broke off/i)).toBeInTheDocument();
    expect(screen.queryByText("network error")).toBeNull();
  });

  it("offers an interrupted step again instead of a page without a way on", async () => {
    keep({
      ...CONSULTED,
      stage: "answered",
      problem: "The AI provider did not answer.",
      answers: {},
    });
    const user = open();
    expect(await screen.findByText("The AI provider did not answer.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Work out the files" }));
    expect(await screen.findByTestId("file-Dockerfile")).toBeInTheDocument();
  });
});
