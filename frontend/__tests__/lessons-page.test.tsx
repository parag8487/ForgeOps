// SPDX-License-Identifier: Apache-2.0
// The Lessons page: what was learned, whether it helps, and who may do what with it.

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api,
}));

import LessonsPage from "@/app/(shell)/lessons/page";
import type { Figures, Learned, Lesson } from "@/features/lessons/types";
import { clearSession, setSession, type Role } from "@/lib/session";

const figures = (deployments: number, first: number, ran = deployments): Figures => ({
  deployments,
  ran,
  at_the_first_attempt: first,
  repairs_each: ran ? 0.5 : null,
});

const lesson = (changes: Partial<Lesson> = {}): Lesson => ({
  id: "l1",
  rule: "Install the server that starts the application in the image.",
  for_projects_with: ["django"],
  file: "dockerfile",
  state: "in_use",
  active: true,
  proven: 1,
  projects: 1,
  given: 0,
  helped: 0,
  came_back: 0,
  misled: 0,
  rule_state: "not_yet",
  rule_in_words: "The Dockerfile of a project with django contains `gunicorn`.",
  learned_at: "2026-12-26T10:00:00Z",
  confirmed_at: "2026-12-26T10:00:00Z",
  ...changes,
});

function learned(lessons: Lesson[], changes: Partial<Learned["measured"]> = {}): Learned {
  return {
    lessons,
    measured: {
      all: figures(0, 0),
      with_lessons: figures(0, 0),
      without_lessons: figures(0, 0),
      comparable: false,
      more_than_chance: false,
      enough: 10,
      months: [],
      ...changes,
    },
  };
}

function show(data: Learned, role: Role = "admin") {
  setSession("token", { subject: "u", sessionId: "s", role });
  api.get.mockResolvedValue(data);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <LessonsPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => {
  cleanup();
  clearSession();
});

describe("what was learned", () => {
  it("says when the first lesson will come", async () => {
    show(learned([]));
    expect(await screen.findByTestId("no-lessons")).toHaveTextContent(
      /first deployment that fails/,
    );
    expect(screen.getByTestId("measured-nothing")).toBeVisible();
  });

  it("tells the story of a lesson, and switches it off", async () => {
    show(learned([lesson({ projects: 3, given: 4, helped: 3, came_back: 1 })]));
    const card = await screen.findByTestId("lesson-l1");
    expect(card).toHaveTextContent(
      /Proven in 3 projects, given to 4 plans, the failure stayed away 3 times, it came back 1 time\./,
    );
    api.patch.mockResolvedValue(lesson({ active: false }));
    await userEvent.click(within(card).getByRole("switch"));
    expect(api.patch).toHaveBeenCalledWith("/lessons/l1", { active: false });
  });

  it.each([
    ["switched_off", /Switched off/],
    ["does_not_help", /came back too often/],
    ["was_wrong", /caused a failure/],
    ["old", /half a year/],
  ] as const)("says why one that is %s is not used", async (state, words) => {
    show(learned([lesson({ state })]));
    expect(await screen.findByTestId("lesson-l1")).toHaveTextContent(words);
  });

  it("forgets one, and shows why it could not", async () => {
    show(learned([lesson()]));
    api.delete.mockRejectedValue(new Error("The server did not answer."));
    await userEvent.click(await screen.findByTestId("forget-l1"));
    expect(await screen.findByRole("alert")).toHaveTextContent("The server did not answer.");
  });
});

describe("what could become a rule", () => {
  it("shows exactly what a file is searched for, and asks once", async () => {
    show(learned([lesson({ projects: 2, rule_state: "offered" })]));
    const offer = await screen.findByTestId("offer-l1");
    expect(offer).toHaveTextContent("The Dockerfile of a project with django contains gunicorn.");
    expect(offer).toHaveTextContent(/never stops a deployment/);
    api.post.mockResolvedValue(lesson({ rule_state: "agreed" }));
    await userEvent.click(screen.getByTestId("agree-l1"));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith("/lessons/l1/rule", { decision: "agreed" }),
    );
  });

  it("is decided by an administrator only", async () => {
    show(learned([lesson({ projects: 2, rule_state: "offered" })]), "developer");
    expect(await screen.findByTestId("offer-l1")).toHaveTextContent(/An administrator can/);
    expect(screen.queryByTestId("agree-l1")).toBeNull();
    expect(screen.getByRole("switch")).toBeEnabled();
  });

  it("can only be read by a viewer", async () => {
    show(learned([lesson()]), "viewer");
    expect(await screen.findByRole("switch")).toBeDisabled();
    expect(screen.queryByTestId("forget-l1")).toBeNull();
  });

  it("can be taken back", async () => {
    show(learned([lesson({ rule_state: "agreed" })]));
    api.post.mockResolvedValue(lesson({ rule_state: "refused" }));
    await userEvent.click(await screen.findByRole("button", { name: "No longer a rule" }));
    expect(api.post).toHaveBeenCalledWith("/lessons/l1/rule", { decision: "refused" });
  });
});

describe("whether it is getting better", () => {
  it.each([
    [figures(3, 3), figures(12, 6), false, false, /Too early to compare: 7 more deployments/],
    [figures(12, 8), figures(12, 7), true, false, /small enough to be chance/],
    [figures(40, 36), figures(40, 20), true, true, /clearly more deployments run/],
    [figures(40, 20), figures(40, 36), true, true, /fewer deployments run/],
  ])(
    "does not say more than the figures do (%#)",
    async (taught, untaught, comparable, more, words) => {
      show(
        learned([], {
          all: figures(24, 12),
          with_lessons: taught,
          without_lessons: untaught,
          comparable,
          more_than_chance: more,
        }),
      );
      expect(await screen.findByTestId("measured-says")).toHaveTextContent(words);
    },
  );

  it("counts what never ran, and shows the months", async () => {
    show(
      learned([], {
        all: figures(10, 5, 8),
        without_lessons: figures(10, 5, 8),
        months: [
          { month: "2026-11", ...figures(4, 1) },
          { month: "2026-12", ...figures(6, 4) },
        ],
      }),
    );
    expect(await screen.findByTestId("measured")).toHaveTextContent("2 never ran");
    expect(screen.getByRole("table")).toHaveTextContent("Nov 2026425 %");
  });
});
