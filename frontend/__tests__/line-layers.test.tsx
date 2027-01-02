// SPDX-License-Identifier: Apache-2.0
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render } from "@testing-library/react";
import { DeployLine, type LineNodeState } from "@/components/forge/DeployLine";

const steps = [{ id: "read", name: "Read" }];
const places = ["docker", "vercel", "pages"].map((id) => ({ id, name: id }));
const after = [{ id: "verify", name: "Verify" }];
const done: LineNodeState = { st: "done", p: 1 };

function line(states: Record<string, LineNodeState>) {
  return <DeployLine steps={steps} places={places} after={after} states={states} />;
}

afterEach(cleanup);

describe("the line while something runs", () => {
  it("draws every grey way under everything that is finished or glows", () => {
    const { container } = render(
      line({ read: done, docker: done, vercel: { st: "run", p: 0 }, pages: { st: "wait", p: 0 } }),
    );
    const paths = [...container.querySelectorAll(".fg-line path")];
    const last = (selector: string) => paths.findLastIndex((one) => one.matches(selector));
    const first = (selector: string) => paths.findIndex((one) => one.matches(selector));
    expect(last(".ln-base")).toBeLessThan(first(".ln-heat.on"));
    expect(last(".ln-heat")).toBeLessThan(first(".ln-way.on"));
    expect(container.querySelectorAll(".ln-way.on")).toHaveLength(1);
  });

  it("keeps each path when a step ends, so that it glides and does not jump", () => {
    const { container, rerender } = render(line({ read: done, docker: { st: "run", p: 0.6 } }));
    const before = [...container.querySelectorAll(".fg-line path")];
    const ways = before.map((one) => one.getAttribute("d"));
    rerender(line({ read: done, docker: done, vercel: { st: "run", p: 0, sub: "1m 10s" } }));
    const now = [...container.querySelectorAll(".fg-line path")];
    expect(now).toEqual(before);
    now.forEach((one, i) => expect(one).toBe(before[i]));
    // And nothing moves aside because a time under a place got longer.
    expect(now.map((one) => one.getAttribute("d"))).toEqual(ways);
    // A style can glide between two figures, and not between a figure and "none".
    for (const heat of container.querySelectorAll(".ln-heat"))
      expect(heat.getAttribute("stroke-dasharray")).toMatch(/^[\d.]+ 2$/);
  });

  it("goes on from a place only once something has arrived there", () => {
    const { container } = render(line({ docker: done, vercel: { st: "bad", p: 0 } }));
    expect(container.querySelectorAll(".ln-heat.onward.on")).toHaveLength(1);
  });
});
