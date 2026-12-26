// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Problem, Switch } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { ago } from "@/lib/when";
import type { Lesson } from "./types";

const times = (n: number, one: string, more: string) => `${n} ${n === 1 ? one : more}`;

/** What became of it, in one line. */
function story(lesson: Lesson): string {
  const parts = [`Proven in ${times(lesson.projects, "project", "projects")}`];
  if (lesson.given > 0) parts.push(`given to ${times(lesson.given, "plan", "plans")}`);
  if (lesson.helped > 0)
    parts.push(`the failure stayed away ${times(lesson.helped, "time", "times")}`);
  if (lesson.came_back > 0) parts.push(`it came back ${times(lesson.came_back, "time", "times")}`);
  return `${parts.join(", ")}. Learned ${ago(lesson.learned_at)}.`;
}

const NOT_USED: Partial<Record<Lesson["state"], string>> = {
  switched_off: "Switched off, so the engineer does not hear of it.",
  does_not_help: "Not used any more, because its failure came back too often.",
  was_wrong: "Not used any more, because following it caused a failure in another project.",
  old: "Not used at the moment. Nothing has confirmed it for half a year, and tools change.",
};

const AS_A_RULE: Partial<Record<Lesson["rule_state"], string>> = {
  agreed: "New files are held against it.",
  refused: "You did not want it as a rule. The engineer still hears of it.",
  withdrawn: "Not a rule any more: a deployment works without it.",
};

/** The words a file is searched for stand out, because they are what somebody agrees to. */
function InWords({ text }: { text: string }) {
  return (
    <span className="font-medium">
      {text.split("`").map((part, n) =>
        n % 2 ? (
          <code key={n} className="rounded bg-muted px-1 py-0.5 text-xs">
            {part}
          </code>
        ) : (
          part
        ),
      )}
    </span>
  );
}

export function LessonCard({
  lesson,
  mayChange,
  mayDecide,
}: {
  lesson: Lesson;
  mayChange: boolean;
  /** Only an administrator makes rules. */
  mayDecide: boolean;
}) {
  const queryClient = useQueryClient();
  const settled = () => queryClient.invalidateQueries({ queryKey: queryKeys.lessons });
  const turn = useMutation({
    mutationFn: (active: boolean) => api.patch<Lesson>(`/lessons/${lesson.id}`, { active }),
    onSettled: settled,
  });
  const forget = useMutation({
    mutationFn: () => api.delete<unknown>(`/lessons/${lesson.id}`),
    onSettled: settled,
  });
  const decide = useMutation({
    mutationFn: (decision: "agreed" | "refused") =>
      api.post<Lesson>(`/lessons/${lesson.id}/rule`, { decision }),
    onSettled: settled,
  });
  const busy = turn.isPending || forget.isPending || decide.isPending;
  const failed = turn.error ?? forget.error ?? decide.error;
  const offered = lesson.rule_state === "offered";
  return (
    <li
      className="space-y-3 rounded-xl border border-border bg-card p-4"
      data-testid={`lesson-${lesson.id}`}
    >
      <div className="flex flex-col items-start justify-between gap-3 sm:flex-row">
        <div className="flex min-w-0 flex-1 gap-3">
          <span className="pt-0.5">
            <Switch
              checked={lesson.active}
              disabled={busy || !mayChange}
              label={`Use this lesson: ${lesson.rule}`}
              onChange={(next) => turn.mutate(next)}
            />
          </span>
          <div className="min-w-0 space-y-1">
            <h3 className="text-sm font-semibold">{lesson.rule}</h3>
            <p className="text-sm text-muted-foreground">
              For projects with {lesson.for_projects_with.join(" and ")}
            </p>
            <p className="text-xs text-muted-foreground">{story(lesson)}</p>
            {NOT_USED[lesson.state] ? (
              <p className="text-xs font-medium">{NOT_USED[lesson.state]}</p>
            ) : null}
            {AS_A_RULE[lesson.rule_state] ? (
              <p className="text-xs font-medium">{AS_A_RULE[lesson.rule_state]}</p>
            ) : null}
          </div>
        </div>
        <div className="flex shrink-0 gap-1 self-end sm:self-start">
          {lesson.rule_state === "agreed" && mayDecide ? (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => decide.mutate("refused")}
            >
              No longer a rule
            </Button>
          ) : null}
          {mayChange ? (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              data-testid={`forget-${lesson.id}`}
              onClick={() => forget.mutate()}
            >
              Forget
            </Button>
          ) : null}
        </div>
      </div>
      {offered ? (
        <div
          className="space-y-3 rounded-lg border border-border bg-muted/40 p-3 text-sm"
          data-testid={`offer-${lesson.id}`}
        >
          <p>
            It has been right in {times(lesson.projects, "project", "projects")}. ForgeOps can check
            new files for it: <InWords text={lesson.rule_in_words} />
          </p>
          <p className="text-xs text-muted-foreground">
            A file that does not follow it goes back to the writer once. It never stops a
            deployment, and if one works without it, the rule ends by itself.
          </p>
          {mayDecide ? (
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                disabled={busy}
                data-testid={`agree-${lesson.id}`}
                onClick={() => decide.mutate("agreed")}
              >
                Make it a rule
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => decide.mutate("refused")}
              >
                No, leave it as a lesson
              </Button>
            </div>
          ) : (
            <p className="text-xs">An administrator can make it a rule.</p>
          )}
        </div>
      ) : null}
      {failed ? <Problem text={problemText(failed)} /> : null}
    </li>
  );
}
