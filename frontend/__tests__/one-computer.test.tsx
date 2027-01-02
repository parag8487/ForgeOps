// SPDX-License-Identifier: Apache-2.0
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TakeOver } from "@/features/agent/TakeOver";
import { AgentConnectPanel } from "@/features/agent/AgentConnectPanel";
import { startsByItself } from "@/features/agent/StartWithComputer";
import { ApiProblemError } from "@/lib/api";

const get = vi.fn();
const post = vi.fn();
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: { get: (...a: unknown[]) => get(...a), post: (...a: unknown[]) => post(...a) },
}));

const COMPUTER = {
  device_id: "d-1",
  project_id: "p-1",
  project_name: "Shop",
  platform: "windows/amd64",
  busy: false,
};

function show(children: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
});

describe("a computer that is connected already", () => {
  it("is used for this project with one click", async () => {
    get.mockResolvedValueOnce({ computer: COMPUTER }).mockResolvedValue({ computer: null });
    post.mockResolvedValue({ computer: null });
    show(<TakeOver projectId="p-2" />);
    expect(await screen.findByTestId("take-over")).toHaveTextContent(
      "It works for Shop at the moment",
    );
    await userEvent.click(screen.getByRole("button", { name: "Use it for this project" }));
    expect(post).toHaveBeenCalledWith("/projects/p-2/computer", { device_id: "d-1" });
    expect(await screen.findByTestId("take-over-done")).toHaveTextContent("works for this project");
  });

  it("is left alone while it deploys", async () => {
    get.mockResolvedValue({ computer: { ...COMPUTER, busy: true } });
    show(<TakeOver projectId="p-2" />);
    expect(await screen.findByTestId("take-over")).toHaveTextContent("It is deploying Shop");
    expect(screen.getByTestId("take-over-button")).toBeDisabled();
  });

  it("says why it did not work", async () => {
    get.mockResolvedValue({ computer: COMPUTER });
    post.mockRejectedValue(
      new ApiProblemError({
        type: "t",
        title: "Refused",
        status: 502,
        detail: "this computer is set to stay with its project",
      }),
    );
    show(<TakeOver projectId="p-2" />);
    await userEvent.click(await screen.findByTestId("take-over-button"));
    expect(await screen.findByText(/set to stay with its project/)).toBeInTheDocument();
  });

  it("is not mentioned when there is none", async () => {
    get.mockResolvedValue({ computer: null });
    const { container } = show(<TakeOver projectId="p-2" />);
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

describe("starting with the computer", () => {
  it.each(["windows", "macos", "linux"] as const)(
    "is in the command for %s, and can be left out",
    async (platform) => {
      get.mockResolvedValue({ backend_ws_url: "ws://localhost:18000/x" });
      show(<AgentConnectPanel code="ABC234" platform={platform} />);
      const command = screen.getByTestId("connect-command");
      expect(command).toHaveTextContent("--start-with-computer");
      await userEvent.click(screen.getByRole("checkbox", { name: /Start it whenever I sign in/ }));
      expect(command).not.toHaveTextContent("--start-with-computer");
    },
  );

  it.each([
    [undefined, true],
    ["0.2.3", false],
    ["v0.3.0", true],
    ["0.3.1", true],
    ["1.0.0", true],
    ["dev", true],
  ])("knows whether an agent %s understands it: %s", (version, knows) => {
    expect(startsByItself(version)).toBe(knows);
  });
});
