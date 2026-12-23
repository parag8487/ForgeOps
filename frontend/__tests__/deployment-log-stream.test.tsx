// SPDX-License-Identifier: Apache-2.0
/**
 * What the agent says while it deploys, as it says it. A lost connection must not read as a finished deployment, and
 * the address must not carry the access token, because addresses end up in logs.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeploymentLogStream } from "@/features/deployments/DeploymentResult";
import { FakeServer, LiveFrames } from "./support/fake-server";

let connections: LiveFrames[];
let server: FakeServer;

function open(deliverable = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <DeploymentLogStream projectId="p1" deploymentId="d1" deliverable={deliverable} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  connections = [];
  server = new FakeServer()
    .on("GET /projects/:p/deployments/:d/logs", () => {
      const opened = new LiveFrames();
      connections = [...connections, opened];
      return opened;
    })
    .install();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the live output of a deployment", () => {
  it("is not opened for one that was never sent", () => {
    open(false);
    expect(connections).toHaveLength(0);
    expect(screen.getByTestId("deployment-log-undeliverable")).toHaveTextContent(
      "has not been sent",
    );
  });

  it("asks for this deployment's own output, with nothing secret in the address", async () => {
    open();
    await waitFor(() => expect(connections).toHaveLength(1));
    expect(server.calls[0].path).toBe("/projects/p1/deployments/d1/logs");
    expect(screen.getByTestId("deployment-log-empty")).toBeInTheDocument();
  });

  it("shows each line in the order it came, and a line sent twice only once", async () => {
    open();
    await waitFor(() => expect(connections).toHaveLength(1));
    act(() => {
      connections[0].say("log", { message: "building the image" });
      connections[0].say("log", { message: "starting it" });
      connections[0].say("log", { message: "starting it" });
    });
    await waitFor(() =>
      expect(screen.getByTestId("deployment-log-lines").textContent).toBe(
        "building the image\nstarting it",
      ),
    );
  });

  it("says when the deployment ended, and does not ask again", async () => {
    open();
    await waitFor(() => expect(connections).toHaveLength(1));
    vi.useFakeTimers();
    await act(async () => {
      connections[0].say("complete", { status: "applied" });
      connections[0].end();
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(screen.getByTestId("deployment-log-state")).toHaveTextContent("It has ended");
    expect(connections).toHaveLength(1);
  });

  it("says that the connection was lost, not that the deployment ended, and comes back", async () => {
    open();
    await waitFor(() => expect(connections).toHaveLength(1));
    vi.useFakeTimers();
    await act(async () => {
      connections[0].say("log", { message: "building the image" });
      connections[0].end();
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(screen.getByTestId("deployment-log-state")).toHaveTextContent("The deployment goes on");
    expect(screen.getByTestId("deployment-log-lines")).toHaveTextContent("building the image");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(connections.length).toBeGreaterThan(1);
    expect(screen.getByTestId("deployment-log-state")).toHaveTextContent("Live from the agent");
  });

  it("stops listening when the page is left", async () => {
    const view = open();
    await waitFor(() => expect(connections).toHaveLength(1));
    view.unmount();
    expect(server.calls[0].init.signal?.aborted).toBe(true);
  });
});
