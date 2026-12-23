// SPDX-License-Identifier: Apache-2.0
/** The Gemini section tests whichever model of the server's own list is chosen. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ModelTiersPage from "@/app/(shell)/models/page";

const { mockGet, mockPost } = vi.hoisted(() => ({ mockGet: vi.fn(), mockPost: vi.fn() }));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, get: mockGet, post: mockPost } };
});

const model = (id: string | null, provider: string) => ({
  endpoint_id: id,
  model: id ?? "gemini-3.8-flash or gemini-3.6-flash",
  provider,
  available: true,
  reason: null,
});

beforeEach(() => {
  mockGet.mockReset();
  mockPost.mockReset();
  mockGet.mockImplementation((path: string) =>
    Promise.resolve(
      path === "/ai/tiers"
        ? { tiers: [] }
        : path === "/generation/models"
          ? [
              model(null, "google"),
              model("gemini-3.8-flash", "google"),
              model("gemini-2.5-flash", "google"),
              model("claude-sonnet-5", "anthropic"),
            ]
          : [
              {
                key_ref: "google",
                length: 39,
                hint: "abcd",
                last_tested_at: null,
                last_test_ok: null,
                last_test_detail: "",
              },
            ],
    ),
  );
  mockPost.mockResolvedValue({
    endpoint_id: "x",
    ok: true,
    detail: "connected",
    model_reported: null,
    latency_ms: 5,
    category: "connected",
  });
});

function renderPage() {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <ModelTiersPage />
    </QueryClientProvider>,
  );
}

describe("the Gemini section", () => {
  it("offers the Gemini models the server has, and tests the first", async () => {
    renderPage();
    const select = await screen.findByTestId("gemini-test-model");
    await waitFor(() => expect(select).toHaveValue("gemini-3.8-flash"));
    expect([...select.querySelectorAll("option")].map((option) => option.textContent)).toEqual([
      "gemini-3.8-flash",
      "gemini-2.5-flash",
    ]);
    await userEvent.click(await screen.findByTestId("cred-test-google"));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/ai/endpoints/gemini-3.8-flash/test"),
    );
    expect(await screen.findByTestId("cred-test-category-google")).toHaveTextContent(
      /Connected successfully/,
    );
  });

  it("says what Google may do with the project's text, before a key is entered", async () => {
    renderPage();
    const said = await screen.findByTestId("gemini-privacy");
    expect(said).toHaveTextContent(/with a free key, google may use it to improve its products/i);
    expect(said).toHaveTextContent(/billing turned on/i);
  });

  it("tests the model the operator picks, and drops the previous model's result", async () => {
    renderPage();
    await screen.findByRole("option", { name: "gemini-2.5-flash" });
    await userEvent.click(await screen.findByTestId("cred-test-google"));
    await screen.findByTestId("cred-test-category-google");
    await userEvent.selectOptions(screen.getByTestId("gemini-test-model"), "gemini-2.5-flash");
    expect(screen.queryByTestId("cred-test-category-google")).toBeNull();
    await userEvent.click(screen.getByTestId("cred-test-google"));
    await waitFor(() =>
      expect(mockPost).toHaveBeenLastCalledWith("/ai/endpoints/gemini-2.5-flash/test"),
    );
  });
});
