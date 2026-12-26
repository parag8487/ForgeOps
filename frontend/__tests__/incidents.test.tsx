// SPDX-License-Identifier: Apache-2.0
/**
 * The incident pages. Phase 2 §2.11.
 *
 * The assertions that matter are the negative ones: without a cause there is no "Problem" with an empty line behind it,
 * which a person reads as "looked into, and nothing was found".
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  IncidentDetail,
  IncidentList,
  type AnalysisRow,
  type AnalysisState,
  type EvidenceRow,
  type IncidentListRow,
} from "@/features/incidents/IncidentPanels";

const get = vi.fn();
const healing = vi.fn();
const post = vi.fn();

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

vi.mock("@/lib/api/client", () => ({
  api: {
    get: (...args: unknown[]) =>
      String(args[0]).endsWith("/healing") ? healing(...args) : get(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));

function mount(element: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
}

function incident(overrides: Partial<IncidentListRow> = {}): IncidentListRow {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    source: "container_exit",
    severity: "critical",
    title: "container api exited 137",
    occurrences: 1,
    detected_at: "2026-09-23T00:00:00Z",
    last_seen_at: "2026-09-23T00:00:00Z",
    resolved_at: null,
    origin_kind: "container",
    origin_id: "api",
    analysis_state: "not_analysed",
    evidence_reachable: null,
    evidence_consulted: null,
    ...overrides,
  };
}

function analysis(overrides: Partial<AnalysisRow> = {}): AnalysisRow {
  return {
    id: "aaaa1111-1111-4111-8111-111111111111",
    state: "analysed",
    problem: "The container exceeded its memory limit.",
    location: "deploy/api.yaml, resources.limits.memory",
    fix: "Raise the limit to 512Mi.",
    evidence_reachable: 3,
    evidence_consulted: 3,
    model: "gemini-3.8-flash",
    served_from: "provider",
    created_at: "2026-09-23T00:01:00Z",
    ...overrides,
  };
}

function evidence(reachable: boolean, kind = "metrics"): EvidenceRow {
  return {
    kind,
    reachable,
    summary: reachable ? `${kind} answered.` : `${kind} could not be read.`,
    detail: {},
    collected_at: "2026-09-23T00:00:30Z",
  };
}

function detailResponse(
  overrides: {
    analyses?: AnalysisRow[];
    evidence?: EvidenceRow[];
    caveat?: string;
  } = {},
) {
  return {
    incident: { ...incident(), detail: {}, fingerprint: "abc" },
    evidence: overrides.evidence ?? [evidence(true), evidence(true, "logs")],
    analyses: overrides.analyses ?? [],
    evidence_caveat: overrides.caveat ?? "Every evidence source consulted was readable.",
  };
}

const HEALING = {
  actions: [] as unknown[],
  attempts_used: 0,
  attempts_remaining: 3,
  disqualified_remedies: [],
  explanation: "No healing action has been attempted for this incident.",
};

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  healing.mockReset();
  healing.mockResolvedValue(HEALING);
});

describe("the incident list", () => {
  it("says an empty list means nothing was ingested, not that nothing failed", async () => {
    get.mockResolvedValue({
      incidents: [],
      explanation:
        "No incidents have been recorded for this project. That means nothing has been INGESTED -- which is not the same as nothing having failed, if the sources that feed ingestion are not running.",
    });
    mount(<IncidentList projectId="p1" />);
    const empty = await screen.findByTestId("incident-list-empty");
    expect(empty.textContent).toContain("not the same as nothing having failed");
    // And no table, which would read as a measured zero.
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("distinguishes a failed request from an empty list", async () => {
    get.mockRejectedValue(new Error("network"));
    mount(<IncidentList projectId="p1" />);
    const error = await screen.findByTestId("incident-list-error");
    expect(error.textContent).toContain("not known whether anything has failed");
    expect(error.textContent).toContain("empty list is not being shown");
  });

  it("states occurrences with a unit rather than as a bare number", async () => {
    get.mockResolvedValue({
      incidents: [incident({ occurrences: 47 }), incident({ id: "b", occurrences: 1 })],
      explanation: "2 incident(s) recorded for this project.",
    });
    mount(<IncidentList projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("incident-occurrences-b")).toBeInTheDocument());
    expect(screen.getByTestId("incident-occurrences-b").textContent).toBe("once");
    expect(
      screen.getByTestId("incident-occurrences-11111111-1111-4111-8111-111111111111").textContent,
    ).toBe("47 times");
  });

  it("shows the analysis state on the row so it need not be opened", async () => {
    get.mockResolvedValue({
      incidents: [
        incident({
          analysis_state: "insufficient_evidence",
          evidence_reachable: 1,
          evidence_consulted: 3,
        }),
      ],
      explanation: "1 incident(s).",
    });
    mount(<IncidentList projectId="p1" />);
    const cell = await screen.findByTestId(
      "incident-analysis-11111111-1111-4111-8111-111111111111",
    );
    expect(cell.textContent).toContain("Not enough evidence");
    expect(cell.textContent).toContain("1 of 3 sources");
  });
});

describe("the RCA display shows a cause only when there is one", () => {
  it.each([
    ["not_analysed", "Nobody has looked into this yet"],
    ["unavailable", "No AI model could be reached"],
    ["insufficient_evidence", "Too little could be read"],
    ["inconclusive", "does not prove a cause"],
  ] as Array<[AnalysisState, string]>)(
    "%s renders its sentence and NO problem or location",
    async (state, phrase) => {
      get.mockResolvedValue(
        detailResponse({
          analyses: [analysis({ state, problem: "", location: "", fix: "" })],
        }),
      );
      mount(<IncidentDetail incidentId="i1" projectId="p1" />);
      const stateEl = await screen.findByTestId("incident-rca-state");
      expect(stateEl.textContent).toContain(phrase);
      // THE ASSERTION THAT MATTERS: the problem/location block is absent entirely, not empty.
      expect(screen.queryByTestId("incident-rca-content")).toBeNull();
      expect(screen.queryByText("Problem")).toBeNull();
      expect(screen.queryByText("Where")).toBeNull();
    },
  );

  it("renders problem, location and fix when a cause was identified", async () => {
    get.mockResolvedValue(detailResponse({ analyses: [analysis()] }));
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const content = await screen.findByTestId("incident-rca-content");
    expect(content.textContent).toContain("exceeded its memory limit");
    expect(content.textContent).toContain("deploy/api.yaml");
    expect(content.textContent).toContain("512Mi");
  });

  it("says so when a cause was found but no remedy proposed", async () => {
    get.mockResolvedValue(detailResponse({ analyses: [analysis({ fix: "" })] }));
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const none = await screen.findByTestId("incident-rca-no-fix");
    expect(none.textContent).toContain("what to do about it was not");
  });

  it("names the model, or says none answered", async () => {
    get.mockResolvedValue(
      detailResponse({
        analyses: [
          analysis({ state: "unavailable", problem: "", location: "", fix: "", model: "" }),
        ],
      }),
    );
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const provenance = await screen.findByTestId("incident-rca-provenance");
    expect(provenance.textContent).toContain("No model answered");
    expect(provenance.textContent).toContain("nothing here was inferred by one");
  });

  it("renders the not-analysed sentence when there is no analysis row at all", async () => {
    get.mockResolvedValue(detailResponse({ analyses: [] }));
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const none = await screen.findByTestId("incident-rca-none");
    expect(none.textContent).toContain("does not mean that nothing is wrong");
  });
});

describe("evidence is shown whether or not it answered", () => {
  it("lists unreachable sources rather than omitting them", async () => {
    get.mockResolvedValue(
      detailResponse({
        evidence: [evidence(true), evidence(false, "logs"), evidence(false, "kubernetes")],
        caveat:
          "2 of 3 evidence sources could not be read (kubernetes, logs). Any conclusion below was reached without them.",
      }),
    );
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("evidence-logs-1")).toBeInTheDocument());
    expect(screen.getByTestId("evidence-kubernetes-2").textContent).toContain("could not be read");
    // The caveat is an alert when sources were missed, so it is announced rather than merely present.
    expect(screen.getByTestId("incident-evidence-caveat").getAttribute("role")).toBe("alert");
  });

  it("is a status rather than an alert when every source answered", async () => {
    get.mockResolvedValue(detailResponse({}));
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const caveat = await screen.findByTestId("incident-evidence-caveat");
    expect(caveat.getAttribute("role")).toBe("status");
  });

  it("says nothing was collected rather than rendering an empty table", async () => {
    get.mockResolvedValue(
      detailResponse({ evidence: [], caveat: "No evidence has been collected for this incident." }),
    );
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const none = await screen.findByTestId("incident-evidence-none");
    expect(none.textContent).toContain("was observed and recorded");
  });
});

describe("putting it right", () => {
  it("says what was started again while nobody was looking", async () => {
    get.mockImplementation(async (path: string) =>
      path.includes("/plans") ? { plans: [] } : detailResponse(),
    );
    healing.mockResolvedValue({
      ...HEALING,
      attempts_used: 1,
      attempts_remaining: 2,
      explanation: "1 of 3 automated attempts used.",
      actions: [
        {
          id: "a1",
          remedy: "restart_container",
          operation: "docker.container_action",
          arguments: { action: "restart", container: "web" },
          auto: true,
          state: "succeeded",
          change_set_id: "c1",
          note: "Container web: Up 2 days (unhealthy).",
          created_at: "2026-12-26T00:00:00Z",
          completed_at: "2026-12-26T00:00:05Z",
        },
      ],
    });
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    const row = await screen.findByTestId("healing-action-a1");
    expect(row).toHaveTextContent("restart container (restart web)");
    expect(row).toHaveTextContent("Container web: Up 2 days (unhealthy).");
    expect(screen.getByTestId("healing-log")).toHaveTextContent("What ForgeOps did by itself");
  });

  it("offers the engineer, and no fix that nobody has worked out", async () => {
    get.mockResolvedValue(detailResponse({ analyses: [analysis()] }));
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    expect(await screen.findByTestId("diagnose")).toHaveTextContent("Find out why");
    expect(screen.queryByTestId("correct-files")).toBeNull();
  });

  it("says the cause once: the diagnosis at hand replaces the one from the record", async () => {
    const found = {
      what_happened: "The api stopped.",
      cause: "It runs out of memory.",
      sure: "certain",
      log_quote: "OOMKilled",
      evidence: [],
      changes: [{ path: "deploy/api.yaml", why: "Raise the limit" }],
      user_must: [],
      source: { incident_id: incident().id },
      at: "2026-12-23T00:00:00Z",
    };
    get.mockImplementation(async (path: string) =>
      path.includes("/plans")
        ? { plans: [{ id: "plan-1", stage: "generated", history: [found] }] }
        : detailResponse({ analyses: [analysis()] }),
    );
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    expect(await screen.findByText(/It runs out of memory/)).toBeInTheDocument();
    expect(screen.queryByTestId("incident-rca-content")).toBeNull();
  });

  it("can be closed by hand, and then says that it is over", async () => {
    let over = false;
    get.mockImplementation(async (path: string) => {
      if (path.includes("/plans")) return { plans: [] };
      const shown = detailResponse({});
      return {
        ...shown,
        incident: { ...shown.incident, resolved_at: over ? "2026-12-23T00:00:00Z" : null },
      };
    });
    post.mockImplementation(async () => {
      over = true;
      return { resolved_at: "2026-12-23T00:00:00Z" };
    });
    mount(<IncidentDetail incidentId="i1" projectId="p1" />);
    await userEvent.click(await screen.findByTestId("close-incident"));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/incidents/i1/resolve"));
    expect(await screen.findByTestId("incident-over")).toHaveTextContent("This is over");
    expect(screen.queryByTestId("close-incident")).toBeNull();
  });
});
