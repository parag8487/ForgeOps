// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { createPortal } from "react-dom";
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
import { cn } from "@/lib/utils";
import { JobCard, JobOverPage } from "./job/JobCard";
import { Stage } from "./job/Stage";
import { over, type Job } from "./job/types";
import { takeUp, useJob, useJobStore, useShowMe } from "./job/useJob";
import { Switch } from "./parts";
import { useRemember } from "./Remembered";
import { Said } from "./Said";
import { useEngineerStream } from "./useEngineerStream";

type Line =
  | { who: "engineer"; remark: Remark }
  | {
      who: "user" | "engineer";
      text: string;
      remark?: undefined;
      /** What the engineer has to know, with what can be chosen. */
      question?: AskedBack;
      /** What the user had said before it asked. */
      about?: string;
    };
/** A question of the engineer's. It asks when two things could be meant, and does not guess. */
interface AskedBack {
  ask: string;
  options: string[];
  many: boolean;
}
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

/** What somebody can say. Each of them is something it really does, and is put into the field to be changed. */
const TRY = [
  "Get my portfolio from GitHub and deploy it on this computer and Vercel",
  "Deploy this project step by step",
  "What is running right now, and does it work?",
  "Why did the last deployment fail?",
];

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
  const field = useRef<HTMLTextAreaElement | null>(null);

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
      // An answer to a question of the engineer's belongs to what was said before it.
      const open = entries.at(-1);
      const before = open && !open.remark && open.question ? (open.about ?? "") : "";
      const history = entries.slice(-10).map((entry) => ({
        who: entry.who,
        text: saidIn(entry).slice(0, 4000),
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
          before,
        },
        (event, data) => {
          if (event !== "token") return;
          written += String(data.text ?? "");
          setAnswer(written);
        },
      );
      if (done) {
        const question = (done.question as AskedBack | null) ?? undefined;
        const about = `${before}\n${text}`.trim();
        add({ who: "engineer", text: String(done.answer ?? written), question, about });
        if (done.job) await takeUp(done.job as Job);
      }
      setAnswer("");
    },
    [add, entries, show, stream],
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

  const home = useOpenerPlace(open);
  useEffect(() => {
    document.body.toggleAttribute("data-engineer-open", open);
    return () => document.body.removeAttribute("data-engineer-open");
  }, [open]);

  const last = entries[entries.length - 1];
  const waits = last && !last.remark && !stream.running ? last.question : undefined;
  const busy = looking || stream.running;
  const opener = (
    <button
      type="button"
      data-testid="engineer-open"
      data-engineer
      aria-label={
        unread === 0
          ? "Talk to the engineer"
          : `Talk to the engineer, ${unread} ${unread === 1 ? "remark" : "remarks"} unread`
      }
      title={watching ? "Looks along while you work" : "Answers when you ask"}
      onClick={show}
      className="fg-engineer-open pointer-events-auto"
    >
      <span className={cn("fg-hat", busy && "is-busy")}>
        {busy ? <Loader2 className="size-4 animate-spin" /> : <HardHat className="size-4" />}
      </span>
      <span>Engineer</span>
      {unread > 0 && !bubble ? <span className="fg-count">{unread}</span> : null}
    </button>
  );
  if (!open) {
    return (
      <div
        data-engineer
        className="pointer-events-none fixed inset-x-4 bottom-24 z-40 ml-auto flex max-w-sm flex-col items-end gap-3 lg:bottom-6 lg:right-6"
      >
        <Stage job={job} />
        {job ? (
          <div className="pointer-events-auto relative w-96 max-w-full">
            {over(job) ? (
              <button
                type="button"
                aria-label="Close"
                onClick={() => takeJob(null)}
                className="absolute right-2.5 top-2.5 z-10 rounded p-1 text-stage-ink-2 hover:text-stage-ink"
              >
                <X className="size-4" />
              </button>
            ) : null}
            <JobOverPage job={job} />
          </div>
        ) : null}
        {bubble ? (
          <div
            role="status"
            data-testid="engineer-remark"
            className={cn(
              "pointer-events-auto w-80 max-w-full rounded-xl border bg-card p-4 text-sm shadow-lg",
              bubble.kind === "warning" ? "border-rule-2" : "border-rule",
            )}
          >
            <div className="flex items-start justify-between gap-2">
              <Said text={bubble.text} />
              <button
                type="button"
                aria-label="Close"
                onClick={() => setBubble(null)}
                className="-mr-1 -mt-1 rounded p-1 text-ink-2 hover:text-foreground"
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
                className="text-ink-2 underline underline-offset-4"
                onClick={show}
              >
                Why?
              </button>
            </div>
          </div>
        ) : null}
        {home ? createPortal(opener, home) : opener}
      </div>
    );
  }

  return (
    <aside
      aria-label="The engineer"
      data-testid="engineer-panel"
      data-engineer
      className="fg-engineer"
    >
      <Stage job={job} />
      <header className="flex items-center justify-between gap-3 border-b border-rule px-5 py-3.5">
        <div className="flex items-center gap-3">
          <span className={cn("fg-hat size-9 rounded-[10px]", busy && "is-busy")}>
            <HardHat className="size-[18px]" />
          </span>
          <div>
            <h2 className="fg-h3">Your DevOps engineer</h2>
            <p className="text-sm text-ink-2">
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
          <p className="text-sm text-ink-2">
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
              "Tell me what you want in your own words, and I do it while you watch. I look on your GitHub for the project, and when something goes wrong, I find out why."
            )}
          </p>
        ) : null}
        {entries.length === 0 && !stream.running && !job && silence !== "no_model" ? (
          <div>
            <p className="mb-1 font-medium">You could say</p>
            {TRY.map((one) => (
              <button
                key={one}
                type="button"
                className="fg-try"
                onClick={() => {
                  setDraft(one);
                  field.current?.focus();
                }}
              >
                {one}
              </button>
            ))}
          </div>
        ) : null}
        {entries.map((entry) => (
          <Message key={entry.id} entry={entry} projectId={projectId} />
        ))}
        {waits ? (
          <Options
            key={last.id}
            question={waits}
            disabled={stream.running}
            onChoose={(chosen) => void ask({ text: chosen })}
            onOther={() => field.current?.focus()}
          />
        ) : null}
        {job && !over(job) ? <JobCard job={job} /> : null}
        {stream.running ? (
          <div className="space-y-2 text-sm">
            {answer ? (
              <Said text={answer} />
            ) : (
              <p role="status" className="flex items-center gap-2 text-ink-2">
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
        <div className="fg-ask">
          <textarea
            ref={field}
            aria-label="Ask the engineer"
            rows={2}
            value={draft}
            maxLength={LONGEST}
            placeholder="What shall I do?"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <div className="flex items-center justify-between pl-[11px]">
            <span className="text-[13px] text-ink-2">Enter sends it</span>
            <Button
              type="submit"
              size="icon"
              aria-label="Ask"
              disabled={stream.running || draft.trim() === ""}
            >
              <SendHorizontal />
            </Button>
          </div>
        </div>
        <div className="flex items-center justify-between text-sm text-ink-2">
          <span className="text-[13px]">Look along, and speak up when it matters</span>
          <Switch checked={watching} onChange={setWatching} label="Look along while I work" />
        </div>
      </form>
    </aside>
  );
}

/** Where the button that opens the engineer has its place: in the bar at the top, or in the one at the bottom of a phone. */
function useOpenerPlace(open: boolean): HTMLElement | null {
  const [place, setPlace] = useState<HTMLElement | null>(null);
  useEffect(() => {
    const wide = window.matchMedia?.("(min-width: 1024px)");
    const find = () =>
      setPlace(document.getElementById(wide?.matches ? "engineer-slot" : "engineer-slot-bottom"));
    find();
    wide?.addEventListener?.("change", find);
    return () => wide?.removeEventListener?.("change", find);
  }, [open]);
  return place;
}

/** What the user said, and the offer to keep it in mind from now on. */
function UserSaid({ text, projectId }: { text: string; projectId: string | null }) {
  const remember = useRemember(projectId ?? "");
  return (
    <div className="group ml-8 space-y-1">
      <p className="fg-said-user">{text}</p>
      {projectId && text.length <= 1000 ? (
        <p
          className={cn(
            "text-right text-[13px] text-ink-2 transition-opacity [@media(hover:hover)]:opacity-0",
            "group-focus-within:opacity-100 group-hover:opacity-100",
            (remember.isSuccess || remember.isError) && "!opacity-100",
          )}
          aria-live="polite"
        >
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

/** What was said in an entry, with what could be chosen, so that "the second one" can be understood later. */
function saidIn(entry: Entry): string {
  if (entry.remark) return entry.remark.text;
  const { question } = entry;
  return question
    ? `${entry.text}\n${question.ask} (${question.options.join(" / ")})`.trim()
    : entry.text;
}

/** The question of the engineer, with a button for each answer. Something else can always be said in the field below. */
function Options({
  question,
  disabled,
  onChoose,
  onOther,
}: {
  question: AskedBack;
  disabled: boolean;
  onChoose: (chosen: string) => void;
  onOther: () => void;
}) {
  const [chosen, setChosen] = useState<string[]>([]);
  const turn = (one: string) =>
    setChosen((now) => (now.includes(one) ? now.filter((other) => other !== one) : [...now, one]));
  return (
    <div role="group" aria-label={question.ask} data-testid="engineer-question" className="text-sm">
      <p className="text-[1.02rem] font-medium">{question.ask}</p>
      <div className="fg-options-said">
        {question.options.map((one) =>
          question.many ? (
            <label key={one}>
              <input type="checkbox" checked={chosen.includes(one)} onChange={() => turn(one)} />
              {one}
            </label>
          ) : (
            <button key={one} type="button" disabled={disabled} onClick={() => onChoose(one)}>
              {one}
            </button>
          ),
        )}
      </div>
      <div className="mt-3 flex items-center gap-4">
        {question.many ? (
          <Button
            disabled={disabled || chosen.length === 0}
            onClick={() => onChoose(chosen.join(", "))}
          >
            Go on with {chosen.length === 1 ? "this one" : `these ${chosen.length}`}
          </Button>
        ) : null}
        <button type="button" className="fg-quiet-link" onClick={onOther}>
          Something else
        </button>
      </div>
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
  if (!entry.remark) return entry.text ? <Said text={entry.text} /> : null;
  const { remark } = entry;
  return (
    <div
      className={cn(
        "space-y-1.5 border-l-2 pl-3 text-sm",
        remark.kind === "warning" ? "border-rule-2" : "border-ink",
      )}
    >
      <Said text={remark.text} />
      {remark.because ? (
        <div className="text-ink-2">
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
