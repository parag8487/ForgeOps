// SPDX-License-Identifier: Apache-2.0
/** What the engineer understood is on the screen before it begins, and so is the choice between its two ways. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { JobCard } from "@/features/engineer/job/JobCard";
import type { Job, Now } from "@/features/engineer/job/types";
import { useJobStore } from "@/features/engineer/job/useJob";
import { Said } from "@/features/engineer/Said";
import { FakeServer } from "./support/fake-server";

const FOLDER = "C:\\Users\\me\\Downloads\\New folder";
const step = (id: string, label: string, state: string) => ({
  id, label, care: "yes", state, say: "", because: "", link: null, solved: [],
}); // prettier-ignore
const job = (more: Partial<Job> = {}): Job =>
  ({
    id: "j-1", goal: "deploy the portfolio", status: "proposed", project_id: null, at: 0, said: "", show: "", elsewhere: false,
    understood: {
      from_github: "me/Portfolio", project: "", folder: FOLDER, repository: "testing-on-portfolio", visibility: "private",
      places: [{ id: "computer", name: "Your own computer" }, { id: "github", name: "GitHub" }], way: "itself",
    },
    now: null,
    steps: [step("1", "Get me/Portfolio from GitHub", "todo"), step("2", "Deploy it", "todo")],
    ...more,
  }) as Job; // prettier-ignore

let server: FakeServer;
const open = (one: Job) => {
  useJobStore.getState().set(one);
  const Shown = () => {
    const now = useJobStore((state) => state.job);
    return now ? <JobCard job={now} /> : null;
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Shown />
    </QueryClientProvider>,
  );
  return userEvent.setup();
};
beforeEach(() => {
  server = new FakeServer().install();
});
afterEach(() => {
  cleanup();
  useJobStore.getState().set(null);
  vi.unstubAllGlobals();
});

describe("before it begins", () => {
  it("shows which project it is, where it goes, and under which name", () => {
    open(job());
    const heard = screen.getByTestId("job-understood");
    expect(heard).toHaveTextContent(
      "me/PortfolioFrom your GitHub, in C:\\Users\\me\\Downloads\\New folder",
    );
    const places = within(heard)
      .getAllByRole("listitem")
      .map((one) => one.textContent);
    expect(places).toEqual(["Your own computer", "GitHubtesting-on-portfolio, private"]);
    expect(screen.getByRole("status")).toHaveTextContent(
      "This is what I understood. Shall I start?",
    );
  });

  it("says so when no place or project was named, and names a folder by its last part", () => {
    const understood = { ...job().understood!, from_github: "", folder: "", places: [] };
    open(job({ understood }));
    expect(screen.getByTestId("job-understood")).toHaveTextContent("The project that is open");
    expect(screen.getByTestId("job-understood")).toHaveTextContent("I work out from your project");
    cleanup();
    open(job({ understood: { ...understood, folder: FOLDER } }));
    expect(
      within(screen.getByTestId("job-understood")).getByText("New folder"),
    ).toBeInTheDocument();
  });

  it("lets somebody choose between the two ways, and tells the server", async () => {
    const steps = job({ understood: { ...job().understood!, way: "steps" } });
    server.on("POST /engineer/jobs/:id/go", steps);
    const user = open(job());
    const way = (name: RegExp) => screen.getByRole("radio", { name });
    expect(way(/^Automatic/)).toBeChecked();
    await user.click(way(/^Automatic/));
    expect(server.calls).toHaveLength(0);
    await user.click(way(/^Step by step/));
    await waitFor(() => expect(way(/^Step by step/)).toBeChecked());
    expect(server.made("POST", "/go")[0].body).toMatchObject({ word: "steps" });
  });
});

describe("while it is done", () => {
  const ask = {
    kind: "ask", say: "These are the files it needs.\n\n- `Dockerfile`: builds it", path: "", spots: [], calls: [], token: "",
    choices: [{ word: "go", label: "Go on" }, { word: "rest", label: "Do the rest by yourself" }, { word: "stop", label: "Stop" }],
  } as unknown as Now; // prettier-ignore

  it("puts the question first, with one button for each answer and only one way to stop", async () => {
    server.on("POST /engineer/jobs/:id/go", job({ status: "running", at: 1 }));
    const user = open(job({ status: "running", at: 1, now: ask }));
    expect(within(screen.getByRole("status")).getByRole("listitem")).toHaveTextContent(
      "Dockerfile: builds it",
    );
    expect(screen.getAllByRole("button").map((one) => one.textContent)).toEqual([
      "Go on", "Do the rest by yourself", "Stop", "Send"]); // prettier-ignore
    expect(screen.queryByRole("radiogroup")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Do the rest by yourself" }));
    expect(server.made("POST", "/go")[0].body).toMatchObject({ word: "rest" });
  });

  it("asks nothing in a tab that only watches, and says what became of it at the end", () => {
    open(job({ status: "running", now: ask, elsewhere: true }));
    expect(screen.getByRole("status")).toHaveTextContent("Another tab is doing this.");
    expect(screen.queryByRole("button", { name: "Go on" })).toBeNull();
    cleanup();
    open(job({ status: "failed", at: 1, said: "Docker is not running." }));
    expect(screen.getByRole("status")).toHaveTextContent(
      "I could not finish this. Docker is not running.",
    );
    expect(screen.queryByRole("button")).toBeNull();
  });
});

it("makes a link of a page whose address was written the long way", () => {
  render(<Said text="Look at [Approvals](%2Fapprovals) or [there](%2F%2Fevil.example)" />);
  expect(screen.getByRole("link", { name: "Approvals" })).toHaveAttribute("href", "/approvals");
  expect(screen.queryByRole("link", { name: "there" })).toBeNull();
});
