// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDownRight, ArrowUpRight, Loader2 } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { EngineerSays, Problem, Section, Thinking } from "./parts";
import type { Plan, WritingResult } from "./types";
import { problemText, useEngineerStream, type StreamState } from "./useEngineerStream";

interface ChangeSet {
  id: string;
  status: string;
  version: number;
  items: {
    file_path: string;
    action: string;
    old_content: string | null;
    new_content: string | null;
  }[];
}

const WORKING: Record<string, string> = {
  reading_project: "Reading the whole project",
  writing: "Writing the files",
  thinking: "Thinking about them",
  checking: "Checking them against your project",
  reviewing: "Reading them once more, as a second engineer would",
  provider_busy_retrying: "The AI provider is busy. Waiting for it",
};

/** The files a run submitted, followed until the agent has put them into the project. */
export function useChangeSet(id: string | null) {
  return useQuery({
    queryKey: queryKeys.approvals.detail(id ?? ""),
    queryFn: () => api.get<ChangeSet>(`/approvals/${id}`),
    enabled: id !== null,
    retry: false,
    refetchInterval: (query) =>
      ["approved", "applying", "validating"].includes(query.state.data?.status ?? "")
        ? 1500
        : false,
  });
}

/** Writes the files of a plan and puts them into the project. Used for the first writing and for every repair. */
export function useWriting(plan: Plan, onWritten: () => void) {
  const stream = useEngineerStream();
  const queryClient = useQueryClient();
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [doing, setDoing] = useState<string | null>(null);
  const [findings, setFindings] = useState<string[]>([]);
  const [result, setResult] = useState<WritingResult | null>(null);

  // After a reload the run is asked where its files are, so nothing has to be written twice.
  const run = useQuery({
    queryKey: ["generation-run", plan.generation_run_id],
    queryFn: () =>
      api.get<{ change_set_id: string | null; change_set_status: string | null }>(
        `/generation/runs/${plan.generation_run_id}`,
      ),
    enabled: plan.generation_run_id !== null && plan.stage === "generated" && result === null,
    retry: false,
  });
  const remembered = plan.stage === "generated" ? (run.data?.change_set_id ?? null) : null;
  const changeSetId = result ? result.change_set_id : remembered;
  const changeSet = useChangeSet(changeSetId);

  /** Forget the last writing, because the prompt it was made from is about to change. */
  const reset = () => {
    setTexts({});
    setFindings([]);
    setResult(null);
    stream.reset();
  };

  const write = async (repair: boolean): Promise<void> => {
    reset();
    let attempt = 0;
    const done = await stream.run(
      "/generation/runs",
      { plan_id: plan.id, repair },
      (event, data) => {
        if (event === "token") {
          const path = String(data.path);
          const again = Number(data.attempt ?? 1);
          const fresh = again > attempt;
          attempt = Math.max(attempt, again);
          setTexts((now) => ({
            ...now,
            [path]: (fresh ? "" : (now[path] ?? "")) + String(data.text ?? ""),
          }));
        } else if (
          event === "progress" &&
          typeof data.state === "string" &&
          data.state in WORKING
        ) {
          if (data.state !== "thinking")
            setDoing(typeof data.said === "string" ? data.said : WORKING[data.state]);
        } else if (event === "validation") {
          setFindings((data.findings as string[] | undefined) ?? []);
        }
      },
    );
    setDoing(null);
    if (done) setResult(done as unknown as WritingResult);
    await queryClient.invalidateQueries({ queryKey: queryKeys.plans.all });
    if (done) onWritten();
  };

  const place = useMutation({
    mutationFn: async () => {
      if (!changeSet.data) return;
      const path = changeSet.data.status === "approved" ? "deliver" : "approve";
      await api.post(
        `/approvals/${changeSet.data.id}/${path}`,
        path === "approve"
          ? { comment: null, expected_version: changeSet.data.version }
          : undefined,
        { timeoutMs: 180_000 },
      );
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.approvals.all }),
  });

  /** In the project: applied by the agent, or identical to what was there. */
  const inPlace = result?.state === "unchanged" || changeSet.data?.status === "applied";
  return { stream, texts, doing, findings, result, changeSet, place, write, reset, inPlace };
}

export type Writing = ReturnType<typeof useWriting>;

export function WriteStep({
  plan,
  open,
  writing,
  onReopen,
  onDone,
}: {
  plan: Plan;
  open: boolean;
  writing: Writing;
  onReopen: () => void;
  onDone: () => void;
}) {
  return (
    <Section
      number={5}
      title="The files"
      state={open ? "open" : "done"}
      onChange={onReopen}
      changeLabel="Look at them"
      summary="They are in your project."
    >
      {plan.stage !== "generated" && writing.result === null && !writing.stream.running ? (
        <>
          <EngineerSays>
            <p>
              I write exactly what the prompt says, then I check every file against your project
              before you see it as finished. Nothing is put into your project until you say so.
              {plan.written.length > 0
                ? ` ${plan.written.join(", ")} ${plan.written.length === 1 ? "is" : "are"} already right from the last attempt and will be kept.`
                : ""}
            </p>
          </EngineerSays>
          <Button data-testid="write-files" onClick={() => void writing.write(false)}>
            Write the files
          </Button>
          {plan.problem && !writing.stream.error ? <Problem text={plan.problem} /> : null}
        </>
      ) : null}
      <WritingView writing={writing} />
      {!writing.stream.running && writing.stream.error ? (
        <Button variant="outline" onClick={() => void writing.write(false)}>
          Try again
        </Button>
      ) : null}
      {writing.inPlace && !writing.stream.running ? (
        <Button data-testid="write-done" onClick={onDone}>
          Go on to the delivery
        </Button>
      ) : null}
    </Section>
  );
}

/** The files as they are written, what the checks said, and the button that puts them into the project. */
export function WritingView({ writing }: { writing: Writing }) {
  const { stream, texts, doing, findings, result, changeSet, place } = writing;
  const items = changeSet.data?.items ?? [];
  const shown: Record<string, string> =
    items.length > 0
      ? Object.fromEntries(items.map((i) => [i.file_path, i.new_content ?? ""]))
      : texts;
  const working: StreamState = {
    ...stream,
    notes: doing ? [...stream.notes, doing] : stream.notes,
  };
  const status = changeSet.data?.status;
  return (
    <div className="space-y-4">
      <Thinking stream={working} idle="Starting" />
      {stream.running && findings.length > 0 ? (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
          <p className="font-medium">I found mistakes in my own files and am correcting them:</p>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-muted-foreground">
            {findings.map((finding) => (
              <li key={finding}>{finding}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {Object.keys(shown).length > 0 ? <FileTabs files={shown} live={stream.running} /> : null}

      {result?.readiness ? <ScoreMove change={result.readiness} /> : null}
      {result && result.notes.length > 0 ? (
        <EngineerSays>
          <p>Worth knowing, though none of it stops the deployment:</p>
          <ul className="list-disc space-y-1 pl-4">
            {result.notes.map((note) => (
              <li key={`${note.path}-${note.message}`}>
                <code className="text-xs">{note.path}</code>: {note.message}
              </li>
            ))}
          </ul>
        </EngineerSays>
      ) : null}
      {result?.state === "unchanged" ? (
        <p role="status" className="text-sm">
          These files are in your project already, word for word. There is nothing to put there.
        </p>
      ) : null}

      {status === "pending_approval" || status === "approved" ? (
        <div className="flex flex-wrap items-center gap-3 border-t border-border pt-5">
          <Button
            data-testid="place-files"
            disabled={place.isPending}
            onClick={() => place.mutate()}
          >
            {place.isPending ? "Putting them there…" : "Put them into my project"}
          </Button>
          <p className="text-sm text-muted-foreground">
            The agent on your computer writes them, and can take them back.
          </p>
        </div>
      ) : null}
      {status === "applying" ? (
        <p role="status" className="flex items-center gap-2 text-sm">
          <Loader2 className="size-4 animate-spin" /> The agent is writing them into your project
        </p>
      ) : null}
      {status === "applied" ? (
        <p role="status" className="text-sm font-medium text-emerald-700 dark:text-emerald-400">
          They are in your project.
        </p>
      ) : null}
      {status && ["rolled_back", "rejected", "failed", "expired"].includes(status) ? (
        <Problem
          text={
            status === "rejected"
              ? "These files were turned down on the Approvals page, so they are not in your project."
              : "The agent could not put the files into your project, and took back what it had written. Look at the agent's window for the reason."
          }
        />
      ) : null}
      {place.error ? <Problem text={problemText(place.error)} /> : null}
    </div>
  );
}

function FileTabs({ files, live }: { files: Record<string, string>; live: boolean }) {
  const paths = Object.keys(files);
  const [picked, setPicked] = useState<string | null>(null);
  // While they are being written the newest is the interesting one, until the reader picks another.
  const current = picked && picked in files ? picked : live ? paths[paths.length - 1] : paths[0];
  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <div
        role="tablist"
        aria-label="Files"
        className="flex overflow-x-auto border-b border-border bg-muted/40"
      >
        {paths.map((path) => (
          <button
            key={path}
            role="tab"
            type="button"
            aria-selected={path === current}
            onClick={() => setPicked(path)}
            className={cn(
              "shrink-0 border-b-2 px-3 py-2 font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
              path === current
                ? "border-primary bg-background text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {path}
          </button>
        ))}
      </div>
      <pre
        role="tabpanel"
        aria-label={current}
        tabIndex={0}
        data-testid="file-text"
        className="max-h-[28rem] overflow-auto p-4 font-mono text-xs leading-relaxed"
      >
        {files[current]}
      </pre>
    </div>
  );
}

function ScoreMove({ change }: { change: NonNullable<WritingResult["readiness"]> }) {
  const words = (id: string) => id.replaceAll("_", " ");
  return (
    <div className="space-y-2 rounded-lg border border-border p-4 text-sm" data-testid="score-move">
      <p>
        With these files your readiness goes from{" "}
        <strong className="tabular-nums">{change.before}</strong> to{" "}
        <strong className="tabular-nums">{change.after}</strong>.
      </p>
      <p className="text-xs text-muted-foreground">
        What this plan leaves out, because your project does not need it, is not counted against
        you.
      </p>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {change.gained.map((move) => (
          <li key={move.id} className="flex items-center gap-1">
            <ArrowUpRight className="size-3 text-emerald-600" /> {words(move.id)}
          </li>
        ))}
        {change.lost.map((move) => (
          <li key={move.id} className="flex items-center gap-1">
            <ArrowDownRight className="size-3 text-rose-600" /> {words(move.id)}
          </li>
        ))}
      </ul>
    </div>
  );
}
