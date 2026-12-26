// SPDX-License-Identifier: Apache-2.0

/** Seen in GitHub's browser walk: a page loaded again in the middle of renewing its session signed the user out. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/env", () => ({
  env: {
    NEXT_PUBLIC_API_BASE_URL: "http://localhost:8000/api/v1",
    NEXT_PUBLIC_APP_NAME: "ForgeOps",
  },
}));

import { clearSession } from "@/lib/session";

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
}

describe("a page that is loaded again while it renews its session", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    clearSession();
    sessionStorage.clear();
    vi.resetModules();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.fetch = originalFetch;
    clearSession();
    sessionStorage.clear();
  });

  /** The page before: it asked, and was gone before the answer came. */
  async function cutOff(): Promise<void> {
    globalThis.fetch = vi.fn().mockReturnValue(new Promise(() => {}));
    void (await import("@/lib/api/client")).refreshAccessToken();
    await vi.advanceTimersByTimeAsync(100);
    vi.resetModules();
  }

  it("asks in a way that outlives the page, so the new cookie arrives", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json({ access_token: "minted-value" }));
    globalThis.fetch = fetchMock;
    await (await import("@/lib/api/client")).refreshAccessToken();
    expect((fetchMock.mock.calls[0]?.[1] as RequestInit).keepalive).toBe(true);
  });

  it("waits for the cookie of the request that was cut off, and stays signed in", async () => {
    await cutOff();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValue(json({ access_token: "minted-value" }));
    globalThis.fetch = fetchMock;
    const renewed = (await import("@/lib/api/client")).refreshAccessToken();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await renewed).toBe("minted-value");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("still knows it when the page before it tidied up at the last moment", async () => {
    // Seen on GitHub: nothing that was written or removed in the moment of the reload could be relied on.
    globalThis.fetch = vi.fn().mockResolvedValue(json({ access_token: "first" }));
    await (await import("@/lib/api/client")).refreshAccessToken();
    vi.resetModules();
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    await (await import("@/lib/api/client")).refreshAccessToken();
    vi.resetModules();
    globalThis.fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValue(json({ access_token: "second" }));
    const renewed = (await import("@/lib/api/client")).refreshAccessToken();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await renewed).toBe("second");
  });

  it("does not wait in a page that has renewed its session before", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(json({ access_token: "first" }));
    const { refreshAccessToken } = await import("@/lib/api/client");
    await refreshAccessToken();
    const refused = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
    globalThis.fetch = refused;
    expect(await refreshAccessToken()).toBeNull();
    expect(refused).toHaveBeenCalledTimes(1);
  });

  it("does not wait after signing out", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(json({ access_token: "first" }));
    await (await import("@/lib/api/client")).refreshAccessToken();
    (await import("@/lib/session")).forgetSession();
    vi.resetModules();
    const refused = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
    globalThis.fetch = refused;
    expect(await (await import("@/lib/api/client")).refreshAccessToken()).toBeNull();
    expect(refused).toHaveBeenCalledTimes(1);
  });

  it("stops asking when no cookie comes, and does not start over at the next page", async () => {
    await cutOff();
    const fetchMock = vi.fn().mockImplementation(async () => new Response(null, { status: 401 }));
    globalThis.fetch = fetchMock;
    const { refreshAccessToken } = await import("@/lib/api/client");
    const renewed = refreshAccessToken();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await renewed).toBeNull();
    const asked = fetchMock.mock.calls.length;
    expect(asked).toBeLessThanOrEqual(6);
    expect(await refreshAccessToken()).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(asked + 1);
  });

  it("does not make a visitor who is not signed in wait", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
    globalThis.fetch = fetchMock;
    expect(await (await import("@/lib/api/client")).refreshAccessToken()).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
