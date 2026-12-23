// SPDX-License-Identifier: Apache-2.0
// The Policies page: a rule from a sentence, shown with what it really answers, kept, switched off and deleted.

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
  stream: vi.fn(),
}));
vi.mock("@/lib/api", async () => ({
  ...(await vi.importActual<typeof import("@/lib/api")>("@/lib/api")),
  api,
}));

import PoliciesPage from "@/app/(shell)/policies/page";
import { RoleNotice } from "@/components/layout/role-notice";
import { ApiProblemError } from "@/lib/api";
import { clearSession, setSession } from "@/lib/session";
import type { Rule, WrittenRule } from "@/features/policies/types";

const REGO =
  'default decision := "allow"\n\ndecision := "deny" if input.environment == "production"\n';
const WRITTEN: WrittenRule = {
  possible: true,
  cannot: "",
  name: "Quiet Fridays",
  says: "Nothing goes to production on a Friday.",
  rego: REGO,
  examples: [
    {
      says: "Friday noon, to production",
      operation: "iac.apply",
      environment: "production",
      now: "2026-12-25T12:00:00+05:30",
      files: [],
      role: "developer",
      expected: "deny",
      decision: "deny",
      reason: "Come back on Monday.",
    },
    {
      says: "Friday noon, to staging",
      operation: "iac.apply",
      environment: "staging",
      now: "2026-12-25T12:00:00+05:30",
      files: [],
      role: "developer",
      expected: "allow",
      decision: "allow",
      reason: "",
    },
  ],
};

const rule = (change: Partial<Rule> = {}): Rule => ({
  id: "r-1",
  project_id: null,
  name: "Two people",
  description: "Somebody else has to agree before production changes.",
  rego_rules: 'default decision := "require_second_person"\n',
  enabled: true,
  parameters: {},
  created_at: "2026-12-20T10:00:00Z",
  updated_at: "2026-12-20T10:00:00Z",
  ...change,
});

let rules: Rule[];

/** What the engineer sends, as the server streams it. */
function engineer(event: "complete" | "error", data: unknown) {
  api.stream.mockResolvedValue(
    new Response(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`, {
      headers: { "content-type": "text/event-stream" },
    }),
  );
}

const refusal = (type: string, detail: string, status = 422) =>
  new ApiProblemError({
    type: `https://errors.forgeops.dev/${type}`,
    title: type,
    status,
    detail,
  } as ConstructorParameters<typeof ApiProblemError>[0]);

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <PoliciesPage />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

beforeEach(() => {
  rules = [];
  for (const mock of Object.values(api)) mock.mockReset();
  api.get.mockImplementation(async (path: string) => {
    if (path.startsWith("/policies/changes")) {
      return [
        { operation: "deployment.apply_manifests", what: "something is built and started" },
        { operation: "changeset.apply", what: "files are written into the project" },
      ];
    }
    if (path.startsWith("/projects")) return { projects: [{ id: "p-1", name: "Shop" }] };
    return { policies: rules, next_cursor: null };
  });
});
afterEach(cleanup);

async function write(user: ReturnType<typeof userEvent.setup>, wish: string) {
  await user.type(screen.getByTestId("rule-wish"), wish);
  await user.click(screen.getByTestId("write-rule"));
}

describe("writing a rule", () => {
  it("goes from a sentence to a rule that is shown with its real answers, and is kept", async () => {
    engineer("complete", { rule: WRITTEN });
    const user = show();
    await user.click(await screen.findByTestId("new-rule"));
    expect(screen.queryByTestId("keep-rule")).toBeNull(); // there is nothing to keep yet
    await write(user, "never touch production on fridays");

    const answers = await screen.findByTestId("rule-examples");
    const [first, second] = within(answers).getAllByRole("listitem");
    expect(first).toHaveTextContent("Refused");
    expect(first).toHaveTextContent("Friday noon, to production “Come back on Monday.”");
    expect(second).toHaveTextContent("AllowedFriday noon, to staging");
    const [path, request] = api.stream.mock.calls[0];
    expect(path).toBe("/engineer/rule");
    expect(JSON.parse(request.body)).toMatchObject({
      wish: "never touch production on fridays",
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });

    await user.selectOptions(screen.getByTestId("rule-project"), "p-1");
    api.post.mockResolvedValue(rule());
    await user.click(screen.getByTestId("keep-rule"));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith("/policies?project_id=p-1", {
        name: "Quiet Fridays",
        description: "Nothing goes to production on a Friday.",
        rego_rules: REGO,
      }),
    );
    await waitFor(() => expect(screen.queryByTestId("rule-editor")).toBeNull());
  });

  it("says what no rule can do", async () => {
    const cannot = "A rule does not see whether the tests passed.";
    engineer("complete", { rule: { ...WRITTEN, possible: false, cannot, rego: "", examples: [] } });
    const user = show();
    await user.click(await screen.findByTestId("new-rule"));
    await write(user, "only when the tests passed");
    expect(await screen.findByTestId("rule-cannot")).toHaveTextContent(cannot);
    expect(screen.queryByTestId("keep-rule")).toBeNull();
  });

  it("asks a rule again after its text was changed, and shows what OPA has against it", async () => {
    engineer("complete", { rule: WRITTEN });
    const user = show();
    await user.click(await screen.findByTestId("new-rule"));
    await write(user, "never touch production on fridays");
    const text = await screen.findByTestId("rule-rego");
    await user.type(text, "x");
    expect(screen.getByText("The rule has changed since.")).toBeInTheDocument();

    api.post.mockRejectedValueOnce(refusal("policy-invalid", "Line 4: var x is unsafe"));
    await user.click(screen.getByTestId("try-again"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Line 4: var x is unsafe");

    api.post.mockResolvedValueOnce({
      answers: [
        { decision: null, reason: "" },
        { decision: "require_approval", reason: "ask Sam" },
      ],
    });
    await user.click(screen.getByTestId("try-again"));
    const answers = await screen.findByTestId("rule-examples");
    await waitFor(() => expect(answers).toHaveTextContent("No answer, so refused"));
    expect(answers).toHaveTextContent("Needs a yes");
    expect(answers).toHaveTextContent("It was meant to be: allowed.");
    expect(api.post).toHaveBeenLastCalledWith("/policies/try", {
      rego_rules: `${REGO}x`,
      examples: WRITTEN.examples.map(({ operation, environment, now, files, role }) => ({
        operation,
        environment,
        now,
        files,
        role,
      })),
    });
  });

  it("answers a situation the user asks about", async () => {
    engineer("complete", { rule: { ...WRITTEN, examples: [] } });
    const user = show();
    await user.click(await screen.findByTestId("new-rule"));
    await write(user, "only administrators change infra");
    await user.selectOptions(await screen.findByTestId("trial-what"), "changeset.apply");
    await user.type(screen.getByTestId("trial-file"), "infra/main.tf");
    api.post.mockResolvedValue({
      answers: [{ decision: "require_second_person", reason: "It is infrastructure." }],
    });
    await user.click(screen.getByTestId("trial-rule"));
    const answers = await screen.findByTestId("rule-examples");
    expect(answers).toHaveTextContent("Needs a second person");
    expect(answers).toHaveTextContent("files are written into the project (infra/main.tf)");
    expect(answers).toHaveTextContent("“It is infrastructure.”");
    expect(api.post.mock.calls[0][1].examples[0]).toMatchObject({
      operation: "changeset.apply",
      environment: null,
      files: [{ path: "infra/main.tf", action: "update" }],
    });
  });

  it("can be written in Rego by somebody who knows it", async () => {
    const user = show();
    await user.click(await screen.findByTestId("new-rule"));
    await user.type(screen.getByTestId("rule-rego"), 'default decision := "deny"');
    await user.type(await screen.findByTestId("rule-name"), "Freeze");
    api.post.mockRejectedValue(refusal("forbidden", "Forbidden", 403));
    await user.click(screen.getByTestId("keep-rule"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Forbidden");
    expect(screen.getByTestId("rule-editor")).toBeInTheDocument(); // nothing typed is lost
  });
});

describe("the rules there are", () => {
  it("says what each does and where it holds, and switches it off", async () => {
    rules = [
      rule(),
      rule({ id: "r-2", name: "Old", description: "", enabled: false, project_id: "p-1" }),
      rule({
        id: "r-3",
        name: "Values",
        rego_rules: "",
        parameters: { blocked_weekdays: ["Friday"] },
      }),
    ];
    const user = show();
    const first = await screen.findByTestId("rule-r-1");
    expect(first).toHaveTextContent("Somebody else has to agree before production changes.");
    expect(first).toHaveTextContent("In all projects");
    await waitFor(() =>
      expect(screen.getByTestId("rule-r-2")).toHaveTextContent("Only in Shop, switched off"),
    );
    expect(screen.getByTestId("rule-r-2")).toHaveTextContent("Nobody has said yet what it does.");
    expect(screen.getByTestId("rule-r-3")).toHaveTextContent('{"blocked_weekdays":["Friday"]}');

    api.patch.mockResolvedValue(rule({ enabled: false }));
    await user.click(within(first).getByRole("switch", { name: "Two people is in force" }));
    expect(api.patch).toHaveBeenCalledWith("/policies/r-1", { enabled: false });
  });

  it("changes one with what it is now, and keeps its name", async () => {
    rules = [rule()];
    engineer("complete", { rule: WRITTEN });
    const user = show();
    await user.click(await screen.findByTestId("edit-r-1"));
    expect(screen.getByTestId("rule-project")).toBeDisabled();
    await write(user, "not on weekends");
    await waitFor(() => expect(screen.getByTestId("rule-rego")).toHaveValue(REGO));
    expect(JSON.parse(api.stream.mock.calls[0][1].body).current).toBe(rule().rego_rules);
    expect(screen.getByTestId("rule-name")).toHaveValue("Two people");
    api.patch.mockResolvedValue(rule());
    await user.click(screen.getByTestId("keep-rule"));
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith("/policies/r-1", {
        name: "Two people",
        description: "Nothing goes to production on a Friday.",
        rego_rules: REGO,
      }),
    );
  });

  it("deletes one only after a second look", async () => {
    rules = [rule()];
    const user = show();
    await user.click(await screen.findByTestId("delete-r-1"));
    expect(api.delete).not.toHaveBeenCalled();
    expect(screen.getByText(/What it stops now is possible again/)).toBeInTheDocument();
    api.delete.mockResolvedValue(undefined);
    await user.click(screen.getByTestId("confirm-delete"));
    expect(api.delete).toHaveBeenCalledWith("/policies/r-1");
  });

  it("publishes ForgeOps' own rules for whoever changed them", async () => {
    const user = show();
    api.post.mockResolvedValue({ digest: "sha256:abc", status: "publishing" });
    await user.click(await screen.findByTestId("publish-bundle"));
    expect(await screen.findByTestId("publish-result")).toHaveTextContent("sha256:abc");
    expect(api.post).toHaveBeenCalledWith("/policies/publish");
  });
});

describe("somebody who does not write rules", () => {
  afterEach(() => clearSession());

  it("reads them, and is told who writes them", async () => {
    setSession("t", { subject: "s", sessionId: null, role: "developer" });
    rules = [rule()];
    show();
    const card = await screen.findByTestId("rule-r-1");
    expect(within(card).getByRole("switch")).toBeDisabled();
    expect(screen.getByText(/Writing rules requires the admin role/)).toBeInTheDocument();
    for (const id of ["new-rule", "edit-r-1", "delete-r-1"]) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
  });

  it("is told once, on every page, when they are here to look", () => {
    setSession("t", { subject: "s", sessionId: null, role: "viewer" });
    const { rerender } = render(<RoleNotice />);
    expect(screen.getByTestId("role-notice")).toHaveTextContent("you cannot change anything");
    setSession("t", { subject: "s", sessionId: null, role: "developer" });
    rerender(<RoleNotice />);
    expect(screen.queryByTestId("role-notice")).toBeNull();
  });
});
