// SPDX-License-Identifier: Apache-2.0
/**
 * A project that was deleted. The server answers 403 for it, the same as for one that belongs to somebody else, so an
 * administrator who deleted their own project was told on every page that they were not authorised.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeServer, Refusal } from "./support/fake-server";

let pathname = "/readiness";
let search = "";
/** The same object while the address stays the same, as in the browser. */
const params = new Map<string, URLSearchParams>();
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useSearchParams: () => {
    if (!params.has(search)) params.set(search, new URLSearchParams(search));
    return params.get(search);
  },
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

import DeployPage from "@/app/(shell)/deploy/page";
import PairingPage from "@/app/(shell)/pairing/page";
import ProjectsPage from "@/app/(shell)/projects/page";
import { ProjectGuard } from "@/components/layout/project-guard";
import { ProjectPicker } from "@/components/ui/project-picker";
import { EngineerPanel } from "@/features/engineer/EngineerPanel";
import { useCurrentProjectStore } from "@/lib/current-project";
import { clearSession, setSession } from "@/lib/session";

const GONE = "11111111-1111-1111-1111-111111111111";
const HERE = "22222222-2222-2222-2222-222222222222";
const ARCHIVED = "33333333-3333-3333-3333-333333333333";
const DENIED = new Refusal(403, "You do not have permission to perform this action.");

function project(id: string, name: string) {
  return {
    id,
    name,
    path: `/srv/${name}`,
    repo_url: null,
    settings: {},
    created_at: "2026-12-27T11:03:29Z",
    updated_at: "2026-12-27T11:03:29Z",
    archived_at: null as string | null,
    tags: [],
    favourite: false,
    indexed_file_count: 60,
  };
}

let server: FakeServer;
beforeEach(() => {
  pathname = "/readiness";
  search = "";
  localStorage.clear();
  setSession("a.b.c", { subject: "me", sessionId: null, role: "admin" });
  useCurrentProjectStore.setState({ projectId: "", gone: [] });
  Element.prototype.scrollIntoView = vi.fn();
  server = new FakeServer()
    .on("GET /projects/:p", (_: never, path: string) =>
      path.includes(HERE) ? project(HERE, "Portfolio") : DENIED,
    )
    .on("GET /projects", { projects: [project(HERE, "Portfolio")], next_cursor: null })
    .on("GET /projects/tags", [])
    .on("GET /agents/devices", { devices: [], next_cursor: null })
    .install();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  clearSession();
});

function show(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ProjectGuard>{page}</ProjectGuard>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}
const remembered = () => useCurrentProjectStore.getState().projectId;

describe("a project that was deleted", () => {
  it("is forgotten when it was the last one worked on, and the page goes on with one that exists", async () => {
    useCurrentProjectStore.setState({ projectId: GONE });
    show(<DeployPage />);
    await waitFor(() => expect(remembered()).toBe(HERE));
    expect(screen.getByRole("link", { name: /automatic/i })).toHaveAttribute(
      "href",
      `/projects/${HERE}/deploy?mode=automatic`,
    );
  });

  it("is not taken over from an old link", async () => {
    pathname = "/deploy";
    search = `project=${GONE}`;
    show(<DeployPage />);
    await waitFor(() => expect(remembered()).toBe(HERE));
    expect(screen.getByLabelText("Project")).toHaveValue(HERE);
  });

  it("gets no pairing code from an old link", async () => {
    pathname = "/pairing";
    search = `project=${GONE}`;
    server.on("POST /agents/pairing-codes", {
      code: "ABC",
      device_id: "d-1",
      expires_at: "2099-01-01T00:00:00Z",
    });
    const user = show(<PairingPage />);
    await waitFor(() => expect(remembered()).toBe(HERE));
    await user.click(await screen.findByTestId("mint-code"));
    await waitFor(() => expect(server.made("POST", "/agents/pairing-codes")).toHaveLength(1));
    expect(server.made("POST", "/agents/pairing-codes")[0].body).toEqual({ project_id: HERE });
  });

  it("is forgotten in the moment it is deleted", async () => {
    pathname = "/projects";
    useCurrentProjectStore.setState({ projectId: HERE });
    server.on("DELETE /projects/:p", {
      project_id: HERE,
      cascaded: {},
      audit_events_retained: 3,
    });
    const user = show(<ProjectsPage />);
    await user.click(await screen.findByTestId(`delete-${HERE}`));
    await user.type(screen.getByLabelText("Reason"), "not needed any more");
    await user.type(screen.getByLabelText("Type the project name to confirm"), "Portfolio");
    await user.click(screen.getByTestId("delete-confirm-button"));
    await waitFor(() => expect(remembered()).toBe(""));
  });

  it("says so on its own page, instead of a page full of refusals", async () => {
    pathname = `/projects/${GONE}/deploy`;
    show(<p>the page</p>);
    expect(await screen.findByText(/this project is not here any more/i)).toBeInTheDocument();
    expect(screen.queryByText("the page")).toBeNull();
    expect(screen.getByRole("link", { name: /your projects/i })).toHaveAttribute(
      "href",
      "/projects",
    );
  });

  it("is noticed when it disappears while a page is open", async () => {
    useCurrentProjectStore.setState({ projectId: HERE });
    show(<p>the page</p>);
    await waitFor(() => expect(server.made("GET", `/projects/${HERE}`)).toHaveLength(1));
    server.on("GET /projects/:p", DENIED).on("POST /projects/:p/scan", DENIED);
    const { api } = await import("@/lib/api");
    await act(async () => {
      await api.post(`/projects/${HERE}/scan`).catch(() => undefined);
    });
    await waitFor(() => expect(remembered()).toBe(""));
  });

  it("does not keep the engineer from looking along", async () => {
    pathname = `/projects/${GONE}`;
    server.on("POST /engineer/observe", { remark: null, why: "nothing_to_say" });
    show(null);
    await screen.findByText(/not here any more/i);
    vi.useFakeTimers();
    render(<EngineerPanel />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    const looks = server.made("POST", "/engineer/observe");
    expect(looks).toHaveLength(1);
    expect(looks[0].body).toMatchObject({ project_id: null });
  });
});

describe("a project that is still there", () => {
  it("stays chosen, also when the server cannot answer for a moment", async () => {
    useCurrentProjectStore.setState({ projectId: HERE });
    server.on("GET /projects/:p", new Refusal(503, "starting"));
    show(<p>the page</p>);
    await waitFor(() => expect(server.made("GET", `/projects/${HERE}`)).not.toHaveLength(0));
    await act(async () => void (await new Promise((done) => setTimeout(done, 50))));
    expect(remembered()).toBe(HERE);
    expect(screen.getByText("the page")).toBeInTheDocument();
  });

  it("is named by the picker when it is not in the list, as an archived one is not", async () => {
    server.on("GET /projects/:p", {
      ...project(ARCHIVED, "Old shop"),
      archived_at: "2026-12-01T00:00:00Z",
    });
    show(<ProjectPicker value={ARCHIVED} onChange={vi.fn()} />);
    expect(await screen.findByRole("option", { name: "Old shop (archived)" })).toBeInTheDocument();
    expect(screen.getByLabelText("Project")).toHaveValue(ARCHIVED);
  });
});
