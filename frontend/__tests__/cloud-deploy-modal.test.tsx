// SPDX-License-Identifier: Apache-2.0
/**
 * Sending a project as it is. It starts the same run as every automatic deployment, so what matters here is that the
 * run is asked for exactly what was chosen, that nothing can be sent where no account is connected, and that the
 * Vercel token an earlier version kept in the browser is gone.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeServer, Refusal } from "./support/fake-server";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

import { CloudDeployModal } from "@/features/integrations/CloudDeployModal";
import { repositoryOf, slugOf } from "@/features/integrations/Destinations";

let server: FakeServer;

beforeEach(() => {
  push.mockReset();
  server = new FakeServer()
    .on("GET /integrations/github", { connected: true, login: "octo" })
    .on("GET /integrations/vercel", { connected: true })
    .on("GET /integrations/github/repositories", {
      items: [
        {
          full_name: "octo/shop",
          owner: "octo",
          name: "shop",
          private: false,
          default_branch: "main",
          language: "TypeScript",
          pushed_at: "2026-10-01T00:00:00Z",
          clone_url: "https://github.com/octo/shop.git",
          html_url: "https://github.com/octo/shop",
          size_kb: 100,
          archived: false,
        },
      ],
      total: 1,
      page: 1,
      per_page: 10,
      truncated: false,
    })
    .on("GET /projects/:p/environments", {
      environments: [
        {
          id: "env-1",
          name: "staging",
          kind: "staging",
          requires_approval: false,
          k8s_context: null,
          position: 0,
        },
      ],
    })
    .on("POST /projects/:p/autonomous-deploy", { id: "run-1" })
    .on("POST /projects/:p/autonomous-deploy/:r/start", {})
    .install();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function open(repoUrl: string | null = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <CloudDeployModal
        projectId="p-1"
        projectName="My Shop"
        repoUrl={repoUrl}
        isOpen
        onClose={vi.fn()}
      />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

async function sent() {
  await waitFor(() => expect(push).toHaveBeenCalledWith("/projects/p-1/autonomous-deploy/run-1"));
  return server.made("POST", "/autonomous-deploy")[0].body;
}

describe("sending a project to GitHub", () => {
  it("proposes a new private repository for a project that lives nowhere yet", async () => {
    const user = open();
    const send = await screen.findByTestId("send-project");
    await waitFor(() => expect(send).toBeEnabled());
    await user.click(send);
    expect(await sent()).toMatchObject({
      strategy: "github_only",
      github_config: {
        repository_mode: "new",
        repository_name: "my-shop",
        repository_visibility: "private",
        publishing_mode: "direct_push",
        target_branch: "main",
      },
    });
  });

  it("proposes a pull request where the project already lives", async () => {
    const user = open("https://github.com/octo/shop.git");
    const send = await screen.findByTestId("send-project");
    await waitFor(() => expect(send).toBeEnabled());
    expect(send).toHaveTextContent("Open the pull request");
    await user.click(send);
    expect(await sent()).toMatchObject({
      github_config: {
        repository_mode: "existing",
        repository_name: "octo/shop",
        publishing_mode: "pull_request",
        target_branch: null,
      },
    });
  });

  it("sends nothing to a repository nobody chose, or to a branch that cannot exist", async () => {
    const user = open();
    await user.click(await screen.findByRole("radio", { name: /a repository i have/i }));
    expect(screen.getByTestId("send-project")).toBeDisabled();
    await user.click(await screen.findByText("octo/shop"));
    await waitFor(() => expect(screen.getByTestId("send-project")).toBeEnabled());
    await user.type(screen.getByLabelText("Branch"), "bad..name");
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByTestId("send-project")).toBeDisabled();
  });

  it("says where to connect an account when there is none", async () => {
    server.on("GET /integrations/github", { connected: false });
    open();
    expect(await screen.findByRole("link", { name: "Connect GitHub" })).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
    expect(screen.getByTestId("send-project")).toBeDisabled();
  });

  it("stays open with the server's reason when it refuses", async () => {
    server.on(
      "POST /projects/:p/autonomous-deploy",
      new Refusal(409, "A deployment is already running."),
    );
    const user = open();
    const send = await screen.findByTestId("send-project");
    await waitFor(() => expect(send).toBeEnabled());
    await user.click(send);
    expect(await screen.findByText("A deployment is already running.")).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
  });
});

describe("sending a project to Vercel", () => {
  it("deploys a preview unless production was chosen, with the environment's own values", async () => {
    const user = open();
    await user.click(screen.getByRole("radio", { name: "Vercel" }));
    await screen.findByTestId("deploy-environment");
    expect(screen.getByLabelText("Deploy as")).toHaveValue("preview");
    await user.selectOptions(screen.getByLabelText("Deploy as"), "production");
    await user.click(screen.getByTestId("send-project"));
    expect(await sent()).toEqual({
      strategy: "vercel_only",
      environment_id: "env-1",
      vercel_config: { project_name: "my-shop", production_deploy: true },
    });
  });

  it("removes the token an earlier version kept in this browser", async () => {
    localStorage.setItem("forgeops_vercel_token", "left-behind");
    open();
    await waitFor(() => expect(localStorage.getItem("forgeops_vercel_token")).toBeNull());
  });
});

describe("names", () => {
  it.each([
    ["https://github.com/octo/shop.git", "octo/shop"],
    ["git@github.com:octo/shop.git", "octo/shop"],
    ["https://github.com/octo/shop/", "octo/shop"],
    ["https://gitlab.com/octo/shop", ""],
    [null, ""],
  ])("reads the repository from %s", (url, repository) => {
    expect(repositoryOf(url)).toBe(repository);
  });

  it("makes a name every host accepts", () => {
    expect(slugOf("  Ünser Laden! ")).toBe("nser-laden");
    expect(slugOf("!!!")).toBe("project");
  });
});
