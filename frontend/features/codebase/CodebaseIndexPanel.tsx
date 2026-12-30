// SPDX-License-Identifier: Apache-2.0
"use client";

import { onDay } from "@/lib/when";
import { Facts, More } from "@/components/ui/page";
import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { Button } from "@/components/ui/button";
import { ProjectSource } from "@/features/projects/ProjectSource";
import type { ChunkDetail, CodebaseStatus, SymbolResult } from "@/features/projects/types";

/**
 * Has this project ever been scanned, and what is in the index?
 *
 * THE MOST CONFUSING THING ABOUT THE PRODUCT, until now. Three routes served this and none had a
 * caller: `/codebase/{id}/status`, `/codebase/{id}/symbols` and `/codebase/{id}/chunks/{chunk_id}`.
 * With no screen reading them there was no way for a user to learn whether a project had been
 * indexed — so a readiness score of zero, an empty retrieval result and a generation with no context
 * all looked like bugs, when the answer in every case was "nobody has scanned it".
 *
 * All three of these endpoints previously returned LITERALS — `indexed_files=42`, a `NewParser`
 * symbol at a fixed line, a chunk body of `"func NewParser() ..."` for any chunk id. They are real
 * queries now, and this component is what makes the real answers visible.
 */

/**
 * What each index state means, and what to do about it.
 *
 * `indexed_without_vectors` is the one worth spelling out: it is the honest outcome when no embedding
 * provider is configured, and it means retrieval is sparse-only rather than broken. A UI that showed
 * it as "indexed" would leave someone puzzled by weak retrieval; one that showed it as "failed" would
 * be wrong, because the tree, the contents and the dependency graph are all there.
 */
const STATUS_MEANING: Record<string, { headline: string; detail: string }> = {
  empty: {
    headline: "Never scanned",
    detail:
      "No files, no chunks, no dependency edges. Readiness cannot be scored, retrieval has nothing to " +
      "search, and generation will run without context from your codebase. Run a scan.",
  },
  awaiting_clone: {
    headline: "Awaiting repository clone",
    detail:
      "This project was created from GitHub, and its files are not on your computer yet. ForgeOps copies them there once the agent is connected.",
  },
  cloning: {
    headline: "Cloning repository...",
    detail: "The agent is copying the repository to your computer. It is read right afterwards.",
  },
  clone_failed: {
    headline: "Clone failed",
    detail: "The agent could not copy the repository to your computer. The reason is below.",
  },
  indexed_without_vectors: {
    headline: "Indexed, without vectors",
    detail:
      "The file tree, the redacted contents and the dependency graph are stored, but no embeddings " +
      "were written — which is what an unconfigured or unreachable embedding provider honestly looks " +
      "like. Readiness scores normally; retrieval is sparse-only (BM25) rather than hybrid, and symbol " +
      "search is empty because the symbol metadata lives on the embedding rows.",
  },
  indexed: {
    headline: "Indexed",
    detail:
      "Tree, contents, dependency graph and vectors are all present. Hybrid retrieval is available.",
  },
};

export function CodebaseIndexPanel({
  projectId,
  projectPath,
}: {
  projectId: string;
  /** Shown in the scan command, so the operator can copy the exact invocation. */
  projectPath: string;
}) {
  const status = useQuery({
    queryKey: queryKeys.codebase.status(projectId),
    queryFn: () => api.get<CodebaseStatus>(`/analysis/codebase/${projectId}/status`),
    enabled: projectId !== "",
    retry: false,
  });

  const statusMeaning = STATUS_MEANING[status.data?.status ?? ""] ?? {
    headline: status.data?.status ?? "Never scanned",
    detail: "Codebase status reported by analysis engine.",
  };

  return (
    <div className="space-y-8">
      <AsyncState isPending={status.isPending} error={status.error} label="index status">
        {status.data ? (
          <div>
            <p className="font-medium" data-testid="index-headline">
              {statusMeaning.headline}
            </p>
            <p className="mt-1 text-muted-foreground">{statusMeaning.detail}</p>

            {status.data.indexed_files === 0 ? (
              <div className="mt-4 border-t border-border/60 pt-3">
                <ProjectSource projectId={projectId} />
              </div>
            ) : null}

            <Facts
              className="mt-5"
              items={[
                { label: "Files", value: status.data.indexed_files.toLocaleString() },
                { label: "Chunks", value: status.data.total_chunks.toLocaleString() },
                { label: "Bytes", value: status.data.total_bytes.toLocaleString() },
                {
                  label: "Dependencies resolved",
                  value: `${status.data.resolved_dependencies} of ${
                    status.data.resolved_dependencies + status.data.unresolved_dependencies
                  }`,
                },
                {
                  label: "Languages",
                  value:
                    status.data.languages.length === 0
                      ? "none detected"
                      : status.data.languages.join(", "),
                },
                {
                  label: "Last indexed",
                  value: status.data.last_indexed_at ? (
                    <time
                      dateTime={status.data.last_indexed_at}
                      title={status.data.last_indexed_at}
                    >
                      {onDay(status.data.last_indexed_at)}
                    </time>
                  ) : (
                    "never"
                  ),
                },
              ]}
            />

            {status.data.unresolved_dependencies > 0 ? (
              <p className="mt-3 text-xs text-muted-foreground">
                Unresolved dependencies are imports the graph builder could not point at a file in
                this project — third-party packages, generated code, or a language whose resolver is
                partial. They are recorded rather than dropped, so the count is a real measure of
                how complete cross-file retrieval can be.
              </p>
            ) : null}
          </div>
        ) : null}
      </AsyncState>

      <ScanInstructions projectId={projectId} projectPath={projectPath} />

      {status.data && status.data.total_chunks > 0 ? <SymbolSearch projectId={projectId} /> : null}
    </div>
  );
}

/** The same as the button of the readiness page, for a terminal. The command is run as it stands here by a test. */
function ScanInstructions({ projectId, projectPath }: { projectId: string; projectPath: string }) {
  const [copied, setCopied] = useState(false);
  /*
   * The agent's REAL flags. `scan` takes `--project` and nothing else.
   *
   * Worth a note because the first version of this panel rendered
   * `scan --project <id> --path <path>`, which reads perfectly reasonably and is not a command that
   * exists: `fatal: unknown flag: --path`. It was caught by `e2e/onboarding.spec.ts` executing the
   * string THIS COMPONENT DISPLAYS, verbatim, rather than an invocation the test knew independently.
   * A UI that hands somebody a command which does not parse is worse than one that hands them
   * nothing, and the only way to keep such a string honest is for something to actually run it.
   */
  const command = `forgeops-agent scan --project ${projectId}`;
  const watchCommand = `forgeops-agent watch --project ${projectId}`;

  return (
    <More title="Read it again from a terminal">
      <p>
        The page{" "}
        <Link href={`/readiness?project=${projectId}`} className="underline underline-offset-4">
          Readiness
        </Link>{" "}
        has a button for it. On the computer whose agent is paired with this project, this command
        does the same:
      </p>
      <pre className="fg-code">
        <code data-testid="scan-command">{command}</code>
      </pre>
      <p>
        There is no path argument: the agent reads the folder it was started for, and this project
        expects that to be <code className="break-all">{projectPath}</code>. Started for another
        one, it would succeed and index the wrong tree.
      </p>
      <p>
        <code>{watchCommand}</code> goes on running, and re-indexes a changed file together with the
        files that import it.
      </p>
      <Button
        type="button"
        onClick={() => {
          // `navigator.clipboard` is absent in a non-secure context and in the jsdom used by the unit
          // tests, so its absence is handled rather than assumed. A copy button that throws is worse
          // than one that says it could not copy.
          void navigator.clipboard
            ?.writeText(command)
            .then(() => setCopied(true))
            .catch(() => setCopied(false));
        }}
        variant="outline"
        size="sm"
        className="mt-3"
      >
        Copy scan command
      </Button>
      {copied ? (
        <span role="status" className="ml-2 text-xs text-muted-foreground">
          Copied.
        </span>
      ) : null}
    </More>
  );
}

/**
 * Substring symbol search, and one stored chunk.
 *
 * Rendered only when the index has chunks, because the symbol metadata lives on the embedding rows:
 * a project indexed without vectors would return an empty list, which is the correct answer and is
 * indistinguishable from "this project has no functions". Not offering the box is more honest than
 * offering one that can only ever come back empty.
 */
function SymbolSearch({ projectId }: { projectId: string }) {
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [openChunk, setOpenChunk] = useState<string | null>(null);

  const symbols = useQuery({
    queryKey: queryKeys.codebase.symbols(projectId, query),
    queryFn: () =>
      api.get<SymbolResult[]>(
        `/analysis/codebase/${projectId}/symbols?query=${encodeURIComponent(query)}&limit=50`,
      ),
    enabled: query !== "",
    retry: false,
  });

  const chunk = useQuery({
    queryKey: queryKeys.codebase.chunk(projectId, openChunk ?? ""),
    queryFn: () => api.get<ChunkDetail>(`/analysis/codebase/${projectId}/chunks/${openChunk}`),
    enabled: openChunk !== null,
    retry: false,
  });

  return (
    <section aria-labelledby="symbols-heading" className="space-y-3">
      <h3 id="symbols-heading" className="fg-h3">
        Search indexed symbols
      </h3>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          setQuery(draft.trim());
          setOpenChunk(null);
        }}
      >
        <div className="min-w-[14rem] flex-1">
          <label htmlFor="symbol-query" className="fg-label">
            Symbol name contains
          </label>
          <input
            id="symbol-query"
            type="search"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            className="fg-field font-mono"
          />
        </div>
        <Button type="submit" variant="outline">
          Search
        </Button>
      </form>

      {query === "" ? (
        <p className="text-xs text-muted-foreground">
          Matches are substrings, case-insensitively, over the declarations the scanner recorded. A{" "}
          <code>%</code> is a literal percent sign here rather than a wildcard.
        </p>
      ) : (
        <AsyncState
          isPending={symbols.isPending}
          error={symbols.error}
          isEmpty={symbols.data?.length === 0}
          emptyMessage="No indexed symbol contains that. The index holds only what the last scan recorded."
          label="symbols"
        >
          <ul className="fg-rows">
            {symbols.data?.map((symbol) => (
              <li key={symbol.chunk_id} className="p-3 text-sm">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <p className="font-mono font-medium">{symbol.name}</p>
                  <span className="text-xs text-muted-foreground">{symbol.kind}</span>
                </div>
                <p className="mt-0.5 font-mono text-xs text-muted-foreground">
                  {symbol.file_path}:{symbol.line_number}
                  {symbol.parent_symbol ? ` · in ${symbol.parent_symbol}` : ""}
                </p>
                {symbol.signature ? (
                  <p className="mt-1 font-mono text-xs">{symbol.signature}</p>
                ) : null}
                <Button
                  type="button"
                  aria-expanded={openChunk === symbol.chunk_id}
                  onClick={() =>
                    setOpenChunk((current) =>
                      current === symbol.chunk_id ? null : symbol.chunk_id,
                    )
                  }
                  data-testid={`chunk-toggle-${symbol.chunk_id}`}
                  variant="outline"
                  size="sm"
                  className="mt-2"
                >
                  {openChunk === symbol.chunk_id ? "Hide stored chunk" : "Show stored chunk"}
                </Button>

                {openChunk === symbol.chunk_id ? (
                  <AsyncState isPending={chunk.isPending} error={chunk.error} label="chunk">
                    {chunk.data ? (
                      <div className="mt-2">
                        <p className="text-xs text-muted-foreground">
                          Lines {chunk.data.start_line}–{chunk.data.end_line} of{" "}
                          {chunk.data.file_path}
                          {chunk.data.language ? ` · ${chunk.data.language}` : ""}
                          {chunk.data.token_count === null
                            ? ""
                            : ` · ${chunk.data.token_count} tokens`}{" "}
                          · embedded by <code>{chunk.data.model_id}</code>
                        </p>
                        <pre className="fg-code mt-1 max-h-64">
                          <code>{chunk.data.content}</code>
                        </pre>
                        <p className="mt-1 text-xs text-muted-foreground">
                          This is the <strong>redacted</strong> text that was stored. The agent
                          redacts before transmitting, so there is no unredacted copy here to show.
                        </p>
                      </div>
                    ) : null}
                  </AsyncState>
                ) : null}
              </li>
            ))}
          </ul>
        </AsyncState>
      )}
    </section>
  );
}
