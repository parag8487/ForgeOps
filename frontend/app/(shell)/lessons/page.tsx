// SPDX-License-Identifier: Apache-2.0
"use client";

import { PageHead, Section } from "@/components/ui/page";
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
    <ul className="fg-rows" data-testid={id}>
      {ones.map((one) => (
        <LessonCard key={one.id} lesson={one} mayChange={mayChange} mayDecide={mayDecide} />
      ))}
    </ul>
  );

  return (
    <div className="fg-page">
      <PageHead title="Lessons">
        When a deployment fails, the engineer finds the cause and corrects it. When it then runs,
        what was learned is kept here for your other projects.{" "}
        {reason ? <p className="mt-2 text-sm text-ink-2">{reason}</p> : null}
      </PageHead>

      <AsyncState
        isPending={learned.isPending}
        error={learned.error}
        isEmpty={false}
        emptyMessage=""
        label="lessons"
      >
        {learned.data ? (
          <div>
            <Section title="Is it getting better?">
              <Measured values={learned.data.measured} />
            </Section>

            {offered.length > 0 ? (
              <Section title="Could become a rule">{list(offered, "offered-list")}</Section>
            ) : null}

            <Section title="What it has learned">
              {others.length > 0 ? (
                list(others, "lesson-list")
              ) : (
                <p className="max-w-[65ch] text-sm text-ink-2" data-testid="no-lessons">
                  {offered.length > 0
                    ? "Nothing else so far."
                    : "Nothing so far. The first lesson comes with the first deployment that fails, is repaired and then runs."}
                </p>
              )}
              <p className="max-w-[65ch] text-xs text-ink-2">
                Lessons stay inside your organisation. They hold no code, no names and no passwords.
              </p>
            </Section>
          </div>
        ) : null}
      </AsyncState>
    </div>
  );
}
