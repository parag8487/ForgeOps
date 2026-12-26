// SPDX-License-Identifier: Apache-2.0
"use client";

import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { LessonCard } from "@/features/lessons/LessonCard";
import { Measured } from "@/features/lessons/Measured";
import type { Learned, Lesson } from "@/features/lessons/types";
import { useCapability } from "@/hooks/use-role";

/** What the engineer learned from repairs that worked, whether it helps, and what could become a rule. */
export default function LessonsPage() {
  const { allowed: mayChange, reason } = useCapability("make_changes");
  const { allowed: mayDecide } = useCapability("write_rules");
  const learned = useQuery({
    queryKey: queryKeys.lessons,
    queryFn: () => api.get<Learned>("/lessons"),
    retry: false,
  });
  const lessons = learned.data?.lessons ?? [];
  const offered = lessons.filter((one) => one.rule_state === "offered");
  const others = lessons.filter((one) => one.rule_state !== "offered");
  const list = (ones: Lesson[], id: string) => (
    <ul className="space-y-3" data-testid={id}>
      {ones.map((one) => (
        <LessonCard key={one.id} lesson={one} mayChange={mayChange} mayDecide={mayDecide} />
      ))}
    </ul>
  );

  return (
    <div className="max-w-4xl space-y-8">
      <div className="max-w-2xl">
        <h1 className="text-2xl font-bold tracking-tight">Lessons</h1>
        <p className="mt-1 text-muted-foreground">
          When a deployment fails, the engineer finds the cause and corrects it. If it then really
          runs, what it learned is kept here and used for your other projects.
        </p>
        {reason ? <p className="mt-2 text-sm text-muted-foreground">{reason}</p> : null}
      </div>

      <AsyncState
        isPending={learned.isPending}
        error={learned.error}
        isEmpty={false}
        emptyMessage=""
        label="lessons"
      >
        {learned.data ? (
          <div className="space-y-8">
            <section className="space-y-3" aria-labelledby="better">
              <h2 id="better" className="text-lg font-semibold">
                Is it getting better?
              </h2>
              <Measured values={learned.data.measured} />
            </section>

            {offered.length > 0 ? (
              <section className="space-y-3" aria-labelledby="offered">
                <h2 id="offered" className="text-lg font-semibold">
                  Could become a rule
                </h2>
                {list(offered, "offered-list")}
              </section>
            ) : null}

            <section className="space-y-3" aria-labelledby="learned">
              <h2 id="learned" className="text-lg font-semibold">
                What it has learned
              </h2>
              {others.length > 0 ? (
                list(others, "lesson-list")
              ) : (
                <p className="text-sm text-muted-foreground" data-testid="no-lessons">
                  {offered.length > 0
                    ? "Nothing else so far."
                    : "Nothing so far. The first lesson comes with the first deployment that fails, is repaired and then runs."}
                </p>
              )}
              <p className="text-xs text-muted-foreground">
                Lessons stay inside your organisation. They hold no code, no names and no passwords.
              </p>
            </section>
          </div>
        ) : null}
      </AsyncState>
    </div>
  );
}
