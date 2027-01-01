// SPDX-License-Identifier: Apache-2.0
/**
 * The engineer's hand on the questions of a plan. It only drew its clicks once: what was ticked already was "pressed" again
 * without effect, and what it chose got no tick until the next step.
 */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QuestionsStep } from "@/features/engineer/QuestionsStep";
import { find, menuOf, point, putAway } from "@/features/engineer/job/hand";
import { NAV_AREAS, ALL_NAV_ROUTES } from "@/components/layout/nav-routes";
import type { Plan, Question } from "@/features/engineer/types";

const option = (id: string) => ({ id, label: id, detail: "" });
const question = (id: string, kind: "one" | "many", options: string[], more = {}): Question =>
  ({
    id,
    topic: id,
    kind,
    ask: `What about ${id}?`,
    why: "",
    options: options.map(option),
    recommended: [options[0]],
    because: "",
    evidence: [],
    only_if: null,
    ...more,
  }) as unknown as Question;

const plan = {
  questions: [
    // What the user said is ticked when the page opens: here, and one place that the plan then left out.
    question("target", "many", ["computer", "vercel", "cloudflare"], {
      recommended: ["computer", "cloudflare"],
      because: "That is what you said.",
    }),
    question("scaling", "one", ["fixed", "automatic"]),
  ],
  answers: {},
  settled: [],
  understanding: null,
} as unknown as Plan;

const ticked = () =>
  [...document.querySelectorAll<HTMLInputElement>("input:checked")].map(
    (one) => one.closest("label")?.dataset.testid,
  );

beforeEach(() => {
  // No animation, so that the test does not wait for one.
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  Element.prototype.scrollIntoView = vi.fn();
  // Nothing is laid out here, and the hand waits for what cannot be seen.
  vi.spyOn(Element.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  render(
    <QuestionsStep
      plan={plan}
      open
      saving={false}
      problem={null}
      onAnswer={vi.fn()}
      onReopen={vi.fn()}
    />,
  );
});
afterEach(() => {
  putAway();
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the hand on the questions", () => {
  it("ticks what it chooses, leaves what is ticked, and unticks what does not belong", async () => {
    expect(ticked()).toEqual(["option-target-computer", "option-target-cloudflare"]);
    const kept = screen.getByTestId("option-target-computer");
    const pressed = vi.fn();
    kept.addEventListener("click", pressed);
    const answers = ["target-computer", "target-vercel", "scaling-automatic"];
    await point(
      answers.map((one) => ({ at: `pick:option-${one}`, text: "" })),
      () => false,
    );
    expect(ticked()).toEqual([
      "option-target-computer",
      "option-target-vercel",
      "option-scaling-automatic",
    ]);
    expect(pressed).not.toHaveBeenCalled();
  });

  it("touches nothing while it only watches, or once it is stopped", async () => {
    const vercel = [{ at: "pick:option-target-vercel", text: "" }];
    await point(vercel, () => false, true);
    await point(vercel, () => true);
    expect(ticked()).toEqual(["option-target-computer", "option-target-cloudflare"]);
  });
});

describe("the way of the hand to a page", () => {
  it("is an entry that the menu really has, for every page", () => {
    const entries = NAV_AREAS.map((area) => area.href);
    for (const route of ALL_NAV_ROUTES) expect(entries).toContain(menuOf(route.href));
    expect(menuOf("/vault?project=p-1")).toBe("/projects");
    expect(menuOf("/policies")).toBe("/settings");
    expect(menuOf("/projects/p-1?part=environments")).toBe("/projects");
    expect(menuOf("/projects/p-1/deploy")).toBe("/deploy");
    expect(menuOf("/projects/p-1/autonomous-deploy/r-1")).toBe("/deployments");
  });

  it("opens what is folded away, and leaves alone what is open", async () => {
    const button = document.createElement("button");
    button.textContent = "Add a project";
    button.setAttribute("aria-expanded", "false");
    button.onclick = () => button.setAttribute("aria-expanded", "true");
    document.body.append(button);
    await point([{ at: "open:Add a project", text: "" }], () => false);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(find("open:Add a project")).toBeNull();
    button.remove();
  });
});
