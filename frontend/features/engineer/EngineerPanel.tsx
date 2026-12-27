// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { HardHat, Loader2, SendHorizontal, X } from "lucide-react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { api } from "@/lib/api";
import { onActivity, type Activity } from "@/lib/activity";
import { projectIn, useCurrentProjectStore } from "@/lib/current-project";
import { getAccessToken } from "@/lib/session";
import { onTold, type Remark } from "@/lib/told";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { JobCard } from "./job/JobCard";
import { over, type Job } from "./job/types";
import { useJob, useJobStore, useShowMe } from "./job/useJob";
import { Switch } from "./parts";
import { useRemember } from "./Remembered";
import { Said } from "./Said";
import { useEngineerStream } from "./useEngineerStream";

type Line =
  | { who: "engineer"; remark: Remark }
  | { who: "user" | "engineer"; text: string; remark?: undefined };
type Entry = Line & { id: number };

/** Whether the engineer looks along without being asked. The user's choice, kept in this browser. */
const useWatching = create<{ on: boolean; set: (on: boolean) => void }>()(
  persist((set) => ({ on: true, set: (on) => set({ on }) }), {
    name: "forgeops.engineer-watching",
  }),
);

/** Lets any page put a question to the engineer, such as one about a finding. */
interface Question {
  text: string;
  finding?: string;
  projectId?: string;
}
type Asked = (question: Question) => void;
const askers = new Set<Asked>();
export function askEngineer(question: Question): void {
  for (const ask of askers) ask(question);
}

/** How long a remark stays over the page. After that it waits in the panel, and the button says so. */
const SHOWN_MS = 20_000;
/** The most that can be asked at once. Enough for the output of a command, which is what people ask about. */
const LONGEST = 20_000;
/** How long to wait for a pause in what the user does. A form that saves five values is one thing done, not five. */
const PAUSE_MS = 2500;

/**
 * The engineer beside the user, on every page. It hears which pages are opened and which changes are made, never what
 * was typed. It speaks when something deserves a word, and answers whenever it is asked.
 */
export function EngineerPanel() {
  const pathname = usePathname() ?? "/";
  const chosen = useCurrentProjectStore((state) => state.projectId);
  const gone = useCurrentProjectStore((state) => state.gone);
  const here = projectIn(pathname) ?? chosen;
  const projectId = here && !gone.includes(here) ? here : null;
  const watching = useWatching((state) => state.on);
  const setWatching = useWatching((state) => state.set);
  const [open, setOpen] = useState(false);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [bubble, setBubble] = useState<Remark | null>(null);
  const [unread, setUnread] = useState(0);
  const [looking, setLooking] = useState(false);
  const [silence, setSilence] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [answer, setAnswer] = useState("");
  const stream = useEngineerStream();
  const counter = useRef(0);
  const did = useRef<Activity[]>([]);
  const end = useRef<HTMLDivElement | null>(null);

  const add = useCallback((line: Line) => {
    counter.current += 1;
    const id = counter.current;
    setEntries((now) => [...now.slice(-40), { ...line, id }]);
  }, []);

  // ── looking along ──
  const where = useRef({ pathname, projectId });
  useEffect(() => {
    where.current = { pathname, projectId };
  }, [pathname, projectId]);

  // What happens is known the moment it does, and said without asking a model.
  useEffect(
    () =>
      onTold((remark) => {
        add({ who: "engineer", remark });
        // Somebody who is looking at it already sees it. It is still written down for later.
        if (remark.open?.path.split("?")[0] === where.current.pathname) return;
        // While a job is being done, its card says how it goes.
        if (useJobStore.getState().job?.status === "running") return;
        setBubble(remark);
        setUnread((count) => count + 1);
      }),
    [add],
  );

  // ── doing it ──
  const ended = useCallback((done: Job) => add({ who: "engineer", text: whatCameOf(done) }), [add]);
  const job = useJob(ended);
  const takeJob = useJobStore((state) => state.set);
  // While it works on the pages, the panel makes room for them. The card stays in the corner.
  useEffect(
    () =>
      useJobStore.subscribe(({ job: now }, { job: before }) => {
        const begins =
          now?.status === "running" && (before?.id !== now.id || before.status !== "running");
        if (!begins) return;
        setBubble(null);
        if (useShowMe.getState().on) setOpen(false);
      }),
    [],
  );

  useEffect(() => {
    if (!watching) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let gone = false;
    const look = async () => {
      if (gone || getAccessToken() === null) return;
      // What a job does is no news to the engineer, and each look costs a request that the job may need.
      if (useJobStore.getState().job?.status === "running") return void did.current.splice(0);
      const seen = did.current.splice(0, 12);
      setLooking(true);
      try {
        const said = await api.post<{ remark: Remark | null; why: string | null }>(
          "/engineer/observe",
          { page: where.current.pathname, project_id: where.current.projectId, did: seen },
        );
        if (gone) return;
        setSilence(said.why);
        if (said.remark) {
          add({ who: "engineer", remark: said.remark });
          if (useJobStore.getState().job?.status !== "running") setBubble(said.remark);
          setUnread((count) => count + 1);
        }
      } catch {
        // A colleague who cannot come does not stop anybody's work.
      } finally {
        if (!gone) setLooking(false);
      }
    };
    const soon = () => {
      clearTimeout(timer);
      timer = setTimeout(() => void look(), PAUSE_MS);
    };
    const stop = onActivity((activity) => {
      did.current = [...did.current, activity].slice(-12);
      soon();
    });
    soon();
    return () => {
      gone = true;
      stop();
      clearTimeout(timer);
    };
    // Looking again when another page or project is opened is the point of these two.
  }, [watching, add, pathname, projectId]);

  useEffect(() => {
    if (!bubble) return;
    const timer = setTimeout(() => setBubble(null), SHOWN_MS);
    return () => clearTimeout(timer);
  }, [bubble]);
  const show = useCallback(() => {
    setBubble(null);
    setUnread(0);
    setOpen(true);
  }, []);

  // ── being asked ──
  const ask = useCallback(
    async (question: Question) => {
      const text = question.text.trim();
      if (!text || stream.running) return;
      show();
      setAnswer("");
      const history = entries.slice(-10).map((entry) => ({
        who: entry.who,
        text: (entry.remark ? entry.remark.text : entry.text).slice(0, 4000),
      }));
      add({ who: "user", text });
      let written = "";
      const done = await stream.run(
        "/engineer/ask",
        {
          question: text,
          page: where.current.pathname,
          project_id: question.projectId ?? where.current.projectId,
          finding: question.finding ?? null,
          history,
        },
        (event, data) => {
          if (event !== "token") return;
          written += String(data.text ?? "");
          setAnswer(written);
        },
      );
      if (done) {
        add({ who: "engineer", text: String(done.answer ?? written) });
        // A job that is on its way is finished first. The new one is the next.
        const busy = useJobStore.getState().job;
        if (done.job && (!busy || busy.status !== "running")) takeJob(done.job as Job);
      }
      setAnswer("");
    },
    [add, entries, show, stream, takeJob],
  );
  useEffect(() => {
    const asked: Asked = (question) => void ask(question);
    askers.add(asked);
    return () => {
      askers.delete(asked);
    };
  }, [ask]);

  useEffect(() => {
    if (open) end.current?.scrollIntoView({ block: "end" });
  }, [open, entries, answer, job?.at, job?.status]);

  const busy = looking || stream.running;
  if (!open) {
    return (
      <div
        data-engineer
        className="pointer-events-none fixed bottom-5 right-5 z-40 flex max-w-sm flex-col items-end gap-3"
      >
        {job ? (
          <div className="pointer-events-auto relative max-h-[70vh] w-80 max-w-[calc(100vw-2.5rem)] overflow-y-auto rounded-xl shadow-lg">
            {over(job) ? (
              <button
                type="button"
                aria-label="Close"
                onClick={() => takeJob(null)}
                className="absolute right-2 top-2 rounded p-1 text-muted-foreground hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            ) : null}
            <JobCard job={job} />
          </div>
        ) : null}
        {bubble ? (
          <div
            role="status"
            data-testid="engineer-remark"
            className={cn(
              "pointer-events-auto w-80 max-w-[calc(100vw-2.5rem)] rounded-xl border bg-card p-4 text-sm shadow-lg",
              bubble.kind === "warning" ? "border-amber-500/50" : "border-border",
            )}
          >
            <div className="flex items-start justify-between gap-2">
              <Said text={bubble.text} />
              <button
                type="button"
                aria-label="Close"
                onClick={() => setBubble(null)}
                className="-mr-1 -mt-1 rounded p-1 text-muted-foreground hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            </div>
            <div className="mt-2 flex items-center gap-4 text-xs">
              {bubble.open ? (
                <Link
                  href={bubble.open.path}
                  onClick={() => setBubble(null)}
                  className="font-medium underline underline-offset-4"
                >
                  {bubble.open.label}
                </Link>
              ) : null}
              <button
                type="button"
                className="text-muted-foreground underline underline-offset-4"
                onClick={show}
              >
                Why?
              </button>
            </div>
          </div>
        ) : null}
        <button
          type="button"
          data-testid="engineer-open"
          aria-label={
            unread === 0
              ? "Talk to the engineer"
              : `Talk to the engineer, ${unread} ${unread === 1 ? "remark" : "remarks"} unread`
          }
          onClick={show}
          className="pointer-events-auto flex items-center gap-2 rounded-full border border-border bg-card py-2 pl-2 pr-4 text-sm font-medium shadow-lg transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="flex size-7 items-center justify-center rounded-full bg-sky-600 text-white">
            {busy ? <Loader2 className="size-4 animate-spin" /> : <HardHat className="size-4" />}
          </span>
          Engineer
          {unread > 0 && !bubble ? (
            <span className="rounded-full bg-sky-600 px-1.5 text-xs font-semibold tabular-nums text-white">
              {unread}
            </span>
          ) : (
            <span
              aria-hidden
              title={watching ? "Looking along" : "Only answers when asked"}
              className={cn(
                "size-2 rounded-full",
                watching ? "bg-emerald-500" : "bg-muted-foreground/40",
              )}
            />
          )}
        </button>
      </div>
    );
  }

  return (
    <aside
      aria-label="The engineer"
      data-testid="engineer-panel"
      data-engineer
      className="fixed inset-y-0 right-0 z-40 flex w-full max-w-md flex-col border-l border-border bg-card shadow-2xl"
    >
      <header className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
        <div className="flex items-center gap-3">
          <span className="flex size-8 items-center justify-center rounded-full bg-sky-600 text-white">
            <HardHat className="size-4" />
          </span>
          <div>
            <h2 className="text-sm font-semibold">Your DevOps engineer</h2>
            <p className="text-xs text-muted-foreground">
              {silence === "no_model"
                ? "Has no AI model to think with yet"
                : watching
                  ? "Looks along while you work"
                  : "Answers when you ask"}
            </p>
          </div>
        </div>
        <Button variant="ghost" size="icon" aria-label="Close" onClick={() => setOpen(false)}>
          <X />
        </Button>
      </header>

      <div className="flex-1 space-y-4 overflow-y-auto overscroll-contain p-5">
        {entries.length === 0 && !stream.running ? (
          <p className="text-sm text-muted-foreground">
            {silence === "no_model" ? (
              <>
                I need an AI model to think with. Add a Google Gemini key on the{" "}
                <Link
                  href="/models"
                  className="font-medium text-foreground underline underline-offset-4"
                >
                  Models page
                </Link>
                , and I am here on every page.
              </>
            ) : (
              "Tell me what you want, and I do it while you watch: add a project, fill in test values, deploy it, look after what runs. If something goes wrong on the way, I find out why and solve it. What deletes something or goes live waits for your click, and real passwords you type yourself."
            )}
          </p>
        ) : null}
        {entries.map((entry) => (
          <Message key={entry.id} entry={entry} projectId={projectId} />
        ))}
        {job && !over(job) ? <JobCard job={job} /> : null}
        {stream.running ? (
          <div className="space-y-2 text-sm">
            {answer ? (
              <Said text={answer} />
            ) : (
              <p role="status" className="flex items-center gap-2 text-muted-foreground">
                <Loader2 className="size-4 animate-spin" /> Thinking about it
              </p>
            )}
          </div>
        ) : null}
        {stream.error ? (
          <p role="alert" className="text-sm text-destructive">
            {stream.error}
          </p>
        ) : null}
        <div ref={end} />
      </div>

      <form
        className="space-y-3 border-t border-border p-4"
        onSubmit={(event) => {
          event.preventDefault();
          const text = draft;
          setDraft("");
          void ask({ text });
        }}
      >
        <div className="flex items-end gap-2">
          <Textarea
            aria-label="Ask the engineer"
            rows={2}
            value={draft}
            maxLength={LONGEST}
            placeholder="Ask the engineer"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <Button
            type="submit"
            size="icon"
            aria-label="Ask"
            disabled={stream.running || draft.trim() === ""}
          >
            <SendHorizontal />
          </Button>
        </div>
        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <span>Look along and speak up when something matters</span>
          <Switch checked={watching} onChange={setWatching} label="Look along while I work" />
        </div>
      </form>
    </aside>
  );
}

/** What the user said, and the offer to keep it in mind from now on. */
function UserSaid({ text, projectId }: { text: string; projectId: string | null }) {
  const remember = useRemember(projectId ?? "");
  return (
    <div className="ml-8 space-y-1">
      <p className="whitespace-pre-wrap rounded-lg bg-muted px-3 py-2 text-sm">{text}</p>
      {projectId && text.length <= 1000 ? (
        <p className="text-right text-xs text-muted-foreground" aria-live="polite">
          {remember.isSuccess ? (
            "I will keep that in mind for this project."
          ) : (
            <button
              type="button"
              className="underline underline-offset-4 hover:text-foreground"
              disabled={remember.isPending}
              onClick={() => remember.mutate(text)}
            >
              {remember.isError
                ? "That could not be kept. Try again"
                : "Remember this for the project"}
            </button>
          )}
        </p>
      ) : null}
    </div>
  );
}

/** The end of a job in the conversation, so that it is still there when the card is gone. */
function whatCameOf(job: Job): string {
  if (job.status !== "done") return job.said;
  const said = job.steps
    .filter((step) => step.state === "done" && step.say)
    .map((step) => step.say);
  return said.length > 1 ? said.map((one) => `- ${one}`).join("\n") : (said[0] ?? job.said);
}

function Message({ entry, projectId }: { entry: Entry; projectId: string | null }) {
  if (entry.who === "user") return <UserSaid text={entry.text ?? ""} projectId={projectId} />;
  if (!entry.remark) return <Said text={entry.text} />;
  const { remark } = entry;
  return (
    <div
      className={cn(
        "space-y-1.5 border-l-2 pl-3 text-sm",
        remark.kind === "warning" ? "border-amber-500" : "border-sky-500",
      )}
    >
      <Said text={remark.text} />
      {remark.because ? (
        <div className="text-muted-foreground">
          <Said text={remark.because} />
        </div>
      ) : null}
      {remark.open ? (
        <Link
          href={remark.open.path}
          className="inline-block text-xs font-medium underline underline-offset-4"
        >
          {remark.open.label}
        </Link>
      ) : null}
    </div>
  );
}
