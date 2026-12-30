// SPDX-License-Identifier: Apache-2.0
"use client";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHead } from "@/components/ui/page";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";
import { ProjectList } from "@/features/projects/ProjectList";
import { ProjectCreateForm } from "@/features/projects/ProjectCreateForm";
import type { DeletionReport, ProjectPage, ProjectResponse } from "@/features/projects/types";
import { useCapability } from "@/hooks/use-role";
import { useCurrentProjectStore } from "@/lib/current-project";

const PAGE_LIMIT = 25;

/**
 * The multi-project workspace — phases.md §1.2, PRD FR-01 through FR-05.
 *
 * Four things arrive here that were `- [ ]` or absent entirely: a create form (FR-01, P0, no form
 * existed), search, tags and favourites (FR-02, FR-03, both P0), and archive and delete (FR-05, P0,
 * no route on either side). The fifth change is a removal: `readinessScore: 0`.
 *
 * THE FILTERS ARE QUERY PARAMETERS, NOT ARRAY OPERATIONS. Every one of them is applied by
 * `GET /api/v1/projects` in SQL. Filtering the fetched page in the browser would look identical at
 * six projects and be broken at six hundred: the cursor would describe the unfiltered sequence, so
 * page two of a search would drop matches. That is why the filter state is part of the query key —
 * see `queryKeys.projects.filtered`.
 */
export default function ProjectsPage() {
  const queryClient = useQueryClient();

  // `search` is the committed term; `searchDraft` is what is in the box. Submitting is explicit
  // rather than debounced-on-keystroke, so one deliberate search is one request and the operator
  // can see exactly which term produced the list they are reading.
  const [searchDraft, setSearchDraft] = useState("");
  const [search, setSearch] = useState("");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [favouritesOnly, setFavouritesOnly] = useState(false);
  const [showArchived, setShowArchived] = useState(false);

  const [archiving, setArchiving] = useState<ProjectResponse | null>(null);
  const [deleting, setDeleting] = useState<ProjectResponse | null>(null);
  const { allowed: mayDelete } = useCapability("delete_project");

  const filters = {
    limit: PAGE_LIMIT,
    search,
    tags: selectedTags,
    favourite: favouritesOnly,
    archived: showArchived,
  };

  const params = new URLSearchParams({ limit: String(PAGE_LIMIT) });
  if (search !== "") params.set("search", search);
  for (const tag of selectedTags) params.append("tag", tag);
  if (favouritesOnly) params.set("favourite", "true");
  if (showArchived) params.set("archived", "true");

  const projects = useQuery({
    queryKey: queryKeys.projects.filtered(filters),
    queryFn: () => api.get<ProjectPage>(`/projects?${params.toString()}`),
    retry: false,
    refetchInterval: (query) => {
      const list = query.state.data?.projects ?? [];
      const hasUnscanned = list.some((p) => p.indexed_file_count === 0);
      return hasUnscanned ? 3_000 : 30_000;
    },
  });

  // The tenant's whole tag vocabulary, so the filter is a set of chips rather than a free-text box
  // that silently matches nothing when it is misspelled.
  const tags = useQuery({
    queryKey: queryKeys.projects.tags(),
    queryFn: () => api.get<string[]>("/projects/tags"),
    retry: false,
  });

  const filtersActive = search !== "" || selectedTags.length > 0 || favouritesOnly || showArchived;
  // Whoever has no project yet came to add one. Everybody else came for a project they have.
  const none = projects.isSuccess && projects.data.projects.length === 0;
  const [adding, setAdding] = useState<boolean | null>(null);
  const formOpen = adding ?? (none && !filtersActive);

  return (
    <div className="fg-page">
      <PageHead
        title="Projects"
        actions={
          <Button
            aria-expanded={formOpen}
            data-testid="add-project"
            variant={formOpen ? "outline" : "default"}
            onClick={() => setAdding(!formOpen)}
          >
            {formOpen ? "Close" : <Plus />}
            {formOpen ? null : "Add a project"}
          </Button>
        }
      >
        Everything you deploy with ForgeOps. A project is a folder on your computer or a repository
        on GitHub.
      </PageHead>

      {formOpen ? (
        <div className="mb-10 border-b border-rule pb-10">
          <ProjectCreateForm />
        </div>
      ) : null}

      <section aria-label="Find a project" className="fg-toolbar">
        <form
          role="search"
          className="flex min-w-0 flex-1 basis-72 gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            setSearch(searchDraft.trim());
          }}
        >
          <input
            id="project-search"
            type="search"
            aria-label="Search name or path"
            placeholder="Search name or path"
            value={searchDraft}
            onChange={(event) => setSearchDraft(event.target.value)}
            className="fg-field max-w-sm"
          />
          <Button type="submit" variant="outline" className="h-10">
            Search
          </Button>
        </form>
        {tags.data && tags.data.length > 0 ? (
          <div role="group" aria-label="Tags" className="flex flex-wrap gap-1.5">
            <span className="sr-only">A project must carry every tag chosen.</span>
            {tags.data.map((tag) => {
              const on = selectedTags.includes(tag);
              return (
                <button
                  key={tag}
                  type="button"
                  aria-pressed={on}
                  data-testid={`tag-filter-${tag}`}
                  onClick={() =>
                    setSelectedTags((current) =>
                      on ? current.filter((t) => t !== tag) : [...current, tag],
                    )
                  }
                  className="fg-chip"
                >
                  {tag}
                </button>
              );
            })}
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={favouritesOnly}
              onChange={(event) => setFavouritesOnly(event.target.checked)}
              data-testid="filter-favourites"
            />
            Favourites
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={showArchived}
              onChange={(event) => setShowArchived(event.target.checked)}
              data-testid="filter-archived"
            />
            Archived
          </label>
        </div>
      </section>

      <AsyncState
        isPending={projects.isPending}
        error={projects.error}
        isEmpty={projects.data?.projects.length === 0}
        emptyMessage={
          filtersActive
            ? "No project matches these filters. The filters run server-side, so this is the whole answer."
            : "There are no projects yet. The form above adds the first one."
        }
        label="projects"
      >
        <ProjectList
          projects={projects.data?.projects ?? []}
          onArchive={setArchiving}
          onDelete={mayDelete ? setDeleting : undefined}
        />
      </AsyncState>

      {projects.data?.next_cursor ? (
        <p className="text-xs text-muted-foreground">
          More projects match than fit on one page. Narrow the filters above to reach them; the
          cursor walks the filtered set, not the whole tenant.
        </p>
      ) : null}

      {archiving ? (
        <ArchiveDialog
          project={archiving}
          onDone={() => {
            setArchiving(null);
            void queryClient.invalidateQueries({ queryKey: queryKeys.projects.all });
          }}
          onCancel={() => setArchiving(null)}
        />
      ) : null}

      {deleting ? (
        <DeleteDialog
          project={deleting}
          onDone={() => {
            setDeleting(null);
            void queryClient.invalidateQueries({ queryKey: queryKeys.projects.all });
          }}
          onCancel={() => setDeleting(null)}
        />
      ) : null}
    </div>
  );
}

/**
 * Archive or restore, with the reason the audit record requires.
 *
 * The reason is not optional and not defaulted. NFR-14 makes "why" one of the six fields every
 * governance record carries, and the endpoint refuses an empty one — so a prefilled "archived via
 * UI" would satisfy the validator while making the field worthless, which is the failure the
 * requirement exists to prevent.
 */
function ArchiveDialog({
  project,
  onDone,
  onCancel,
}: {
  project: ProjectResponse;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [reason, setReason] = useState("");
  const restoring = project.archived_at !== null;

  const submit = useMutation({
    mutationFn: () =>
      api.post<ProjectResponse>(`/projects/${project.id}/${restoring ? "unarchive" : "archive"}`, {
        reason: reason.trim(),
      }),
    onSuccess: onDone,
  });

  return (
    <Dialog open onOpenChange={(open) => (open ? undefined : onCancel())}>
      <DialogContent className="space-y-1">
        <DialogTitle>
          {restoring ? "Restore" : "Archive"} {project.name}
        </DialogTitle>
        <DialogDescription>
          {restoring
            ? "Clears the archive date and returns the project to the active list."
            : "Reversible. Nothing is deleted, nothing is unindexed, no device is unpaired — the project simply leaves the active list. Delete is the other operation."}
        </DialogDescription>
        <div>
          <label htmlFor="archive-reason" className="fg-label">
            Reason
          </label>
          <input
            id="archive-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            required
            maxLength={500}
            aria-describedby="archive-reason-help"
            className="fg-field"
          />
          <p id="archive-reason-help" className="mt-1 text-xs text-muted-foreground">
            Written to the append-only audit log against your identity. Required, and not prefilled:
            a default would satisfy the validator and tell a future reader nothing.
          </p>
        </div>
        <div className="flex gap-3">
          <Button
            type="button"
            onClick={() => submit.mutate()}
            disabled={reason.trim() === "" || submit.isPending}
            data-testid="archive-confirm"
          >
            {submit.isPending ? "Working…" : restoring ? "Restore" : "Archive"}
          </Button>
          <Button type="button" onClick={onCancel} variant="outline">
            Cancel
          </Button>
        </div>
        <GovernanceRefusal
          error={submit.error}
          action={restoring ? "restore this project" : "archive this project"}
        />
      </DialogContent>
    </Dialog>
  );
}

/**
 * Delete, with the cascade stated before it happens and counted after.
 *
 * The name has to be typed back. That is what the endpoint requires and it is the right requirement:
 * a checkbox is clicked by reflex, and typing the name is the smallest gesture that proves the
 * operator knows which project this is.
 */
function DeleteDialog({
  project,
  onDone,
  onCancel,
}: {
  project: ProjectResponse;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [reason, setReason] = useState("");
  const [confirmName, setConfirmName] = useState("");
  const [report, setReport] = useState<DeletionReport | null>(null);
  const forget = useCurrentProjectStore((state) => state.forget);

  const submit = useMutation({
    mutationFn: () =>
      api.deleteWith<DeletionReport>(`/projects/${project.id}`, {
        reason: reason.trim(),
        confirm_name: confirmName,
      }),
    onSuccess: (deleted) => {
      setReport(deleted);
      // No page may go on asking for it, and the user need not close this report first.
      forget(project.id);
    },
  });

  if (report) {
    return (
      <Dialog open onOpenChange={(open) => (open ? undefined : onDone())}>
        <DialogContent className="space-y-1">
          <DialogTitle>{project.name} was deleted</DialogTitle>
          <DialogDescription>
            Counted before the row went, so this is what the cascade actually removed rather than an
            estimate.
          </DialogDescription>
          <dl
            data-testid="deletion-report"
            className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-xs"
          >
            {Object.entries(report.cascaded).map(([table, count]) => (
              <div key={table} className="col-span-2 grid grid-cols-subgrid">
                <dt className="font-mono">{table}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
          <p className="text-xs text-muted-foreground">
            <strong>{report.audit_events_retained}</strong> audit record
            {report.audit_events_retained === 1 ? "" : "s"} about this project were{" "}
            <strong>kept</strong>. The audit log is append-only and holds no foreign key to a
            project, so the history outlives the thing it describes — the events happened, and
            deleting the project does not unhappen them.
          </p>
          <Button type="button" onClick={onDone} variant="outline">
            Close
          </Button>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open onOpenChange={(open) => (open ? undefined : onCancel())}>
      <DialogContent className="space-y-1">
        <DialogTitle>Delete {project.name}</DialogTitle>
        <DialogDescription>
          Not reversible. The codebase index, the file contents, the dependency graph, both vector
          tables, every change set and generation run, any paired devices, the secret references,
          the policies and policy bundles scoped to this project, its tags and its favourites all go
          with it. The <strong>audit log does not</strong> — those records survive and keep this
          project&apos;s id. Archive is the reversible option.
        </DialogDescription>
        <div>
          <label htmlFor="delete-reason" className="fg-label">
            Reason
          </label>
          <input
            id="delete-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            required
            maxLength={500}
            className="fg-field"
          />
        </div>
        <div>
          <label htmlFor="delete-confirm" className="fg-label">
            Type the project name to confirm
          </label>
          <input
            id="delete-confirm"
            value={confirmName}
            onChange={(event) => setConfirmName(event.target.value)}
            autoComplete="off"
            className="fg-field font-mono"
          />
        </div>
        <div className="flex gap-3">
          <Button
            type="button"
            onClick={() => submit.mutate()}
            // Checked here as well as server-side. The server is the authority; this is so the button
            // does not offer an action it can already tell will be refused.
            disabled={reason.trim() === "" || confirmName !== project.name || submit.isPending}
            data-testid="delete-confirm-button"
            variant="destructive"
          >
            {submit.isPending ? "Deleting…" : "Delete permanently"}
          </Button>
          <Button type="button" onClick={onCancel} variant="outline">
            Cancel
          </Button>
        </div>
        <GovernanceRefusal error={submit.error} action="delete this project" />
      </DialogContent>
    </Dialog>
  );
}
