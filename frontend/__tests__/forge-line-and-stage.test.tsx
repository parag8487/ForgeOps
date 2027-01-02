// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it, vi } from "vitest";
import { createRef } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  DeployLine,
  MiniRoute,
  type ForgeLight,
  type LineNodeDef,
} from "@/components/forge/DeployLine";
import { StageFooter } from "@/components/forge/StageFooter";
import { ForgeSurface, type ForgeSurfaceHandle } from "@/components/forge/ForgeSurface";
import { DiffView } from "@/components/forge/DiffView";
import { RunSignal, useRunSignalStore } from "@/components/forge/RunSignal";

const STEPS: LineNodeDef[] = [
  { id: "read", name: "Read" },
  { id: "build", name: "Build" },
];
const PLACES: LineNodeDef[] = [
  { id: "vercel", name: "Vercel" },
  { id: "docker", name: "Docker" },
];
import { PLACE_NODES } from "@/components/forge/sentence";
import { computeGeometry } from "@/components/forge/deploy-line-geometry";

describe("DeployLine", () => {
  it("renders steps, split places, repair loop, and handles keyboard picking", async () => {
    const onPick = vi.fn();
    const lightsRef = createRef<() => ForgeLight[]>() as React.MutableRefObject<() => ForgeLight[]>;
    lightsRef.current = () => [];

    const { rerender } = render(
      <DeployLine
        steps={STEPS}
        places={PLACES}
        states={{
          read: { st: "done", p: 1, sub: "2s" },
          build: { st: "run", p: 0.5, sub: "50%" },
          vercel: { st: "ask", p: 0 },
          docker: { st: "bad", p: 0, sub: "failed" },
        }}
        loop={{ fromId: "build", toId: "read", p: 0.5, text: "Repairing it" }}
        selectedId="build"
        onPick={onPick}
        onLightsRef={lightsRef}
      />,
    );

    expect(screen.getByRole("group", { name: /steps and places/i })).toBeInTheDocument();
    expect(screen.getByText("Repairing it")).toBeInTheDocument();

    const buildNode = screen.getByRole("button", { name: "Build: working" });
    await userEvent.click(buildNode);
    expect(onPick).toHaveBeenCalledWith("build");

    fireEvent.keyDown(buildNode, { key: "Enter" });
    fireEvent.keyDown(buildNode, { key: " " });
    expect(onPick).toHaveBeenCalledTimes(3);

    // Calling lights() returns light positions cleanly even in jsdom without SVG path geometry.
    expect(() => lightsRef.current()).not.toThrow();

    // Transitioning build from run -> done activates the cooling path cleanly.
    rerender(
      <DeployLine
        steps={STEPS}
        places={PLACES}
        states={{
          read: { st: "done", p: 1 },
          build: { st: "done", p: 1 },
          vercel: { st: "done", p: 1 },
          docker: { st: "off", p: 0, sub: "add" },
        }}
        interactiveIds={["docker"]}
        onPick={onPick}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Docker: not included, press to add" }),
    ).toBeInTheDocument();
  });

  it("renders compact mode and MiniRoute with failed branch", () => {
    const { container } = render(
      <>
        <DeployLine
          steps={STEPS}
          places={PLACES}
          states={{ read: { st: "done", p: 1 }, build: { st: "wait", p: 0 } }}
          compact
        />
        <MiniRoute places={["vercel", "docker"]} failedIds={["docker"]} />
      </>,
    );
    expect(container.querySelector(".fg-route circle.off")).toBeInTheDocument();
  });
});

describe("StageFooter", () => {
  const dashes = [
    { id: "a", label: "Read", status: "done" as const },
    { id: "b", label: "Build", status: "run" as const },
    { id: "c", label: "Deliver", status: "wait" as const },
  ];

  it("shows real done / total percentage and wires dashes, arrows, and approve", async () => {
    const onSelect = vi.fn();
    const onStep = vi.fn();
    const onApprove = vi.fn();

    render(
      <StageFooter
        dashes={dashes}
        selectedId="b"
        onSelect={onSelect}
        onStep={onStep}
        canApprove
        onApprove={onApprove}
      />,
    );

    expect(screen.getByTestId("stage-progress-count")).toHaveTextContent("1 / 3 · 33%");
    await userEvent.click(screen.getByRole("button", { name: "Go to Read" }));
    expect(onSelect).toHaveBeenCalledWith("a");

    await userEvent.click(screen.getByRole("button", { name: "One step back" }));
    expect(onStep).toHaveBeenCalledWith(-1);

    await userEvent.click(screen.getByRole("button", { name: /→\s*step/i }));
    expect(onStep).toHaveBeenCalledWith(1);

    await userEvent.click(screen.getByRole("button", { name: /approve/i }));
    expect(onApprove).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: /pause/i })).not.toBeInTheDocument();
  });

  it("disables approve when no approval is waiting and handles empty list", () => {
    render(
      <StageFooter
        dashes={[]}
        selectedId={null}
        onSelect={vi.fn()}
        onStep={vi.fn()}
        canApprove={false}
      />,
    );
    expect(screen.getByTestId("stage-progress-count")).toHaveTextContent("0 / 0 · 0%");
    expect(screen.getByRole("button", { name: /approve/i })).toBeDisabled();
  });
});

describe("ForgeSurface", () => {
  it("mounts canvases without WebGL, wakes on pointer move, and cleans up", () => {
    const ref = createRef<ForgeSurfaceHandle>();
    const { container, unmount } = render(
      <div className="stage">
        <ForgeSurface ref={ref} active />
      </div>,
    );
    expect(container.querySelectorAll("canvas.surface")).toHaveLength(2);
    const stage = container.querySelector(".stage") as HTMLElement;
    fireEvent.pointerMove(stage, { clientX: 50, clientY: 20 });
    fireEvent.pointerLeave(stage);
    ref.current?.finish();
    ref.current?.burst(10, 10, 4, false);
    ref.current?.wake();
    expect(() => unmount()).not.toThrow();
  });
});

describe("DiffView", () => {
  it("switches between file tabs and marks added and removed lines", async () => {
    render(
      <DiffView
        files={[
          { name: "Dockerfile", lines: [" FROM node:22", "+USER node", "-USER root"] },
          { name: "compose.yaml", lines: ["+services:"] },
        ]}
      />,
    );
    expect(screen.getByText("+USER node")).toHaveClass("p");
    expect(screen.getByText("-USER root")).toHaveClass("m");
    await userEvent.click(screen.getByRole("tab", { name: "compose.yaml" }));
    expect(screen.getByText("+services:")).toBeInTheDocument();
  });

  it("renders null for empty list and header for single file", () => {
    const { container, rerender } = render(<DiffView files={[]} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<DiffView files={[{ name: "one.txt", lines: ["hello"] }]} />);
    expect(screen.getByText("one.txt")).toBeInTheDocument();
  });
});

describe("RunSignal", () => {
  it("syncs mood and progress onto documentElement and clears on idle", () => {
    render(<RunSignal />);
    act(() => {
      useRunSignalStore.getState().set("hot", 64);
    });
    expect(document.documentElement.dataset.run).toBe("hot");
    expect(document.documentElement.style.getPropertyValue("--run")).toBe("0.64");
    act(() => {
      useRunSignalStore.getState().clear();
    });
    expect(document.documentElement.dataset.run).toBeUndefined();
  });
});

describe("the way of the line", () => {
  const names = ["This computer, with Docker", "Vercel", "Cloudflare Pages", "GitHub", "AWS"];
  const letters = names[0].length;

  it.each([700, 1100, 1280])("keeps every name inside a card of %i pixels", (width) => {
    for (const compact of [true, false]) {
      const g = computeGeometry(width, 4, 5, { compact, letters });
      // A letter of this size is a little under seven pixels wide.
      expect(g.pl[0][0] + 20 + letters * 6.9).toBeLessThanOrEqual(width);
      expect(g.pts.at(-1)![0]).toBeLessThan(g.split[0]);
      expect(g.split[0]).toBeLessThan(g.pl[0][0]);
      // As much room under the last place as over the first, and the lines far enough apart to read.
      expect(g.H - g.pl[4][1]).toBeGreaterThanOrEqual(40);
      expect(g.pl[1][1] - g.pl[0][1]).toBeGreaterThanOrEqual(40);
    }
  });

  it("keeps the way to the places as long as it was, for the names that places have", () => {
    const g = computeGeometry(1280, 4, 4, { letters: "Cloudflare Pages".length });
    expect(g.pts[3][0]).toBeCloseTo(1280 * 0.585);
    expect(g.split[0]).toBeCloseTo(1280 * 0.64);
    expect(g.pl[0][0]).toBe(1280 - 178);
  });

  it("leaves every place its own room to be pressed on the page Deploy", () => {
    const places = PLACE_NODES.length;
    const g = computeGeometry(1280, 5, places, { height: (places - 1) * 52 + 84, letters: 16 });
    for (let i = 1; i < places; i += 1)
      expect(g.pl[i][1] - g.pl[i - 1][1]).toBeGreaterThanOrEqual(44);
  });

  it("ends at the last place on a narrow screen", () => {
    const g = computeGeometry(340, 3, 4, { compact: true, letters });
    expect(g.pl[3][1]).toBeGreaterThan(g.pts[2][1]);
    expect(g.H - g.pl[3][1]).toBeGreaterThanOrEqual(30);
  });
});
