// SPDX-License-Identifier: Apache-2.0
/**
 * The engineer beside the user. It must notice what is done without ever being told what was typed, must stay quiet
 * when it has nothing to say or was switched off, and must answer from the page the user is on.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render as show, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeServer, Frames, Refusal } from "./support/fake-server";

let pathname = "/readiness";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => ({ push: vi.fn() }),
}));

import { askEngineer, EngineerPanel } from "@/features/engineer/EngineerPanel";
import { Remembered } from "@/features/engineer/Remembered";
import { Said } from "@/features/engineer/Said";
import { onActivity, reportActivity, type Activity } from "@/lib/activity";
import { api } from "@/lib/api";
import { useCurrentProjectStore } from "@/lib/current-project";
import { clearSession, setSession } from "@/lib/session";

const PROJECT = "11111111-1111-1111-1111-111111111111";
const WARNING = {
  kind: "warning",
  text: "That secret is only stored for development.",
  because: "Your plan deploys to production.",
  open: { path: "/vault", label: "Open the vault" },
};
let server: FakeServer;

beforeEach(() => {
  pathname = "/readiness";
  localStorage.clear();
  setSession("a.b.c", { subject: "me", sessionId: null, role: "admin" });
  useCurrentProjectStore.setState({ projectId: PROJECT });
  Element.prototype.scrollIntoView = vi.fn();
  server = new FakeServer()
    .on("POST /engineer/observe", { remark: null, why: "nothing_to_say" })
    .on("POST /secrets", { id: "s-1" })
    .install();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  clearSession();
});

function render(element: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return show(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
}

async function wait(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe("looking along", () => {
  it("looks once after a pause, at all that was done, and never at what was typed", async () => {
    vi.useFakeTimers();
    render(<EngineerPanel />);
    await act(async () => {
      await api.post("/secrets", { key: "STRIPE_KEY", value: "sk_live_very_secret" });
    });
    await act(async () => {
      await api.post("/secrets", { key: "OTHER", value: "x" });
    });
    await wait(5000);
    const looks = server.made("POST", "/engineer/observe");
    expect(looks).toHaveLength(1);
    expect(looks[0].body).toEqual({
      page: "/readiness",
      project_id: PROJECT,
      did: [
        { method: "POST", path: "/secrets", status: 200 },
        { method: "POST", path: "/secrets", status: 200 },
      ],
    });
    expect(JSON.stringify(looks)).not.toContain("sk_live");
    expect(screen.queryByTestId("engineer-remark")).toBeNull();
  });

  it("speaks up beside the page, says why, and leads to the place", async () => {
    server.on("POST /engineer/observe", { remark: WARNING, why: null });
    vi.useFakeTimers();
    render(<EngineerPanel />);
    await wait(5000);
    vi.useRealTimers();
    const user = userEvent.setup();
    expect(screen.getByTestId("engineer-remark")).toHaveTextContent(WARNING.text);
    expect(screen.getByRole("link", { name: "Open the vault" })).toHaveAttribute("href", "/vault");
    await user.click(screen.getByRole("button", { name: "Why?" }));
    expect(screen.getByTestId("engineer-panel")).toHaveTextContent(WARNING.because);
  });

  it("stops looking when it is told to, and still answers", async () => {
    const user = userEvent.setup();
    render(<EngineerPanel />);
    await user.click(screen.getByTestId("engineer-open"));
    await user.click(screen.getByRole("switch", { name: "Look along while I work" }));
    cleanup();
    server.calls.length = 0;
    vi.useFakeTimers();
    render(<EngineerPanel />);
    await act(async () => {
      await api.post("/secrets", { key: "A", value: "b" });
    });
    await wait(10_000);
    expect(server.made("POST", "/engineer/observe")).toHaveLength(0);
    vi.useRealTimers();
    // The choice is kept, so it is taken back for the next test, and it works again.
    await user.click(screen.getByTestId("engineer-open"));
    await user.click(screen.getByRole("switch", { name: "Look along while I work" }));
    await waitFor(() => expect(server.made("POST", "/engineer/observe")).toHaveLength(1), {
      timeout: 5000,
    });
  });

  it("asks nothing before somebody is signed in", async () => {
    clearSession();
    vi.useFakeTimers();
    render(<EngineerPanel />);
    await wait(10_000);
    expect(server.calls).toHaveLength(0);
  });

  it("says what it needs when there is no model to think with", async () => {
    server.on("POST /engineer/observe", { remark: null, why: "no_model" });
    vi.useFakeTimers();
    render(<EngineerPanel />);
    await wait(5000);
    vi.useRealTimers();
    await userEvent.setup().click(screen.getByTestId("engineer-open"));
    expect(screen.getByRole("link", { name: "Models page" })).toHaveAttribute("href", "/models");
  });
});

describe("being asked", () => {
  const answers = (text: string) =>
    new Frames([
      ["token", { text: text.slice(0, 5) }],
      ["token", { text: text.slice(5) }],
      ["complete", { answer: text }],
    ]);

  it("answers from the page and the project the user is on, and remembers the conversation", async () => {
    pathname = "/projects/22222222-2222-2222-2222-222222222222/deploy";
    server.on("POST /engineer/ask", answers("Port 4100, from server.js."));
    const user = userEvent.setup();
    render(<EngineerPanel />);
    await user.click(screen.getByTestId("engineer-open"));
    await user.type(screen.getByLabelText("Ask the engineer"), "Which port?{Enter}");
    expect(await screen.findByText("Port 4100, from server.js.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Ask the engineer"), "Why that one?{Enter}");
    await waitFor(() => expect(server.made("POST", "/engineer/ask")).toHaveLength(2));
    const [first, second] = server.made("POST", "/engineer/ask").map((call) => call.body);
    expect(first).toEqual({
      question: "Which port?",
      before: "",
      page: pathname,
      project_id: "22222222-2222-2222-2222-222222222222",
      finding: null,
      history: [],
    });
    expect(second).toMatchObject({
      history: [
        { who: "user", text: "Which port?" },
        { who: "engineer", text: "Port 4100, from server.js." },
      ],
    });
  });

  it("opens with the answer when another page asks about a finding", async () => {
    server.on("POST /engineer/ask", answers("Add a user to the image."));
    render(<EngineerPanel />);
    act(() =>
      askEngineer({ text: "What about this?", finding: "dockerfile_non_root", projectId: PROJECT }),
    );
    expect(await screen.findByText("Add a user to the image.")).toBeInTheDocument();
    expect(server.made("POST", "/engineer/ask")[0].body).toMatchObject({
      finding: "dockerfile_non_root",
      project_id: PROJECT,
    });
  });

  it("says why there is no answer", async () => {
    server.on(
      "POST /engineer/ask",
      new Refusal(422, "Add a Google Gemini API key on the Models page."),
    );
    const user = userEvent.setup();
    render(<EngineerPanel />);
    await user.click(screen.getByTestId("engineer-open"));
    await user.type(screen.getByLabelText("Ask the engineer"), "Hello?{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a Google Gemini API key");
  });
});

describe("what the engineer writes", () => {
  it("is shown as text, whatever is in it", () => {
    const { container } = render(
      <Said
        text={
          'Use **two** steps, see [the vault](/vault) or [this](https://evil.example/x):\n\n1. `npm ci`\n2. <img src=x onerror="alert(1)">\n\n```\nFROM node\n\nUSER node\n```'
        }
      />,
    );
    expect(screen.getByText("two").tagName).toBe("STRONG");
    expect(screen.getByRole("link", { name: "the vault" })).toHaveAttribute("href", "/vault");
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toBe("FROM node\n\nUSER node");
  });
});

describe("what is reported of a change", () => {
  it("is its method, path and outcome, and nothing about signing in or the plan itself", () => {
    const heard: Activity[] = [];
    const stop = onActivity((activity) => void heard.push(activity));
    reportActivity("post", "/projects?token=abc", 201);
    reportActivity("GET", "/projects", 200);
    reportActivity("POST", "/auth/refresh", 200);
    reportActivity("POST", "/engineer/ask", 200);
    reportActivity("PUT", "/plans/1/answers", 200);
    reportActivity("POST", "/projects/1/plans", 201);
    stop();
    reportActivity("DELETE", "/projects/1", 204);
    expect(heard).toEqual([{ method: "POST", path: "/projects", status: 201 }]);
  });
});

describe("what it keeps in mind", () => {
  interface Kept {
    id: string;
    statement: string;
    source: string;
    evidence_count: number;
    active: boolean;
  }
  let kept: Kept[];

  beforeEach(() => {
    kept = [
      {
        id: "1",
        statement: "Pin every image to a version.",
        source: "reflected",
        evidence_count: 3,
        active: true,
      },
    ];
    server
      .on("GET /projects/:p/learning/preferences", () => ({ preferences: kept }))
      .on("POST /projects/:p/learning/preferences", (body: { statement: string }) => {
        kept = [
          ...kept,
          { id: "2", source: "stated", evidence_count: 0, active: true, statement: body.statement },
        ];
        return {};
      })
      .on("PATCH /learning/preferences/:i", (body: { active: boolean }) => {
        kept = kept.map((one) => (one.id === "1" ? { ...one, ...body } : one));
        return {};
      })
      .on("DELETE /learning/preferences/:i", () => {
        kept = kept.filter((one) => one.id !== "2");
        return {};
      });
  });

  it("is shown, added to, switched off and taken back by the user", async () => {
    const user = userEvent.setup();
    render(<Remembered projectId={PROJECT} />);
    const box = await screen.findByTestId("remembered");
    expect(
      await within(box).findByText(/worked out from 3 decisions of yours/i),
    ).toBeInTheDocument();
    await user.type(screen.getByLabelText("Something to remember"), "Always use pnpm{Enter}");
    expect(await screen.findByText("Always use pnpm")).toBeInTheDocument();
    expect(server.made("POST", "/learning/preferences")[0].body).toEqual({
      scope: "general",
      statement: "Always use pnpm",
    });
    const pinned = screen.getByRole("switch", { name: "Keep to: Pin every image to a version." });
    await user.click(pinned);
    await waitFor(() => expect(pinned).toHaveAttribute("aria-checked", "false"));
    await user.click(screen.getByRole("button", { name: "Forget: Always use pnpm" }));
    await waitFor(() => expect(screen.queryByText("Always use pnpm")).toBeNull());
  });

  it("can start from something said in passing", async () => {
    server.on("POST /engineer/ask", new Frames([["complete", { answer: "Noted." }]]));
    const user = userEvent.setup();
    render(<EngineerPanel />);
    await user.click(screen.getByTestId("engineer-open"));
    await user.type(screen.getByLabelText("Ask the engineer"), "We never deploy on Fridays{Enter}");
    await screen.findByText("Noted.");
    await user.click(screen.getByRole("button", { name: /remember this for the project/i }));
    expect(await screen.findByText(/i will keep that in mind/i)).toBeInTheDocument();
    expect(kept.at(-1)?.statement).toBe("We never deploy on Fridays");
  });
});

describe("when it is not sure", () => {
  const asks = (many: boolean) => ({
    state: "done", answer: "There are two.", job: null,
    question: { ask: "Which shop?", options: ["The web shop", "The API"], many },
  }); // prettier-ignore
  const open = async (many: boolean) => {
    server.on("POST /engineer/ask", new Frames([["complete", asks(many)]]));
    render(<EngineerPanel />);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("engineer-open"));
    await user.type(screen.getByLabelText("Ask the engineer"), "deploy the shop on vercel{Enter}");
    await screen.findByTestId("engineer-question");
    return user;
  };
  const body = () => server.made("POST", "/engineer/ask").at(-1)!.body as Record<string, unknown>;

  it("offers what could be meant, and sends the answer with what was said before", async () => {
    const user = await open(false);
    server.on(
      "POST /engineer/ask",
      new Frames([["complete", { state: "done", answer: "I am on it.", job: null }]]),
    );
    await user.click(screen.getByRole("button", { name: "The API" }));
    expect(await screen.findByText("I am on it.")).toBeInTheDocument();
    expect(body()).toMatchObject({ question: "The API", before: "deploy the shop on vercel" });
    expect((body().history as { text: string }[]).at(-1)?.text).toContain(
      "Which shop? (The web shop / The API)",
    );
    expect(screen.queryByTestId("engineer-question")).toBeNull();
  });

  it("takes an answer that somebody types, when none of the offered ones is meant", async () => {
    const user = await open(false);
    server.on(
      "POST /engineer/ask",
      new Frames([["complete", { state: "done", answer: "I see.", job: null }]]),
    );
    await user.type(screen.getByLabelText("Type your own answer"), "the old shop{Enter}");
    expect(await screen.findByText("I see.")).toBeInTheDocument();
    expect(body()).toMatchObject({ question: "the old shop", before: "deploy the shop on vercel" });
  });

  it("lets several be ticked when several can be true, or something else be said", async () => {
    const user = await open(true);
    expect(screen.getByRole("button", { name: "Go on with these 0" })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: "The API" }));
    await user.click(screen.getByRole("checkbox", { name: "The web shop" }));
    expect(screen.getByLabelText("Type your own answer")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Go on with these 2" }));
    await waitFor(() => expect(body()).toMatchObject({ question: "The API, The web shop" }));
  });
});
