// SPDX-License-Identifier: Apache-2.0
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { ask, canAsk, condense, useAsking, type Answer } from "@/features/answers/answers";
import { AnswerChart, piecesOf } from "@/features/answers/AnswerChart";

const MINUTE = 60_000;

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("how fast something answers", () => {
  it("takes the time of a real call and sends nothing about the user with it", async () => {
    const fetched = vi.fn().mockResolvedValue({});
    vi.stubGlobal("fetch", fetched);
    const answer = await ask("https://app.example.org");
    expect(answer.ms).toBeGreaterThan(0);
    expect(fetched).toHaveBeenCalledWith(
      "https://app.example.org",
      expect.objectContaining({ credentials: "omit", referrerPolicy: "no-referrer" }),
    );
  });

  it("says that nothing answered, instead of a time", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("refused")));
    expect((await ask("https://gone.example.org")).ms).toBeNull();
  });

  it("asks no address a browser may not or cannot ask", () => {
    expect(canAsk(null)).toBe(false);
    expect(canAsk("not an address")).toBe(false);
    expect(canAsk("ftp://files.example.org")).toBe(false);
    expect(canAsk("https://app.example.org")).toBe(true);
    expect(canAsk("http://localhost:8080")).toBe(true);
  });

  it("keeps one for each five minutes of the past, a day of it, and all of the present", () => {
    const now = Date.UTC(2026, 11, 31, 12);
    const old: Answer[] = [30, 90, 40].map((ms, i) => ({ at: now - 60 * MINUTE + i * 1000, ms }));
    const fresh: Answer[] = [
      { at: now - 1000, ms: 12 },
      { at: now, ms: 14 },
    ];
    const yesterday: Answer = { at: now - 25 * 60 * MINUTE, ms: 5 };
    expect(condense([yesterday, ...old, ...fresh], now).map((one) => one.ms)).toEqual([40, 12, 14]);
  });

  it("draws no line through a time in which nobody measured", () => {
    const at = (minute: number, ms: number | null) => ({ at: minute * MINUTE, ms });
    const same = (n: number) => n;
    expect(piecesOf([at(0, 10), at(5, 12), at(60, 11), at(65, 13)], same, same)).toHaveLength(2);
    expect(piecesOf([at(0, 10), at(5, null), at(10, 11)], same, same)).toHaveLength(2);
  });
});

describe("the chart of it", () => {
  beforeEach(() => localStorage.clear());

  function Page({ address }: { address: string }) {
    useAsking(address);
    return <AnswerChart address={address} name="production" />;
  }

  it("shows what was measured, and says so while nothing is known", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({}));
    render(<Page address="https://chart.example.org" />);
    expect(screen.getByTestId("answers-none")).toHaveTextContent("Asking production");
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(screen.getByTestId("answer-chart")).toBeInTheDocument();
    expect(screen.getByRole("img").getAttribute("aria-label")).toMatch(/now \d+ milliseconds/);
  });

  it("never shows a time when nothing answers", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("refused")));
    render(<Page address="https://down.example.org" />);
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(screen.getByTestId("answers-none")).toHaveTextContent("does not answer");
  });
});
