// SPDX-License-Identifier: Apache-2.0
/** What the engineer found out about a failure belongs to that failure, not to the browser tab it was asked in. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { EngineerFix } from "@/features/engineer/EngineerFix";
import { FakeServer, Frames } from "./support/fake-server";

const found = (cause: string, deployment: string) => ({
  what_happened: "The image could not be built.",
  cause,
  log_quote: "no lockfile",
  evidence: [],
  sure: "certain",
  changes: [{ path: "Dockerfile", why: "Copy package-lock.json" }],
  user_must: [],
  phase: "image build",
  source: { deployment_id: deployment },
  at: "2026-12-22T10:00:00Z",
});
const plan = (...history: ReturnType<typeof found>[]) => ({ id: "plan-1", history });

let server: FakeServer;
beforeEach(() => {
  server = new FakeServer().on("GET /projects/:p/plans", {
    plans: [plan(found("An older one.", "d-0"), found("The lockfile is not copied.", "d-1"))],
  });
  server.install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(deployment: string) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <EngineerFix projectId="p-1" source={{ deployment_id: deployment }} onRetry={vi.fn()} />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

it("shows what was found before without asking the model again", async () => {
  const user = open("d-1");
  expect(await screen.findByText(/The lockfile is not copied/)).toBeInTheDocument();
  expect(screen.getByTestId("correct-files")).toBeInTheDocument();
  expect(server.made("POST", "/fix")).toHaveLength(0);

  server.on(
    "POST /projects/:p/fix",
    () => new Frames([["complete", { state: "done", plan: plan(found("Node is 14.", "d-1")) }]]),
  );
  await user.click(screen.getByRole("button", { name: "Look again" }));
  expect(await screen.findByText(/Node is 14/)).toBeInTheDocument();
});

it("does not pass another failure's cause off as this one's", async () => {
  open("d-2");
  expect(await screen.findByTestId("diagnose")).toBeInTheDocument();
  expect(screen.queryByText(/lockfile/)).toBeNull();
});
