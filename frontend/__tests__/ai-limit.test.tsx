// SPDX-License-Identifier: Apache-2.0
/** The limit of an AI key is said on the page. Before, the engineer only seemed to be slow. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FakeServer } from "./support/fake-server";

let pathname = "/deploy";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

import { AiLimitNotice } from "@/features/models/AiLimitNotice";

function show(answer: object, at = "/deploy") {
  pathname = at;
  const server = new FakeServer().on("GET /ai/limits", answer).install();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <AiLimitNotice />
    </QueryClientProvider>,
  );
  return server;
}
const spent = (model: string, back_at: string | null = null) => ({ model, requests: 20, back_at });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the limit of the AI key", () => {
  it("is said with the models, the number and what goes on without them", async () => {
    const soon = new Date(Date.now() + 60_000).toISOString();
    show({ reached: [spent("gemini-3.8-flash", soon)], models: 4, nothing_left: false });
    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent("reached for 1 of 4 models");
    expect(notice).toHaveTextContent(
      "gemini-3.8-flash (20 requests a day for each with a free key)",
    );
    expect(notice).toHaveTextContent(/Back at about \d/);
    expect(screen.getByRole("link", { name: "Use another key" })).toHaveAttribute(
      "href",
      "/models",
    );
  });

  it("is an alarm on every page when no model is left", async () => {
    const reached = [spent("a"), spent("b")];
    show({ reached, models: 2, nothing_left: true }, "/monitoring");
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot think any further for now");
  });

  it("is not in the way where nobody waits for a model, or when there is none", async () => {
    const some = show(
      { reached: [spent("a")], models: 4, nothing_left: false },
      "/settings/profile",
    );
    await waitFor(() => expect(some.made("GET", "/ai/limits")).toHaveLength(1));
    expect(screen.queryByTestId("ai-limit")).toBeNull();
    cleanup();
    const none = show({ reached: [], models: 4, nothing_left: false });
    await waitFor(() => expect(none.made("GET", "/ai/limits")).toHaveLength(1));
    expect(screen.queryByTestId("ai-limit")).toBeNull();
  });
});
