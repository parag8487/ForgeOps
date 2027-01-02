/**
 * What reaches the model of a project's preferences, and what was asked and answered. Phase 2 §2.13.
 *
 * An EXCLUDED preference has to be visible: it is the answer to "why did it ignore what I told it", and nothing in the
 * output shows it.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  LearningHistoryViewer,
  SkillFilePanel,
  type FeedbackRow,
} from "@/features/learning/LearningPanels";

const get = vi.fn();

vi.mock("@/lib/api/client", () => ({
  api: {
    get: (...args: unknown[]) => get(...args),
  },
}));

function mount(element: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
}

function feedback(overrides: Partial<FeedbackRow> = {}): FeedbackRow {
  return {
    id: "f1",
    generation_run_id: null,
    artifact_path: "Dockerfile",
    verdict: "rejected",
    comment: "",
    created_at: "2026-09-23T00:00:00Z",
    final_content_bytes: 0,
    ...overrides,
  };
}

beforeEach(() => {
  get.mockReset();
});

describe("the skill-file panel answers 'why did it ignore my preference'", () => {
  it("shows excluded preferences as an alert", async () => {
    get.mockResolvedValue({
      content: "## What this project's maintainers prefer\n\n- [dockerfile] Pin base images.\n",
      included_preference_ids: ["p1"],
      excluded_preferences: [
        {
          id: "p2",
          scope: "kubernetes",
          statement: "Always set resource limits.",
          evidence_count: 3,
        },
      ],
      explanation:
        "1 preference(s) injected; 1 did not fit the 2000-character budget and were left out.",
    });
    mount(<SkillFilePanel projectId="proj" />);
    const excluded = await screen.findByTestId("skill-file-excluded");
    expect(excluded.getAttribute("role")).toBe("alert");
    expect(excluded.textContent).toContain("why did it ignore my preference");
    expect(screen.getByTestId("excluded-p2").textContent).toContain("Always set resource limits");
  });

  it("shows the exact text that would be injected", async () => {
    get.mockResolvedValue({
      content: "## What this project's maintainers prefer\n\n- [dockerfile] Pin base images.\n",
      included_preference_ids: ["p1"],
      excluded_preferences: [],
      explanation: "1 preference(s) injected.",
    });
    mount(<SkillFilePanel projectId="proj" />);
    const content = await screen.findByTestId("skill-file-content");
    expect(content.textContent).toContain("Pin base images.");
    expect(screen.queryByTestId("skill-file-excluded")).toBeNull();
  });

  it("says an empty skill file is the honest state, not a load failure", async () => {
    get.mockResolvedValue({
      content: "",
      included_preference_ids: [],
      excluded_preferences: [],
      explanation: "No active preferences, so nothing is injected.",
    });
    mount(<SkillFilePanel projectId="proj" />);
    const empty = await screen.findByTestId("skill-file-empty");
    expect(empty.textContent).toContain("not a failure to load");
  });
});

describe("the history viewer", () => {
  it("shows an edit as the most informative verdict, with its size", async () => {
    get.mockResolvedValue({
      feedback: [feedback({ verdict: "edited", final_content_bytes: 412 })],
      injections: [],
      explanation: "1 feedback event(s) and 0 recorded injection(s).",
    });
    mount(<LearningHistoryViewer projectId="proj" />);
    const verdict = await screen.findByTestId("feedback-verdict-f1");
    expect(verdict.textContent).toContain("kept it with changes (412 bytes)");
    expect(screen.getByText(/learns most from a file you changed\s+yourself/)).toBeInTheDocument();
  });

  it("renders an absent reason as words rather than a blank", async () => {
    get.mockResolvedValue({
      feedback: [feedback()],
      injections: [],
      explanation: "1 feedback event(s) and 0 recorded injection(s).",
    });
    mount(<LearningHistoryViewer projectId="proj" />);
    const none = await screen.findByTestId("feedback-no-comment-f1");
    expect(none.textContent).toBe("no reason given");
  });

  it("distinguishes never-told from told-and-ignored", async () => {
    get.mockResolvedValue({
      feedback: [],
      injections: [],
      explanation:
        "No feedback has been recorded and nothing has been injected. The system has not been told anything about this project, which is different from having been told and ignoring it.",
    });
    mount(<LearningHistoryViewer projectId="proj" />);
    const explanation = await screen.findByTestId("history-explanation");
    expect(explanation.textContent).toContain("different from having been told and ignoring it");
  });

  it("renders error alert when compiling skill file fails", async () => {
    get.mockRejectedValue(new Error("Compile error"));
    mount(<SkillFilePanel projectId="proj-1" />);
    expect(await screen.findByTestId("skill-file-error")).toBeInTheDocument();
  });
});
